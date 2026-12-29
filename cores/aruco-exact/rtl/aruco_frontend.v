// aruco_frontend.v - top level of the aruco-exact FPGA front-end.
//
//  s_axis_video (8-bit gray, TUSER[0]=SOF, TLAST=EOL)
//    -> ae_athresh (3 adaptive-threshold windows)
//    -> ae_fbuf (ping-pong 2-bit state planes)
//    -> 3 x ae_tracer (TRUCO/Suzuki border following)
//    -> 3 x ae_polyfit (approxPolyDP + quad filter)
//    -> ae_candmux -> m_axis_cand (192-bit candidate beats, footer with TLAST)
//  AXI4-Lite CSR: ae_csr.
//
// Configuration shadowing: every frame's configuration is captured when its SOF
// beat is accepted and travels with the frame through a small FIFO; the traced
// frame uses the configuration popped at its trace_start. athresh latches its own
// part at SOF.
module aruco_frontend #(
    parameter integer MAX_W        = 320,
    parameter integer MAX_H        = 240,
    parameter integer MAX_PTS      = 2048,
    parameter integer MAX_CONTOURS = 65535
) (
    input  wire         clk,
    input  wire         rst_n,
    // video in
    input  wire [7:0]   s_axis_video_tdata,
    input  wire         s_axis_video_tvalid,
    output wire         s_axis_video_tready,
    input  wire [0:0]   s_axis_video_tuser,
    input  wire         s_axis_video_tlast,
    // candidates out
    output wire [191:0] m_axis_cand_tdata,
    output wire         m_axis_cand_tvalid,
    input  wire         m_axis_cand_tready,
    output wire         m_axis_cand_tlast,
    // AXI4-Lite
    input  wire [7:0]   s_axil_awaddr,
    input  wire         s_axil_awvalid,
    output wire         s_axil_awready,
    input  wire [31:0]  s_axil_wdata,
    input  wire [3:0]   s_axil_wstrb,
    input  wire         s_axil_wvalid,
    output wire         s_axil_wready,
    output wire [1:0]   s_axil_bresp,
    output wire         s_axil_bvalid,
    input  wire         s_axil_bready,
    input  wire [7:0]   s_axil_araddr,
    input  wire         s_axil_arvalid,
    output wire         s_axil_arready,
    output wire [31:0]  s_axil_rdata,
    output wire [1:0]   s_axil_rresp,
    output wire         s_axil_rvalid,
    input  wire         s_axil_rready
);
    localparam integer AW = $clog2(((MAX_H + 2) / 3) * (MAX_W / 16));

    // ---------------- CSR ----------------
    wire [2:0]  cfg_win_en;
    wire [15:0] cfg_w, cfg_h;
    wire [4:0]  cfg_k0, cfg_k1, cfg_k2;
    wire [8:0]  cfg_idelta;
    wire [23:0] cfg_min_pix, cfg_max_pix;
    wire [63:0] cfg_acc_rate, cfg_corner_rate;
    wire [7:0]  cfg_border;

    reg  [31:0] st_stalls, st_lastcyc, cyc_since, st_err_short, st_err_tlast;
    wire        err_short_frame, err_tlast;
    wire [31:0] st_frames;
    wire [15:0] st_cands;
    wire [47:0] st_cont;
    wire [5:0]  last_ovf, sticky_ovf;

    ae_csr #(.MAX_W(MAX_W), .MAX_H(MAX_H)) u_csr (
        .clk(clk), .rst_n(rst_n),
        .s_axil_awaddr(s_axil_awaddr), .s_axil_awvalid(s_axil_awvalid), .s_axil_awready(s_axil_awready),
        .s_axil_wdata(s_axil_wdata), .s_axil_wstrb(s_axil_wstrb), .s_axil_wvalid(s_axil_wvalid),
        .s_axil_wready(s_axil_wready), .s_axil_bresp(s_axil_bresp), .s_axil_bvalid(s_axil_bvalid),
        .s_axil_bready(s_axil_bready), .s_axil_araddr(s_axil_araddr), .s_axil_arvalid(s_axil_arvalid),
        .s_axil_arready(s_axil_arready), .s_axil_rdata(s_axil_rdata), .s_axil_rresp(s_axil_rresp),
        .s_axil_rvalid(s_axil_rvalid), .s_axil_rready(s_axil_rready),
        .cfg_win_en(cfg_win_en), .cfg_w(cfg_w), .cfg_h(cfg_h), .cfg_k0(cfg_k0), .cfg_k1(cfg_k1),
        .cfg_k2(cfg_k2), .cfg_idelta(cfg_idelta), .cfg_min_pix(cfg_min_pix), .cfg_max_pix(cfg_max_pix),
        .cfg_acc_rate(cfg_acc_rate), .cfg_corner_rate(cfg_corner_rate), .cfg_border(cfg_border),
        .st_frames(st_frames), .st_cont0(st_cont[15:0]), .st_cont1(st_cont[31:16]), .st_cont2(st_cont[47:32]),
        .st_cands(st_cands), .st_ovf({sticky_ovf[5:3], sticky_ovf[2:0], last_ovf[5:3], last_ovf[2:0]}),
        .st_stalls(st_stalls), .st_lastcyc(st_lastcyc),
        .st_err_short(st_err_short), .st_err_tlast(st_err_tlast));

    // ---------------- per-frame configuration FIFO ----------------
    // {win_en 3, min 24, max 24, acc 64, corner 64, border 8} = 187 bits
    localparam integer CFGW = 187;
    wire sof_acc = s_axis_video_tvalid && s_axis_video_tready && s_axis_video_tuser[0];
    wire [CFGW-1:0] cfg_now = {cfg_win_en, cfg_min_pix, cfg_max_pix, cfg_acc_rate, cfg_corner_rate, cfg_border};
    reg  [CFGW-1:0] cfifo [0:3];
    reg  [1:0] cf_wp, cf_rp;
    reg  [2:0] cf_cnt;
    reg  [CFGW-1:0] cfg_t;          // configuration of the frame being traced
    reg  [2:0] win_en_w = 3'b111;   // window enable of the frame being written
    wire trace_start;

    always @(posedge clk) begin
        if (!rst_n) begin
            cf_wp <= 2'd0; cf_rp <= 2'd0; cf_cnt <= 3'd0;
            cfg_t <= {CFGW{1'b0}};
        end else begin
            if (sof_acc) begin
                cfifo[cf_wp] <= cfg_now;
                cf_wp <= cf_wp + 2'd1;
            end
            if (trace_start) begin
                cfg_t <= cfifo[cf_rp];
                cf_rp <= cf_rp + 2'd1;
            end
            cf_cnt <= cf_cnt + {2'd0, sof_acc} - {2'd0, trace_start};
        end
    end
`ifndef SYNTHESIS
    always @(posedge clk) if (rst_n && sof_acc && !trace_start && cf_cnt == 3'd4)
        $display("ERROR: aruco_frontend config FIFO overflow");
`endif

    // consumers latch at trace_start -> present the popped entry in that same cycle
    wire [CFGW-1:0] cfg_tv = trace_start ? cfifo[cf_rp] : cfg_t;
    wire [2:0]  unused_t_win_en = cfg_tv[186:184];   // disabled planes are zeroed at write time
    wire [23:0] t_min_pix = cfg_tv[183:160];
    wire [23:0] t_max_pix = cfg_tv[159:136];
    wire [63:0] t_acc     = cfg_tv[135:72];
    wire [63:0] t_corner  = cfg_tv[71:8];
    wire [7:0]  t_border  = cfg_tv[7:0];

    // ---------------- adaptive threshold ----------------
    wire        th_valid, th_ready, th_sof, th_eof;
    wire [2:0]  th_bits;
    wire [15:0] th_x, th_y;
    ae_athresh #(.MAX_W(MAX_W), .MAX_H(MAX_H), .MAX_K(23)) u_th (
        .clk(clk), .rst_n(rst_n),
        .cfg_w(cfg_w), .cfg_h(cfg_h), .cfg_k0(cfg_k0), .cfg_k1(cfg_k1), .cfg_k2(cfg_k2),
        .cfg_idelta(cfg_idelta),
        .s_tdata(s_axis_video_tdata), .s_tvalid(s_axis_video_tvalid), .s_tready(s_axis_video_tready),
        .s_tuser(s_axis_video_tuser[0]), .s_tlast(s_axis_video_tlast),
        .m_valid(th_valid), .m_ready(th_ready), .m_bits(th_bits), .m_x(th_x), .m_y(th_y),
        .m_sof(th_sof), .m_eof(th_eof), .err_short_frame(err_short_frame), .err_tlast(err_tlast));

    // window enable of the frame on the athresh output side: frames leave athresh in
    // order, so a separate read pointer that advances on each output SOF beat selects
    // the FIFO entry of the frame being written (independent of trace_start timing).
    reg [1:0] cf_wrp;
    always @(posedge clk) begin
        if (!rst_n) cf_wrp <= 2'd0;
        else if (th_valid && th_ready && th_sof) begin
            win_en_w <= cfifo[cf_wrp][186:184];
            cf_wrp <= cf_wrp + 2'd1;
        end
    end
    wire [2:0] en_now = (th_valid && th_sof) ? cfifo[cf_wrp][186:184] : win_en_w;

    // ---------------- frame buffer ----------------
    wire [2:0]  t_idle;
    wire [15:0] t_w, t_h;
    wire        wside, tside, writer_stall;
    wire [18*AW-1:0] t_rd_addr;
    wire [18*16-1:0] t_rd_data;
    wire [2:0]  t_wr_en;
    wire [8:0]  t_wr_bank;
    wire [3*AW-1:0] t_wr_addr;
    wire [47:0] t_wr_data;
    reg  backend_busy;
    wire [2:0] tr_idle;
    assign t_idle = tr_idle & {3{!backend_busy}};

    ae_fbuf #(.MAX_W(MAX_W), .MAX_H(MAX_H), .AW(AW)) u_fb (
        .clk(clk), .rst_n(rst_n),
        .w_valid(th_valid), .w_ready(th_ready), .w_bits(th_bits & en_now), .w_x(th_x), .w_y(th_y),
        .w_sof(th_sof), .w_eof(th_eof), .writer_stall(writer_stall),
        .trace_start(trace_start), .t_idle(t_idle), .t_w(t_w), .t_h(t_h), .wside(wside), .tside(tside),
        .t_rd_addr(t_rd_addr), .t_rd_data(t_rd_data), .t_wr_en(t_wr_en), .t_wr_bank(t_wr_bank),
        .t_wr_addr(t_wr_addr), .t_wr_data(t_wr_data));

    // ---------------- tracers + polyfits ----------------
    wire [2:0]  f_done_tr, ovf_c;
    wire [47:0] f_count;
    wire [2:0]  pv, pr, pl;
    wire [47:0] px, py;
    wire [2:0]  cv, cr, pf_done, pf_ovfp;
    wire [3*164-1:0] cdata;
    wire [47:0] pf_cont;
    reg  [2:0]  ovf_c_q;

    genvar t;
    generate for (t = 0; t < 3; t = t + 1) begin : g_win
        ae_tracer #(.MAX_W(MAX_W), .MAX_H(MAX_H), .MAX_CONTOURS(MAX_CONTOURS), .AW(AW)) u_tr (
            .clk(clk), .rst_n(rst_n), .cfg_w(t_w), .cfg_h(t_h), .trace_start(trace_start),
            .idle(tr_idle[t]), .f_done(f_done_tr[t]), .f_count(f_count[t*16 +: 16]), .ovf_contours(ovf_c[t]),
            .rd_addr(t_rd_addr[t*6*AW +: 6*AW]), .rd_data(t_rd_data[t*96 +: 96]),
            .wr_en(t_wr_en[t]), .wr_bank(t_wr_bank[t*3 +: 3]), .wr_addr(t_wr_addr[t*AW +: AW]),
            .wr_data(t_wr_data[t*16 +: 16]),
            .p_valid(pv[t]), .p_ready(pr[t]), .p_x(px[t*16 +: 16]), .p_y(py[t*16 +: 16]), .p_last(pl[t]));

        wire [15:0] cx0, cy0, cx1, cy1, cx2, cy2, cx3, cy3, cn, cs;
        wire        cnb;
        wire [1:0]  cw;
        wire        unused_r_valid;
        wire [2:0]  unused_r_reason;
        wire [15:0] unused_r_seq, unused_ncont;
        wire [23:0] unused_r_cycles;
        wire        unused_ovfp, unused_busy;
        ae_polyfit #(.MAX_PTS(MAX_PTS), .WIN(t)) u_pf (
            .clk(clk), .rst_n(rst_n), .frame_start(trace_start),
            .cfg_w(t_w), .cfg_h(t_h), .cfg_min_pix({8'd0, t_min_pix}), .cfg_max_pix({8'd0, t_max_pix}),
            .cfg_acc_rate(t_acc), .cfg_corner_rate(t_corner), .cfg_border({8'd0, t_border}),
            .p_valid(pv[t]), .p_ready(pr[t]), .p_x(px[t*16 +: 16]), .p_y(py[t*16 +: 16]), .p_last(pl[t]),
            .frame_end(f_done_tr[t]),
            .c_valid(cv[t]), .c_ready(cr[t]),
            .c_x0(cx0), .c_y0(cy0), .c_x1(cx1), .c_y1(cy1), .c_x2(cx2), .c_y2(cy2), .c_x3(cx3), .c_y3(cy3),
            .c_npts(cn), .c_seq(cs), .c_near_border(cnb), .c_win(cw),
            .frame_done(pf_done[t]), .frame_contours(pf_cont[t*16 +: 16]), .frame_ovf_points(pf_ovfp[t]),
            .n_contours(unused_ncont), .ovf_points(unused_ovfp), .busy(unused_busy),
            .r_valid(unused_r_valid), .r_reason(unused_r_reason), .r_seq(unused_r_seq), .r_cycles(unused_r_cycles));
        assign cdata[t*164 +: 164] = {3'd0, cnb, cs, cn, cy3, cx3, cy2, cx2, cy1, cx1, cy0, cx0};
        wire [1:0] unused_cw = cw;
    end endgenerate

    // tracer overflow flag captured at the tracer's frame end (polyfit's done comes later)
    always @(posedge clk) begin
        if (!rst_n) ovf_c_q <= 3'd0;
        else begin
            if (trace_start) ovf_c_q <= 3'd0;
            ovf_c_q <= (trace_start ? 3'd0 : ovf_c_q) | (f_done_tr & ovf_c);
        end
    end
    wire [47:0] unused_fcount = f_count;

    // ---------------- candidate mux ----------------
    wire cm_idle, footer_fire;
    ae_candmux u_cm (
        .clk(clk), .rst_n(rst_n), .c_valid(cv), .c_ready(cr), .c_data(cdata),
        .f_done(pf_done), .f_contours(pf_cont), .f_ovf_contours(ovf_c_q), .f_ovf_points(pf_ovfp),
        .m_tdata(m_axis_cand_tdata), .m_tvalid(m_axis_cand_tvalid), .m_tready(m_axis_cand_tready),
        .m_tlast(m_axis_cand_tlast), .idle(cm_idle), .frames(st_frames), .last_cands(st_cands),
        .last_contours(st_cont), .last_ovf(last_ovf), .sticky_ovf(sticky_ovf), .footer_fire(footer_fire));
    wire unused_cm_idle = cm_idle;

    // back end (polyfit + candmux) holds one frame at a time
    always @(posedge clk) begin
        if (!rst_n) backend_busy <= 1'b0;
        else if (trace_start) backend_busy <= 1'b1;
        else if (footer_fire) backend_busy <= 1'b0;
    end

    // ---------------- status counters ----------------
    always @(posedge clk) begin
        if (!rst_n) begin
            st_stalls <= 32'd0; st_lastcyc <= 32'd0; cyc_since <= 32'd0;
            st_err_short <= 32'd0; st_err_tlast <= 32'd0;
        end else begin
            if (s_axis_video_tvalid && !s_axis_video_tready) st_stalls <= st_stalls + 32'd1;
            if (err_short_frame) st_err_short <= st_err_short + 32'd1;
            if (err_tlast) st_err_tlast <= st_err_tlast + 32'd1;
            cyc_since <= footer_fire ? 32'd1 : cyc_since + 32'd1;
            if (footer_fire) st_lastcyc <= cyc_since;   // frame period (footer to footer)
        end
    end
    wire unused_misc = writer_stall ^ wside ^ tside;
endmodule
