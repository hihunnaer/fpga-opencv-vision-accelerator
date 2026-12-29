// Census 5x5 + SGM stereo engine, 1 pixel pair per clock, AXI4-Stream video in/out.
//
// s_axis: TDATA[15:0] = {right[7:0], left[7:0]} rectified gray pair (LSB = left),
//         TUSER[0] = SOF on the first pixel, TLAST = EOL on the last pixel of each row.
// m_axis: TDATA[7:0] = disparity (0xFF = invalid, x < D when INVALIDATE_LEFT=1),
//         identical framing (TUSER = SOF, TLAST = EOL), one output per input pixel.
// Single clock, global clock-enable stall; the 2-entry output skid buffer decouples
// m_axis_tready from the clock enable (ce_ok is a registered-state decode).
module sgm_top #(
    parameter D = 64,
    parameter PATHS = 4,
    parameter AW = 10,                   // row-buffer depth 2^AW = max WIDTH
    parameter MIN_W = 16,
    parameter WTA_REG_EVERY = 2,
    parameter DIAG_MIN_REG_EVERY = 0,
    parameter II = 1,                    // 1: one pixel per clock; 2: one pixel per two clocks (2-cycle loop)
    parameter LRU = 0,                   // 1: left-right check + uniqueness ratio (registers LR_CTRL, UNIQ)
    parameter SUBPIX = 0,                // 1: Q4 sub-pixel output, m_axis_tdata 16 b (disparity*16, 0xFFFF invalid)
    parameter CENSUS_R = 2               // 2: census 5x5 (24 b); 3: census 7x7 (48 b, cost = popcount >> 1)
) (
    input  wire        clk,
    input  wire        rst,
    // AXI4-Stream in
    input  wire [15:0] s_axis_tdata,
    input  wire        s_axis_tvalid,
    output wire        s_axis_tready,
    input  wire        s_axis_tuser,
    input  wire        s_axis_tlast,
    // AXI4-Stream out
    output wire [(SUBPIX != 0 ? 16 : 8)-1:0] m_axis_tdata,
    output wire        m_axis_tvalid,
    input  wire        m_axis_tready,
    output wire        m_axis_tuser,
    output wire        m_axis_tlast,
    // AXI4-Lite
    input  wire [7:0]  s_axil_awaddr,
    input  wire        s_axil_awvalid,
    output wire        s_axil_awready,
    input  wire [31:0] s_axil_wdata,
    input  wire [3:0]  s_axil_wstrb,
    input  wire        s_axil_wvalid,
    output wire        s_axil_wready,
    output wire [1:0]  s_axil_bresp,
    output wire        s_axil_bvalid,
    input  wire        s_axil_bready,
    input  wire [7:0]  s_axil_araddr,
    input  wire        s_axil_arvalid,
    output wire        s_axil_arready,
    output wire [31:0] s_axil_rdata,
    output wire [1:0]  s_axil_rresp,
    output wire        s_axil_rvalid,
    input  wire        s_axil_rready
);
    localparam DB = $clog2(D);
    localparam OW = DB + 4 * SUBPIX;              // disparity width into the median (Q4 with SUBPIX)
    localparam OUTW = (SUBPIX != 0) ? 16 : 8;     // m_axis_tdata width

    // ---------------- registers ----------------
    wire        enable, r_med, r_inv, r_lr;
    wire [2:0]  r_lrt;
    wire [6:0]  r_uq;
    wire [10:0] r_w;
    wire [11:0] r_h;
    wire [5:0]  r_p1, r_p2;
    wire [3:0]  err_set;
    wire        eof_push;
    reg  [31:0] cyc_cnt, last_cycles;
    axil_regs #(.D(D), .PATHS(PATHS), .MIN_W(MIN_W), .MAX_W(1 << AW), .LRU(LRU), .SUBPIX(SUBPIX)) u_regs (
        .clk(clk), .rst(rst),
        .awaddr(s_axil_awaddr), .awvalid(s_axil_awvalid), .awready(s_axil_awready),
        .wdata(s_axil_wdata), .wstrb(s_axil_wstrb), .wvalid(s_axil_wvalid), .wready(s_axil_wready),
        .bresp(s_axil_bresp), .bvalid(s_axil_bvalid), .bready(s_axil_bready),
        .araddr(s_axil_araddr), .arvalid(s_axil_arvalid), .arready(s_axil_arready),
        .rdata(s_axil_rdata), .rresp(s_axil_rresp), .rvalid(s_axil_rvalid), .rready(s_axil_rready),
        .enable(enable), .width(r_w), .height(r_h), .p1(r_p1), .p2(r_p2),
        .median_en(r_med), .inval_en(r_inv), .lr_en(r_lr), .lr_thr(r_lrt), .uniq(r_uq), .err_set(err_set),
        .frame_done(eof_push), .last_cycles(last_cycles));

    // ---------------- output skid (2 entries) ----------------
    reg  [1:0] cnt;
    reg  [OUTW+1:0] e0, e1;               // {tuser, tlast, data}
    // II=2: ticks only in every other cycle ("slot"); the cycle after a tick (ce_b) is
    // used by path_h / path_diag for the second half of their work.
    reg  slot, ce_b;
    wire ce;
    always @(posedge clk) begin
        if (rst) begin slot <= 1'b0; ce_b <= 1'b0; end
        else begin slot <= ~slot; ce_b <= ce; end
    end
    wire ce_ok = (cnt != 2'd2) && (II == 1 || slot);
    wire push;
    wire [OUTW+1:0] push_d;
    wire pop = m_axis_tvalid && m_axis_tready;
    assign m_axis_tvalid = (cnt != 2'd0);
    assign {m_axis_tuser, m_axis_tlast, m_axis_tdata} = e0;
    always @(posedge clk) begin
        if (rst) begin
            cnt <= 2'd0;
        end else begin
            cnt <= cnt + {1'b0, push} - {1'b0, pop};
            if (pop) e0 <= e1;
            if (push) begin
                if (cnt == 2'd0 || (cnt == 2'd1 && pop)) e0 <= push_d;
                else e1 <= push_d;
            end
        end
    end

    // ---------------- frame guard / tick generator ----------------
    wire        start, t_live;
    wire [15:0] t_pix;
    wire [10:0] t_x, W;
    wire signed [12:0] t_y;
    wire [11:0] H;
    wire        busy;
    frame_guard #(.CENSUS_R(CENSUS_R)) u_guard (
        .clk(clk), .rst(rst), .enable(enable), .w_cfg(r_w), .h_cfg(r_h),
        .s_tdata(s_axis_tdata), .s_tvalid(s_axis_tvalid), .s_tready(s_axis_tready),
        .s_tuser(s_axis_tuser), .s_tlast(s_axis_tlast),
        .ce_ok(ce_ok), .eof_push(eof_push), .ce(ce), .start(start),
        .t_pix(t_pix), .t_x(t_x), .t_y(t_y), .t_live(t_live), .W(W), .H(H),
        .err_set(err_set), .busy(busy));

    reg [5:0] p1, p2;
    reg       med_en, inv_en, lr_en;
    reg [2:0] lr_thr;
    reg [6:0] uniq;
    always @(posedge clk) begin
        if (rst) begin
            p1 <= 6'd4; p2 <= 6'd24; med_en <= 1'b0; inv_en <= 1'b1;
            lr_en <= 1'b0; lr_thr <= 3'd1; uniq <= 7'd0;
            cyc_cnt <= 32'd0; last_cycles <= 32'd0;
        end else begin
            if (start) begin
                p1 <= r_p1; p2 <= r_p2; med_en <= r_med; inv_en <= r_inv;
                lr_en <= r_lr; lr_thr <= r_lrt; uniq <= r_uq;
            end
            if (start) cyc_cnt <= 32'd1;
            else if (busy) cyc_cnt <= cyc_cnt + 32'd1;
            if (eof_push) last_cycles <= cyc_cnt;
        end
    end

    // ---------------- census ----------------
    localparam CB = (2 * CENSUS_R + 1) * (2 * CENSUS_R + 1) - 1;
    wire [CB-1:0] cl, cr;
    wire        live_a;
    wire [10:0] x_a;
    wire signed [12:0] y_a;
    generate
        if (CENSUS_R == 2) begin : c5
            census5x5 #(.AW(AW)) u_cl (
                .clk(clk), .ce(ce), .rst(rst), .live_in(t_live), .pix(t_pix[7:0]), .x_in(t_x), .y_in(t_y),
                .W(W), .H(H), .code(cl), .live_out(live_a), .x_out(x_a), .y_out(y_a));
            /* verilator lint_off PINCONNECTEMPTY */
            census5x5 #(.AW(AW)) u_cr (
                .clk(clk), .ce(ce), .rst(rst), .live_in(t_live), .pix(t_pix[15:8]), .x_in(t_x), .y_in(t_y),
                .W(W), .H(H), .code(cr), .live_out(), .x_out(), .y_out());
            /* verilator lint_on PINCONNECTEMPTY */
        end else begin : cw
            census_win #(.R(CENSUS_R), .AW(AW)) u_cl (
                .clk(clk), .ce(ce), .rst(rst), .live_in(t_live), .pix(t_pix[7:0]), .x_in(t_x), .y_in(t_y),
                .W(W), .H(H), .code(cl), .live_out(live_a), .x_out(x_a), .y_out(y_a));
            /* verilator lint_off PINCONNECTEMPTY */
            census_win #(.R(CENSUS_R), .AW(AW)) u_cr (
                .clk(clk), .ce(ce), .rst(rst), .live_in(t_live), .pix(t_pix[15:8]), .x_in(t_x), .y_in(t_y),
                .W(W), .H(H), .code(cr), .live_out(), .x_out(), .y_out());
            /* verilator lint_on PINCONNECTEMPTY */
        end
    endgenerate

    // ---------------- SGM core ----------------
    wire [OW-1:0] disp;
    wire          bad_e;
    wire          live_e;
    wire [10:0]   x_e;
    wire signed [12:0] y_e;
    sgm_core #(.D(D), .PATHS(PATHS), .AW(AW), .MIN_W(MIN_W), .WTA_REG_EVERY(WTA_REG_EVERY),
               .DIAG_MIN_REG_EVERY(DIAG_MIN_REG_EVERY), .II(II), .LRU(LRU), .SUBPIX(SUBPIX), .CB(CB)) u_core (
        .clk(clk), .ce(ce), .ce_b(ce_b), .rst(rst), .cl(cl), .cr(cr), .live_a(live_a), .x_a(x_a), .y_a(y_a),
        .W(W), .H(H), .p1(p1), .p2(p2), .lr_en(lr_en), .lr_thr(lr_thr), .uniq(uniq),
        .disp(disp), .bad_e(bad_e), .live_e(live_e), .x_e(x_e), .y_e(y_e));

    // ---------------- median + invalidation ----------------
    wire [OW-1:0] med, ctr;
    wire          bad_m;
    wire          live_m;
    wire [10:0]   x_m;
    wire signed [12:0] y_m;
    median3x3 #(.DB(OW), .AW(AW), .FW(LRU != 0 ? 1 : 0), .SPLIT_B(II == 2 ? 1 : 0)) u_med (
        .clk(clk), .ce(ce), .rst(rst), .live_in(live_e), .din(disp), .din_flag(bad_e), .x_in(x_e), .y_in(y_e),
        .W(W), .H(H), .med(med), .ctr(ctr), .ctr_flag(bad_m), .live_out(live_m), .x_out(x_m), .y_out(y_m));

    wire out_valid = live_m && (y_m >= 0) && (y_m < $signed({1'b0, H}));
    wire [OUTW-1:0] dsel = {{(OUTW-OW){1'b0}}, (med_en ? med : ctr)};
    // the LR/uniqueness flag of the centre pixel is applied after the median, before INVALIDATE_LEFT
    wire [OUTW-1:0] dout = (bad_m || (inv_en && ({21'd0, x_m} < D))) ? {OUTW{1'b1}} : dsel;
    wire o_sof = (x_m == 11'd0) && (y_m == 13'sd0);
    wire o_eol = (x_m == W - 11'd1);
    assign push = ce && out_valid;
    assign push_d = {o_sof, o_eol, dout};
    assign eof_push = push && o_eol && (y_m == $signed({1'b0, H}) - 13'sd1);
endmodule
