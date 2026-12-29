// 3x3 median of the disparity stream, cv2.medianBlur(.,3) semantics (replicate
// border). Same virtual-raster scheme as census5x5 with radius 1: the centre lags
// the input by 1 row + 1 column (W+1 ticks). Two previous rows live in one packed
// line-buffer RAM. Also outputs the unfiltered centre so MEDIAN_EN does not change
// the latency. The 19-exchange network is split over two pipeline stages.
module median3x3 #(
    parameter DB = 6,
    parameter AW = 10,
    parameter FW = 0,                // 1: carry a per-pixel flag to the centre output (ctr_flag)
    parameter SPLIT_B = 0            // 1: med9_b over two stages (+1 tick latency; used by the II=2 build)
) (
    input  wire              clk,
    input  wire              ce,
    input  wire              rst,
    input  wire              live_in,
    input  wire [DB-1:0]     din,
    input  wire              din_flag,  // used when FW = 1
    input  wire [10:0]       x_in,
    input  wire signed [12:0] y_in,
    input  wire [10:0]       W,
    input  wire [11:0]       H,
    output reg  [DB-1:0]     med,
    output reg  [DB-1:0]     ctr,
    output reg               ctr_flag,  // flag of the centre pixel (0 when FW = 0)
    output reg               live_out,
    output reg  [10:0]       x_out,
    output reg  signed [12:0] y_out
);
    // opt_med9 exchange network (19 compare-exchange operations), split into two
    // pipeline halves: med9_a = first 9 exchanges (sort each group of three),
    // med9_b = remaining 10 exchanges, result in p4.
    function [9*DB-1:0] med9_a;
        input [9*DB-1:0] v;
        reg [DB-1:0] p0, p1, p2, p3, p4, p5, p6, p7, p8, t;
        begin
            p0 = v[0*DB +: DB]; p1 = v[1*DB +: DB]; p2 = v[2*DB +: DB];
            p3 = v[3*DB +: DB]; p4 = v[4*DB +: DB]; p5 = v[5*DB +: DB];
            p6 = v[6*DB +: DB]; p7 = v[7*DB +: DB]; p8 = v[8*DB +: DB];
            if (p1 > p2) begin t = p1; p1 = p2; p2 = t; end
            if (p4 > p5) begin t = p4; p4 = p5; p5 = t; end
            if (p7 > p8) begin t = p7; p7 = p8; p8 = t; end
            if (p0 > p1) begin t = p0; p0 = p1; p1 = t; end
            if (p3 > p4) begin t = p3; p3 = p4; p4 = t; end
            if (p6 > p7) begin t = p6; p6 = p7; p7 = t; end
            if (p1 > p2) begin t = p1; p1 = p2; p2 = t; end
            if (p4 > p5) begin t = p4; p4 = p5; p5 = t; end
            if (p7 > p8) begin t = p7; p7 = p8; p8 = t; end
            med9_a = {p8, p7, p6, p5, p4, p3, p2, p1, p0};
        end
    endfunction
    function [9*DB-1:0] med9_b1;          // first 7 exchanges of med9_b
        input [9*DB-1:0] v;
        reg [DB-1:0] p0, p1, p2, p3, p4, p5, p6, p7, p8, t;
        begin
            p0 = v[0*DB +: DB]; p1 = v[1*DB +: DB]; p2 = v[2*DB +: DB];
            p3 = v[3*DB +: DB]; p4 = v[4*DB +: DB]; p5 = v[5*DB +: DB];
            p6 = v[6*DB +: DB]; p7 = v[7*DB +: DB]; p8 = v[8*DB +: DB];
            if (p0 > p3) begin t = p0; p0 = p3; p3 = t; end
            if (p5 > p8) begin t = p5; p5 = p8; p8 = t; end
            if (p4 > p7) begin t = p4; p4 = p7; p7 = t; end
            if (p3 > p6) begin t = p3; p3 = p6; p6 = t; end
            if (p1 > p4) begin t = p1; p1 = p4; p4 = t; end
            if (p2 > p5) begin t = p2; p2 = p5; p5 = t; end
            if (p4 > p7) begin t = p4; p4 = p7; p7 = t; end
            med9_b1 = {p8, p7, p6, p5, p4, p3, p2, p1, p0};
        end
    endfunction
    function [DB-1:0] med9_b2;            // last 3 exchanges (only p2, p4, p6 take part)
        input [3*DB-1:0] v;               // {p6, p4, p2}
        reg [DB-1:0] p2, p4, p6, t;
        begin
            p2 = v[0*DB +: DB]; p4 = v[1*DB +: DB]; p6 = v[2*DB +: DB];
            if (p4 > p2) begin t = p4; p4 = p2; p2 = t; end
            if (p6 > p4) begin t = p6; p6 = p4; p4 = t; end
            if (p4 > p2) begin t = p4; p4 = p2; p2 = t; end
            med9_b2 = p4;
        end
    endfunction
    function [DB-1:0] med9_b;
        input [9*DB-1:0] v;
        reg [DB-1:0] p0, p1, p2, p3, p4, p5, p6, p7, p8, t;
        begin
            p0 = v[0*DB +: DB]; p1 = v[1*DB +: DB]; p2 = v[2*DB +: DB];
            p3 = v[3*DB +: DB]; p4 = v[4*DB +: DB]; p5 = v[5*DB +: DB];
            p6 = v[6*DB +: DB]; p7 = v[7*DB +: DB]; p8 = v[8*DB +: DB];
            if (p0 > p3) begin t = p0; p0 = p3; p3 = t; end
            if (p5 > p8) begin t = p5; p5 = p8; p8 = t; end
            if (p4 > p7) begin t = p4; p4 = p7; p7 = t; end
            if (p3 > p6) begin t = p3; p3 = p6; p6 = t; end
            if (p1 > p4) begin t = p1; p1 = p4; p4 = t; end
            if (p2 > p5) begin t = p2; p2 = p5; p5 = t; end
            if (p4 > p7) begin t = p4; p4 = p7; p7 = t; end
            if (p4 > p2) begin t = p4; p4 = p2; p2 = t; end
            if (p6 > p4) begin t = p6; p6 = p4; p4 = t; end
            if (p4 > p2) begin t = p4; p4 = p2; p2 = t; end
            med9_b = p4;
        end
    endfunction

    localparam RW = (2 * DB + FW + 17) / 18 * 18;
    reg  [DB-1:0] p0;
    reg  [10:0]   x0;
    reg  signed [12:0] y0;
    reg           l0;
    reg           f0;
    wire [RW-1:0] rd;
    // RAM word: [DB-1:0] row-1, [2DB-1:DB] row-2, [2DB] flag of row-1 (FW = 1).
    // A valid centre (0 <= y_m < H) is never clamped, so it always comes from the row-1 slot.
    wire [RW-1:0] wd;
    generate
        if (FW != 0) begin : wf
            assign wd = {{(RW-2*DB-1){1'b0}}, f0, rd[DB-1:0], p0};
        end else begin : wnf
            assign wd = {{(RW-2*DB){1'b0}}, rd[DB-1:0], p0};
        end
    endgenerate
    sdp_banked #(.WIDTH(RW), .AW(AW)) u_lb (
        .clk(clk), .we(ce & l0), .waddr(x0[AW-1:0]), .wdata(wd),
        .re(ce), .raddr(x_in[AW-1:0]), .rdata(rd));
    always @(posedge clk) begin
        if (rst) l0 <= 1'b0;
        else if (ce) l0 <= live_in;
        if (ce) begin p0 <= din; f0 <= (FW != 0) & din_flag; x0 <= x_in; y0 <= y_in; end
    end

    // vertical clamp; rows: j=0 -> y0, j=1 -> y0-1, j=2 -> y0-2
    wire [3*DB-1:0] rows = {rd[2*DB-1:0], p0};
    wire signed [12:0] ym = y0 - 13'sd1;
    // Row selects (k = 0..2 is dy = -1..+1). Only centres 0 <= ym < H (y0 in [1, H]) are ever
    // output, and there the clamp reduces to two equality tests on the incoming row:
    //   k=0: row ym-1 -> j = 2, clamped to row 0 (j = 1) when y0 == 1
    //   k=1: the centre row -> j = 1
    //   k=2: row ym+1 -> j = 0, clamped to row H-1 (j = 1) when y0 == H
    // (other rows are dead; their window content is never used)
    reg  [5:0] jnew, jsel;                    // 3 x 2-bit row selects, registered with y0
    integer k;
    always @* begin
        jnew[1:0] = (y_in == 13'sd1) ? 2'd1 : 2'd2;
        jnew[3:2] = 2'd1;
        jnew[5:4] = (y_in == $signed({1'b0, H})) ? 2'd1 : 2'd0;
    end
    always @(posedge clk) if (ce) jsel <= jnew;
    reg  [3*DB-1:0] colv;
    always @* begin
        colv = {3*DB{1'b0}};
        for (k = 0; k < 3; k = k + 1) begin
            case (jsel[k*2 +: 2])
                2'd0:    colv[k*DB +: DB] = rows[0*DB +: DB];
                2'd1:    colv[k*DB +: DB] = rows[1*DB +: DB];
                default: colv[k*DB +: DB] = rows[2*DB +: DB];
            endcase
        end
    end

    reg [3*DB-1:0] s0, s1, s2;
    reg [10:0] sx0, sx1;
    reg signed [12:0] sy0, sy1;
    reg sl0, sl1;
    reg [1:0] sf0, sf1;               // {x==W-1, x==0}, computed as the column enters s0
    reg       cf0, cf1;               // flag of the column's centre row (row-1 slot)
    wire      cflag = (FW != 0) & rd[2*DB];
    always @(posedge clk) begin
        if (rst) begin sl0 <= 1'b0; sl1 <= 1'b0; end
        else if (ce) begin sl0 <= l0; sl1 <= sl0; end
        if (ce) begin
            s0 <= colv; s1 <= s0; s2 <= s1;
            sx0 <= x0; sx1 <= sx0;
            sy0 <= ym; sy1 <= sy0;
            sf0 <= {(x0 == W - 11'd1), (x0 == 11'd0)}; sf1 <= sf0;
            cf0 <= cflag; cf1 <= cf0;
        end
    end

    // horizontal clamp: centre column is s1
    wire [3*DB-1:0] cl = sf1[0] ? s1 : s2;   // dx = -1
    wire [3*DB-1:0] cr = sf1[1] ? s1 : s0;   // dx = +1
    wire [9*DB-1:0] win = {cr, s1, cl};

    // two-stage median network
    wire [9*DB-1:0] half_new = med9_a(win);
    reg  [9*DB-1:0] half;
    reg  [DB-1:0]   ctr_a;
    reg             cfa;
    reg  [10:0]     x_a;
    reg  signed [12:0] y_a;
    reg             l_a;
    // stage b: med9_b in one stage (SPLIT_B = 0) or over two stages (SPLIT_B = 1); the
    // sideband is delayed to match (q_* registers)
    wire [DB-1:0]   mnew;
    reg  [DB-1:0]   ctr_q;
    reg             cf_q;
    reg  [10:0]     x_q;
    reg  signed [12:0] y_q;
    reg             l_q;
    generate
        if (SPLIT_B != 0) begin : sb
            reg  [3*DB-1:0] half2;                 // {p6, p4, p2} after med9_b1
            /* verilator lint_off UNUSEDSIGNAL */
            wire [9*DB-1:0] b1 = med9_b1(half);    // only p2, p4, p6 continue
            /* verilator lint_on UNUSEDSIGNAL */
            assign mnew = med9_b2(half2);
            always @(posedge clk) begin
                if (rst) l_q <= 1'b0;
                else if (ce) l_q <= l_a;
                if (ce) begin
                    half2 <= {b1[6*DB +: DB], b1[4*DB +: DB], b1[2*DB +: DB]};
                    ctr_q <= ctr_a; cf_q <= cfa; x_q <= x_a; y_q <= y_a;
                end
            end
        end else begin : nb
            assign mnew = med9_b(half);
            always @* begin
                l_q = l_a; ctr_q = ctr_a; cf_q = cfa; x_q = x_a; y_q = y_a;
            end
        end
    endgenerate
    always @(posedge clk) begin
        if (rst) begin l_a <= 1'b0; live_out <= 1'b0; end
        else if (ce) begin l_a <= sl1; live_out <= l_q; end
        if (ce) begin
            half  <= half_new;
            ctr_a <= s1[1*DB +: DB];
            cfa   <= cf1;
            ctr_flag <= cf_q;
            x_a   <= sx1;
            y_a   <= sy1;
            med   <= mnew;
            ctr   <= ctr_q;
            x_out <= x_q;
            y_out <= y_q;
        end
    end
endmodule
