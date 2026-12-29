// 5x5 census transform, 1 pixel per clock-enable tick, edge-replicate borders.
//
// The input is the *virtual* raster stream produced by sgm_top: every ce tick
// carries one position (x_in, y_in); rows y_in >= H are end-of-frame drain ticks.
// The centre of the window lags the input by 2 rows + 2 columns, i.e. a constant
// 2W+2 ticks in raster order. Centres W-2 and W-1 are emitted while the input is
// already at columns 0 and 1 of the next row; the horizontal clamp mux only uses
// the columns s1..s4 of the centre's own row in that case, so no bubble is needed.
//
// Timing: input at tick t -> RAM read (4 previous rows, packed 1024 x 32 b) ->
// tick t+1: vertical clamp, write back {row-1..row-3, pix} -> column register s0
// -> tick t+2: horizontal clamp + 24 comparisons -> code register (tick t+3).
//
// Bit order: raster dy=-2..2, dx=-2..2 skipping the centre; (dy,dx)=(-2,-2) is bit 23.
module census5x5 #(
    parameter AW = 10
) (
    input  wire              clk,
    input  wire              ce,
    input  wire              rst,
    input  wire              live_in,
    input  wire [7:0]        pix,
    input  wire [10:0]       x_in,
    input  wire signed [12:0] y_in,
    input  wire [10:0]       W,
    input  wire [11:0]       H,
    output reg  [23:0]       code,
    output reg               live_out,
    output reg  [10:0]       x_out,
    output reg  signed [12:0] y_out
);
    // ---------------- stage 0: line-buffer read ----------------
    reg  [7:0]  p0;
    reg  [10:0] x0;
    reg  signed [12:0] y0;
    reg         l0;
    wire [35:0] rd;
    wire [35:0] wd = {4'd0, rd[23:0], p0};
    sdp_banked #(.WIDTH(36), .AW(AW)) u_lb (
        .clk(clk), .we(ce & l0), .waddr(x0[AW-1:0]), .wdata(wd),
        .re(ce), .raddr(x_in[AW-1:0]), .rdata(rd));

    always @(posedge clk) begin
        if (rst) l0 <= 1'b0;
        else if (ce) l0 <= live_in;
        if (ce) begin
            p0 <= pix;
            x0 <= x_in;
            y0 <= y_in;
        end
    end

    // ---------------- stage 1: vertical clamp ----------------
    // rows available: j=0 -> y0 (p0), j=1..4 -> y0-1 .. y0-4 (rd)
    // The RAM output and the row selects (a function of y0 and H only) are registered together
    // (stage 1a), and the 5:1 row muxes run in the next tick (stage 1b). This keeps both the
    // clamp arithmetic and the EBR clock-to-out off the column-register path.
    wire [39:0] rows = {rd[31:0], p0};
    wire signed [12:0] yc = y0 - 13'sd2;
    reg  [14:0] jnew, jsel;                   // 5 x 3-bit row selects
    reg  [39:0] rows1;
    reg  [10:0] x1;
    reg  signed [12:0] yc1;
    reg         l1;
    // Row selects for window row k (dy = k - 2). Only centres 0 <= yc < H are ever output, and
    // for them the edge-replicate clamp reduces to equality tests on the centre row:
    //   default        j = 4 - k                  (row yc + dy)
    //   dy < 0, yc = i (i < -dy)      -> row 0,    j = 2 + i
    //   dy > 0, yc = H-1-i (i < dy)   -> row H-1,  j = 2 - i
    // (rows of dead centres are don't-care). hc0/hc1 = H-1 / H-2 are registered (H is per frame).
    integer k;
    reg  [12:0] hc0, hc1;
    always @(posedge clk) begin
        hc0 <= {1'b0, H} - 13'd1;
        hc1 <= {1'b0, H} - 13'd2;
    end
    wire t0 = (yc == 13'sd0), t1 = (yc == 13'sd1);
    wire b0 = (yc == $signed(hc0)), b1 = (yc == $signed(hc1));
    always @* begin
        jnew[0*3 +: 3] = t0 ? 3'd2 : t1 ? 3'd3 : 3'd4;     // dy = -2
        jnew[1*3 +: 3] = t0 ? 3'd2 : 3'd3;                 // dy = -1
        jnew[2*3 +: 3] = 3'd2;                             // dy =  0
        jnew[3*3 +: 3] = b0 ? 3'd2 : 3'd1;                 // dy = +1
        jnew[4*3 +: 3] = b0 ? 3'd2 : b1 ? 3'd1 : 3'd0;     // dy = +2
    end
    always @(posedge clk) begin
        if (rst) l1 <= 1'b0;
        else if (ce) l1 <= l0;
        if (ce) begin
            jsel  <= jnew;
            rows1 <= rows;
            x1    <= x0;
            yc1   <= yc;
        end
    end
    reg  [39:0] colv;
    always @* begin
        colv = 40'd0;
        for (k = 0; k < 5; k = k + 1) begin
            case (jsel[k*3 +: 3])
                3'd0:    colv[k*8 +: 8] = rows1[7:0];
                3'd1:    colv[k*8 +: 8] = rows1[15:8];
                3'd2:    colv[k*8 +: 8] = rows1[23:16];
                3'd3:    colv[k*8 +: 8] = rows1[31:24];
                default: colv[k*8 +: 8] = rows1[39:32];
            endcase
        end
    end

    reg [39:0] s0, s1, s2, s3, s4;
    reg [10:0] sx0, sx1, sx2;
    reg signed [12:0] sy0, sy1, sy2;
    reg sl0, sl1, sl2;
    // border flags travel with each column (computed when it enters s0, so the
    // W-1 / W-2 comparisons are off the window-select path): {x==W-1, x==W-2, x==1, x==0}
    wire [3:0] fnew = {(x1 == W - 11'd1), (x1 == W - 11'd2), (x1 == 11'd1), (x1 == 11'd0)};
    reg  [3:0] sf0, sf1, sf2;
    always @(posedge clk) begin
        if (rst) begin
            sl0 <= 1'b0; sl1 <= 1'b0; sl2 <= 1'b0;
        end else if (ce) begin
            sl0 <= l1; sl1 <= sl0; sl2 <= sl1;
        end
        if (ce) begin
            s0 <= colv; s1 <= s0; s2 <= s1; s3 <= s2; s4 <= s3;
            sx0 <= x1;  sx1 <= sx0; sx2 <= sx1;
            sf0 <= fnew; sf1 <= sf0; sf2 <= sf1;
            sy0 <= yc1; sy1 <= sy0; sy2 <= sy1;
        end
    end

    // ---------------- stage 2: horizontal clamp + compare ----------------
    // Window column dx=-2..2 at wc[kx*40 +: 40] (kx = dx+2); s_i holds column x_c+2-i.
    // Replicate: dx=-2 -> s2 if x_c==0, s3 if x_c==1; dx=-1 -> s2 if x_c==0;
    //            dx=+1 -> s2 if x_c==W-1; dx=+2 -> s2 if x_c==W-1, s1 if x_c==W-2.
    reg  [199:0] wc;
    reg  [23:0] cnew;
    reg  [7:0]  ctr, nb;
    integer kx, ky, bitp;
    always @* begin
        wc[0*40 +: 40] = sf2[0] ? s2 : sf2[1] ? s3 : s4;
        wc[1*40 +: 40] = sf2[0] ? s2 : s3;
        wc[2*40 +: 40] = s2;
        wc[3*40 +: 40] = sf2[3] ? s2 : s1;
        wc[4*40 +: 40] = sf2[3] ? s2 : sf2[2] ? s1 : s0;
        ctr  = wc[2*40 + 2*8 +: 8];
        cnew = 24'd0;
        bitp = 23;
        for (ky = 0; ky < 5; ky = ky + 1) begin
            for (kx = 0; kx < 5; kx = kx + 1) begin
                if (!(ky == 2 && kx == 2)) begin
                    nb = wc[kx*40 + ky*8 +: 8];
                    cnew[bitp] = (nb < ctr);
                    bitp = bitp - 1;
                end
            end
        end
    end

    always @(posedge clk) begin
        if (rst) live_out <= 1'b0;
        else if (ce) live_out <= sl2;
        if (ce) begin
            code  <= cnew;
            x_out <= sx2;
            y_out <= sy2;
        end
    end
endmodule
