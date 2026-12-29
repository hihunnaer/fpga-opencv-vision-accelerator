// (2R+1)x(2R+1) census transform (stretch: R = 3 gives the 7x7 / 48-bit build), same
// virtual-raster scheme as census5x5 (which stays the R = 2 implementation of the default
// build). The centre lags the input by R rows + R columns.
//
// Timing: input at tick t -> RAM read (2R previous rows) -> tick t+1: row selects registered
// with the RAM data (stage 1a) -> 2R+1:1 row muxes into the column register s0 (stage 1b) ->
// R ticks later the centre column is s[R] -> horizontal clamp + (2R+1)^2-1 compares -> code.
//
// Bit order: raster dy=-R..R, dx=-R..R skipping the centre; (dy,dx)=(-R,-R) is the MSB.
// Horizontal edge replication: window column dx uses column x_c + clamp(dx, -x_c, W-1-x_c),
// i.e. register s[R - e]; the flags {x_c == k, x_c == W-1-k} (k < R) travel with each column.
module census_win #(
    parameter R  = 3,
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
    output reg  [(2*R+1)*(2*R+1)-2:0] code,
    output reg               live_out,
    output reg  [10:0]       x_out,
    output reg  signed [12:0] y_out
);
    localparam N  = 2 * R + 1;                 // window size
    localparam CB = N * N - 1;                 // code bits
    localparam LW = ((2 * R * 8) + 17) / 18 * 18;   // line-buffer word: 2R rows of 8 b, 18-b aligned
    localparam JB = $clog2(N);

    // ---------------- stage 0: line-buffer read ----------------
    reg  [7:0]  p0;
    reg  [10:0] x0;
    reg  signed [12:0] y0;
    reg         l0;
    wire [LW-1:0] rd;
    wire [LW-1:0] wd = {{(LW - 2 * R * 8){1'b0}}, rd[(2 * R - 1) * 8 - 1:0], p0};
    sdp_banked #(.WIDTH(LW), .AW(AW)) u_lb (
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
    // rows: j=0 -> y0 (p0), j=1..2R -> y0-1 .. y0-2R (rd)
    wire [N*8-1:0] rows = {rd[2 * R * 8 - 1:0], p0};
    wire signed [12:0] yc  = y0 - R;
    reg  [N*JB-1:0] jnew, jsel;
    reg  [N*8-1:0]  rows1;
    reg  [10:0] x1;
    reg  signed [12:0] yc1;
    reg         l1;
    // Row selects for window row k (dy = k - R). Only centres 0 <= yc < H are ever output, and
    // for them the edge-replicate clamp reduces to equality tests on the centre row:
    //   default        j = 2R - k                 (row yc + dy)
    //   dy < 0, yc = i (i < -dy)      -> row 0,    j = R + i
    //   dy > 0, yc = H-1-i (i < dy)   -> row H-1,  j = R - i
    // (rows of dead centres are don't-care). hc[i] = H - 1 - i is registered (H is per frame).
    integer k, i, jv;
    reg  [12:0] hc [0:R-1];
    always @(posedge clk) for (i = 0; i < R; i = i + 1) hc[i] <= {1'b0, H} - 13'd1 - i[12:0];
    always @* begin
        jnew = {(N*JB){1'b0}};
        for (k = 0; k < N; k = k + 1) begin
            jv = 2 * R - k;
            for (i = R - 1; i >= 0; i = i - 1) begin
                if (k < R && i < R - k && yc == $signed(i[12:0])) jv = R + i;
                if (k > R && i < k - R && yc == $signed(hc[i]))   jv = R - i;
            end
            jnew[k*JB +: JB] = jv[JB-1:0];
        end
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
    reg [N*8-1:0] colv;
    integer q;
    always @* begin
        colv = {(N*8){1'b0}};
        for (k = 0; k < N; k = k + 1)
            for (q = 0; q < N; q = q + 1)
                if (jsel[k*JB +: JB] == q[JB-1:0]) colv[k*8 +: 8] = rows1[q*8 +: 8];
    end

    // ---------------- window registers ----------------
    // s[i] holds column x_c + R - i; flags {x==W-1-k (k<R), x==k (k<R)} are computed at entry
    reg  [N*8-1:0] s  [0:N-1];
    reg  [10:0]    sx [0:R];
    reg  signed [12:0] sy [0:R];
    reg  [2*R-1:0] sf [0:R];
    reg  [R:0]     sl;
    reg  [2*R-1:0] fnew;
    always @* begin
        for (k = 0; k < R; k = k + 1) begin
            fnew[k]     = (x1 == k[10:0]);
            fnew[R + k] = (x1 == W - 11'd1 - k[10:0]);
        end
    end
    always @(posedge clk) begin
        if (rst) sl <= {(R+1){1'b0}};
        else if (ce) sl <= {sl[R-1:0], l1};
        if (ce) begin
            s[0] <= colv;
            for (k = 1; k < N; k = k + 1) s[k] <= s[k-1];
            sx[0] <= x1; sy[0] <= yc1; sf[0] <= fnew;
            for (k = 1; k <= R; k = k + 1) begin
                sx[k] <= sx[k-1]; sy[k] <= sy[k-1]; sf[k] <= sf[k-1];
            end
        end
    end

    // ---------------- horizontal clamp + compare ----------------
    reg  [N*8-1:0] wc [0:N-1];                  // wc[kx] = window column dx = kx - R
    reg  [CB-1:0]  cnew;
    reg  [7:0]     ctr, nb;
    integer kx, ky, bitp, e;
    always @* begin
        for (kx = 0; kx < N; kx = kx + 1) begin
            e = kx - R;
            if (e < 0) begin
                // left border: the smallest k with x_c == k and k < -e wins (clamp to -x_c)
                wc[kx] = s[R - e];
                for (k = R - 1; k >= 0; k = k - 1)
                    if (k < -e && sf[R][k]) wc[kx] = s[R + k];
            end else if (e > 0) begin
                wc[kx] = s[R - e];
                for (k = R - 1; k >= 0; k = k - 1)
                    if (k < e && sf[R][R + k]) wc[kx] = s[R - k];
            end else begin
                wc[kx] = s[R];
            end
        end
        ctr  = wc[R][R*8 +: 8];
        cnew = {CB{1'b0}};
        bitp = CB - 1;
        for (ky = 0; ky < N; ky = ky + 1)
            for (kx = 0; kx < N; kx = kx + 1)
                if (!(ky == R && kx == R)) begin
                    nb = wc[kx][ky*8 +: 8];
                    cnew[bitp] = (nb < ctr);
                    bitp = bitp - 1;
                end
    end

    always @(posedge clk) begin
        if (rst) live_out <= 1'b0;
        else if (ce) live_out <= sl[R];
        if (ce) begin
            code  <= cnew;
            x_out <= sx[R];
            y_out <= sy[R];
        end
    end
endmodule
