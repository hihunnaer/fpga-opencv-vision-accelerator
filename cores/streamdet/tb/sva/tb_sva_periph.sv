// Random-stimulus bench (Verilator only) that exercises every periphery module with the bound
// SVA checkers active (run: tb/sva/run_sva.sh). Pass = no assertion fires, "SVA PASS" printed.
`timescale 1ns/1ps
module tb_sva_periph;
    reg clk = 0, rst_n = 0;
    always #5 clk = ~clk;
    localparam int W = 16, H = 16;

    // ---------------------------------------------------------------- video -> in -> pool
    reg  [7:0] tdata; reg tvalid, tuser, tlast;
    wire tready;
    wire iv, isof, ieol; wire [7:0] id;
    wire ir;
    wire fiv, fir, fid;
    wire [31:0] fc, ec, dc, sc; wire evt, fopen;
    wire fov, fod; wire [3:0] fol;
    reg  fo_rd;
    sd_in_stage u_in (.clk(clk), .rst_n(rst_n), .cfg_w(11'(W)), .cfg_h(11'(H)),
        .s_axis_tdata(tdata), .s_axis_tvalid(tvalid), .s_axis_tready(tready),
        .s_axis_tuser(tuser), .s_axis_tlast(tlast),
        .m_valid(iv), .m_ready(ir), .m_data(id), .m_sof(isof), .m_eol(ieol),
        .fi_valid(fiv), .fi_ready(fir), .fi_dropped(fid),
        .frame_cnt(fc), .err_cnt(ec), .drop_cnt(dc), .stall_cnt(sc), .err_evt(evt), .in_busy(fopen));
    sd_fifo #(.WIDTH(1), .DEPTH(8)) u_fi (.clk(clk), .rst_n(rst_n), .s_valid(fiv), .s_ready(fir),
        .s_data(fid), .m_valid(fov), .m_ready(fo_rd), .m_data(fod), .level(fol));
    wire pv, psof, peol; wire [7:0] pd; reg pr;
    sd_maxpool2 #(.C(1), .MAX_W(32)) u_pool (.clk(clk), .rst_n(rst_n), .cfg_w(11'(W)), .cfg_h(11'(H)),
        .s_valid(iv), .s_ready(ir), .s_data(id), .s_sof(isof), .s_eol(ieol),
        .m_valid(pv), .m_ready(pr), .m_data(pd), .m_sof(psof), .m_eol(peol));
    wire qv, qsof, qeol; wire [7:0] qd; reg qr; wire [3:0] ql;
    sd_fifo #(.WIDTH(10), .DEPTH(5)) u_q (.clk(clk), .rst_n(rst_n), .s_valid(pv), .s_ready(),
        .s_data({pd, psof, peol}), .m_valid(qv), .m_ready(qr), .m_data({qd, qsof, qeol}), .level(ql));
    // pool must not be back-pressured by the FIFO in this bench: pr = FIFO s_ready
    assign pr_w = u_q.s_ready;
    wire pr_w;
    always @* pr = pr_w;

    // ---------------------------------------------------------------- peak -> fmt
    reg hv; reg [191:0] hd; reg hsof, heol; wire hr;
    wire dv, dr, deof; wire [5:0] dy, dx; wire [3:0] dcls; wire [15:0] dsc; wire [9:0] dw, dh;
    reg  fi2v; wire fi2r; wire fi2ov, fi2or, fi2od; wire [3:0] fi2l;
    wire [63:0] mt; wire mv, ml; reg mr; wire [31:0] detc, ftc; wire [4:0] ol;
    sd_peak #(.MAX_WG(8)) u_peak (.clk(clk), .rst_n(rst_n), .cfg_wg(8'd4), .cfg_hg(8'd3),
        .cfg_thresh(16'hFFF0), .s_valid(hv), .s_ready(hr), .s_data(hd), .s_sof(hsof), .s_eol(heol),
        .m_valid(dv), .m_ready(dr), .m_eof(deof), .m_y(dy), .m_x(dx), .m_cls(dcls), .m_score(dsc),
        .m_w(dw), .m_h(dh));
    sd_fifo #(.WIDTH(1), .DEPTH(8)) u_fi2 (.clk(clk), .rst_n(rst_n), .s_valid(fi2v), .s_ready(fi2r),
        .s_data(1'b0), .m_valid(fi2ov), .m_ready(fi2or), .m_data(fi2od), .level(fi2l));
    sd_det_fmt #(.OUT_DEPTH(16)) u_fmt (.clk(clk), .rst_n(rst_n), .s_valid(dv), .s_ready(dr),
        .s_eof(deof), .s_y(dy), .s_x(dx), .s_cls(dcls), .s_score(dsc), .s_w(dw), .s_h(dh),
        .fi_valid(fi2ov), .fi_ready(fi2or), .fi_dropped(fi2od),
        .m_axis_tdata(mt), .m_axis_tvalid(mv), .m_axis_tready(mr), .m_axis_tlast(ml),
        .det_cnt(detc), .footer_cnt(ftc), .out_level(ol));

    // ---------------------------------------------------------------- csr
    reg [7:0] awa, ara; reg awv, wv, bre, arv, rre; reg [31:0] wd;
    wire awr, wr, bv, arr, rv; wire [1:0] br, rr; wire [31:0] rd;
    wire [10:0] cw, ch; wire [15:0] cth;
    sd_axil_csr #(.F(4), .FOLD_CFG(32'h01020304)) u_csr (.clk(clk), .rst_n(rst_n),
        .s_axil_awaddr(awa), .s_axil_awvalid(awv), .s_axil_awready(awr),
        .s_axil_wdata(wd), .s_axil_wstrb(4'hF), .s_axil_wvalid(wv), .s_axil_wready(wr),
        .s_axil_bresp(br), .s_axil_bvalid(bv), .s_axil_bready(bre),
        .s_axil_araddr(ara), .s_axil_arvalid(arv), .s_axil_arready(arr),
        .s_axil_rdata(rd), .s_axil_rresp(rr), .s_axil_rvalid(rv), .s_axil_rready(rre),
        .cfg_img_w(cw), .cfg_img_h(ch), .cfg_thresh(cth),
        .err_evt(evt), .busy(fopen), .frame_cnt(fc), .det_cnt(detc), .err_cnt(ec), .drop_cnt(dc),
        .stall_cnt(sc), .footer_cnt(ftc));

    // ---------------------------------------------------------------- stimulus
    integer pix, r, c;
    reg [31:0] cyc = 0;
    always @(posedge clk) cyc <= cyc + 1;
    integer hr_r, hr_c;
    initial begin
        tvalid = 0; tuser = 0; tlast = 0; tdata = 0;
        hv = 0; hd = 0; hsof = 0; heol = 0; fi2v = 0;
        awv = 0; wv = 0; arv = 0; bre = 0; rre = 0; awa = 0; ara = 0; wd = 0;
        mr = 0; qr = 0; fo_rd = 0;
        pix = 0; hr_r = 0; hr_c = 0;
        repeat (5) @(posedge clk);
        rst_n = 1;
    end
    // video source: legal frames with occasional protocol errors, random gaps; AXI-legal
    always @(posedge clk) if (rst_n) begin
        if (!tvalid || tready) begin
            if ($urandom % 4 != 0) begin
                r = (pix / W) % H; c = pix % W;
                tvalid <= 1;
                tdata  <= 8'($urandom);
                tuser  <= (r == 0 && c == 0) || ($urandom % 3000 == 0);
                tlast  <= (c == W - 1) ^ ($urandom % 700 == 0);
                pix = pix + 1;
            end else tvalid <= 0;
        end
        fo_rd <= ($urandom % 50) == 0;
        // alternate light / very heavy m_axis back-pressure phases of 4096 clocks
        mr    <= cyc[12] ? (($urandom % 64) == 0) : (($urandom % 2) == 0);
        qr    <= cyc[13] ? (($urandom % 3) != 0) : (($urandom % 40) == 0);
        // head cells, 4x3 grid
        if (!hv || hr) begin
            if ($urandom % 2 == 0) begin
                hv   <= 1;
                hd   <= {$urandom, $urandom, $urandom, $urandom, $urandom, $urandom};
                hsof <= (hr_r == 0 && hr_c == 0);
                heol <= (hr_c == 3);
                if (hr_c == 3) begin hr_c = 0; hr_r = (hr_r == 2) ? 0 : hr_r + 1; end
                else hr_c = hr_c + 1;
            end else hv <= 0;
        end
        fi2v <= fi2r && ($urandom % 8 == 0);
        // csr: random reads, occasional writes to THRESH, random B/R ready
        if (!arv || arr) begin arv <= ($urandom % 5 == 0); ara <= 8'($urandom % 16) << 2; end
        if (!awv || awr) begin awv <= ($urandom % 9 == 0); awa <= 8'h10; end
        if (!wv || wr)   begin wv <= ($urandom % 9 == 0); wd <= $urandom; end
        bre <= $urandom % 2;
        rre <= $urandom % 2;
    end
    initial begin
        repeat (200000) @(posedge clk);
        $display("SVA PASS: frames=%0d err=%0d drop=%0d footers=%0d dets=%0d", fc, ec, dc, ftc, detc);
        $finish;
    end
endmodule
