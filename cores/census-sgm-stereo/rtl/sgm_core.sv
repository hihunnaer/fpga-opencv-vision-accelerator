// Cost volume + SGM aggregation + S adder + WTA argmin.
// Stage names (one ce tick apart):
//   a : census output (codes + sideband), row-buffer reads are issued here
//   b : cost register
//   c : path L registers (H loop and the three row-buffer paths)
//   d : S register (8 b per disparity)
//   e : WTA result after WTA_LAT ticks
module sgm_core #(
    parameter D = 64,
    parameter PATHS = 4,           // 4 = H + TL + T + TR, 3 = TL + T + TR
    parameter AW = 10,
    parameter MIN_W = 16,
    parameter WTA_REG_EVERY = 2,
    parameter DIAG_MIN_REG_EVERY = 0,
    parameter II = 1,
    parameter LRU = 0,             // 1: left-right check + uniqueness ratio (post_wta)
    parameter SUBPIX = 0,          // 1: Q4 parabola sub-pixel output (post_wta)
    parameter CB = 24              // census code bits (24: 5x5, 48: 7x7)
) (
    input  wire           clk,
    input  wire           ce,
    input  wire           ce_b,
    input  wire           rst,
    input  wire [CB-1:0]  cl,
    input  wire [CB-1:0]  cr,
    input  wire           live_a,
    input  wire [10:0]    x_a,
    input  wire signed [12:0] y_a,
    input  wire [10:0]    W,
    input  wire [11:0]    H,
    input  wire [5:0]     p1,
    input  wire [5:0]     p2,
    input  wire           lr_en,
    input  wire [2:0]     lr_thr,
    input  wire [6:0]     uniq,
    output wire [$clog2(D)+4*SUBPIX-1:0] disp,
    output wire           bad_e,
    output wire           live_e,
    output wire [10:0]    x_e,
    output wire signed [12:0] y_e
);
    localparam DB = $clog2(D);
    localparam WTA_LAT = (WTA_REG_EVERY == 0) ? 0 : (DB + WTA_REG_EVERY - 1) / WTA_REG_EVERY;

    wire in_frame_a = live_a && (y_a >= 0) && (y_a < $signed({1'b0, H}));

    // ---------------- stage b: cost ----------------
    wire [D*5-1:0] cost;
    cost_unit #(.D(D), .CB(CB)) u_cost (.clk(clk), .ce(ce), .cl(cl), .cr(cr), .x(x_a), .cost(cost));
    reg        lb, vb;
    reg [10:0] xb;
    reg signed [12:0] yb;
    always @(posedge clk) begin
        if (rst) begin lb <= 1'b0; vb <= 1'b0; end
        else if (ce) begin lb <= live_a; vb <= in_frame_a; end
        if (ce) begin xb <= x_a; yb <= y_a; end
    end

    // ---------------- stage c: paths ----------------
    wire [D*6-1:0] l_tl, l_t, l_tr, l_h;
    path_diag #(.D(D), .DX(-1), .AW(AW), .MIN_REG_EVERY(DIAG_MIN_REG_EVERY), .MIN_W(MIN_W), .II(II)) u_tl (
        .clk(clk), .ce(ce), .ce_b(ce_b), .rst(rst), .xa(x_a), .ya(y_a), .va(in_frame_a),
        .en(vb), .xb(xb), .yb(yb), .W(W), .cost(cost), .p1(p1), .p2(p2), .L(l_tl));
    path_diag #(.D(D), .DX(0), .AW(AW), .MIN_REG_EVERY(DIAG_MIN_REG_EVERY), .MIN_W(MIN_W), .II(II)) u_t (
        .clk(clk), .ce(ce), .ce_b(ce_b), .rst(rst), .xa(x_a), .ya(y_a), .va(in_frame_a),
        .en(vb), .xb(xb), .yb(yb), .W(W), .cost(cost), .p1(p1), .p2(p2), .L(l_t));
    path_diag #(.D(D), .DX(1), .AW(AW), .MIN_REG_EVERY(DIAG_MIN_REG_EVERY), .MIN_W(MIN_W), .II(II)) u_tr (
        .clk(clk), .ce(ce), .ce_b(ce_b), .rst(rst), .xa(x_a), .ya(y_a), .va(in_frame_a),
        .en(vb), .xb(xb), .yb(yb), .W(W), .cost(cost), .p1(p1), .p2(p2), .L(l_tr));
    generate
        if (PATHS == 4) begin : hpath
            wire [5:0] m_h;
            path_h #(.D(D), .II(II)) u_h (.clk(clk), .ce(ce), .ce_b(ce_b), .en(vb), .restart(xb == 11'd0),
                                 .cost(cost), .p1(p1), .p2(p2), .L(l_h), .m(m_h));
        end else begin : nohpath
            assign l_h = {D*6{1'b0}};
        end
    endgenerate

    reg        lc;
    reg [10:0] xc;
    reg signed [12:0] yc;
    always @(posedge clk) begin
        if (rst) lc <= 1'b0;
        else if (ce) lc <= lb;
        if (ce) begin xc <= xb; yc <= yb; end
    end

    // ---------------- stage d: S = sum of paths (8 b; bound 4 x 63 = 252) ----------------
    reg [D*8-1:0] S;
    genvar d;
    generate
        for (d = 0; d < D; d = d + 1) begin : gs
            wire [9:0] sum = {4'd0, l_tl[d*6 +: 6]} + {4'd0, l_t[d*6 +: 6]} +
                             {4'd0, l_tr[d*6 +: 6]} + {4'd0, l_h[d*6 +: 6]};
            always @(posedge clk) if (ce) S[d*8 +: 8] <= sum[7:0];
`ifdef FORMAL
            always @* if (lc) assert (sum[9:8] == 2'b00);
`endif
`ifdef SIM_ASSERT
            always @(posedge clk) if (ce && lc && sum[9:8] != 2'b00)
                $error("S overflow d=%0d", d);
`endif
        end
    endgenerate
    reg        ld;
    reg [10:0] xd;
    reg signed [12:0] yd;
    always @(posedge clk) begin
        if (rst) ld <= 1'b0;
        else if (ce) ld <= lc;
        if (ce) begin xd <= xc; yd <= yc; end
    end

    // ---------------- stage e: WTA ----------------
    wire [7:0] smin;
    wire [DB-1:0] disp_w;
    wire          live_w;
    wire [10:0]   x_w;
    wire signed [12:0] y_w;
    argmin_tree #(.N(D), .W(8), .REG_EVERY(WTA_REG_EVERY)) u_wta (
        .clk(clk), .ce(ce), .din(S), .idx(disp_w), .vmin(smin));

    generate
        if (WTA_LAT == 0) begin : nodly
            assign live_w = ld; assign x_w = xd; assign y_w = yd;
        end else begin : dly
            reg [WTA_LAT-1:0] lv;
            reg [11*WTA_LAT-1:0] xv;
            reg [13*WTA_LAT-1:0] yv;
            integer i;
            always @(posedge clk) begin
                if (rst) lv <= {WTA_LAT{1'b0}};
                else if (ce) begin
                    lv[0] <= ld;
                    for (i = 1; i < WTA_LAT; i = i + 1) lv[i] <= lv[i-1];
                end
                if (ce) begin
                    xv[0 +: 11] <= xd;
                    yv[0 +: 13] <= yd;
                    for (i = 1; i < WTA_LAT; i = i + 1) begin
                        xv[i*11 +: 11] <= xv[(i-1)*11 +: 11];
                        yv[i*13 +: 13] <= yv[(i-1)*13 +: 13];
                    end
                end
            end
            assign live_w = lv[WTA_LAT-1];
            assign x_w = xv[11*(WTA_LAT-1) +: 11];
            assign y_w = yv[13*(WTA_LAT-1) +: 13];
        end
    endgenerate

    // ---------------- optional post-WTA stage (LR check, uniqueness, sub-pixel) ----------------
    post_wta #(.D(D), .LRU(LRU), .SUBPIX(SUBPIX), .WTA_LAT(WTA_LAT)) u_post (
        .clk(clk), .ce(ce), .rst(rst), .S_d(S), .x_d(xd),
        .disp_e(disp_w), .live_e(live_w), .x_e(x_w), .y_e(y_w),
        .lr_en(lr_en), .lr_thr(lr_thr), .uniq(uniq),
        .dval(disp), .bad(bad_e), .live_o(live_e), .x_o(x_e), .y_o(y_e));
endmodule
