// ae_i2d -- exact unsigned integer -> IEEE-754 binary64 bit pattern.
//
// Reference: golden/aexact/fp64.py i2d(). v < 2^IW, IW <= 53, so the conversion is
// always exact (no rounding): d = {0, msb+1023, (v << (52-msb))[51:0]}, d = 0 for v = 0.
// Positive doubles order like their bit patterns, so callers compare d as unsigned.
//
// Logic: v is left-aligned in 64 bits, a balanced leading-zero counter (16 nibbles ->
// 4 groups -> 1, ~5 LUT levels) gives lz, then a left barrel shift puts the leading one
// on bit 63. (The first version used a "last set bit wins" loop, which synthesises to an
// IW-deep mux chain: 38.9 MHz on ECP5.)
// LAT = 0: combinational (clk unused). LAT = 1: register after the LZC.
// LAT = 2: register after the LZC and after the shifter (d valid 2 clocks after v).
module ae_i2d #(
    parameter IW  = 53,                // input width, 1..53
    parameter LAT = 0                  // pipeline registers, 0..2
) (
    input  wire          clk,
    input  wire [IW-1:0] v,
    output wire [63:0]   d
);
    // ---------------- stage 1: leading-zero count ----------------
    reg  [63:0] x;
    reg  [15:0] nz4;                   // nibble i (i=0 is the top nibble) non-zero
    reg  [31:0] lz4;                   // 2-bit leading zeros within nibble i
    reg  [3:0]  nzg;                   // group g (4 nibbles) non-zero
    reg  [15:0] lzg;                   // 4-bit leading zeros within group g
    reg  [5:0]  lz;
    reg         nz;
    reg  [3:0]  nb;
    integer i, g;

    always @* begin
        x = 64'd0;
        x[63:64-IW] = v;
        for (i = 0; i < 16; i = i + 1) begin
            nb = x[63-4*i -: 4];
            nz4[i] = |nb;
            lz4[2*i +: 2] = nb[3] ? 2'd0 : nb[2] ? 2'd1 : nb[1] ? 2'd2 : 2'd3;
        end
        for (g = 0; g < 4; g = g + 1) begin
            nzg[g] = |nz4[4*g +: 4];
            lzg[4*g +: 4] = nz4[4*g]     ? {2'd0, lz4[8*g +: 2]} :
                            nz4[4*g + 1] ? {2'd1, lz4[8*g + 2 +: 2]} :
                            nz4[4*g + 2] ? {2'd2, lz4[8*g + 4 +: 2]} :
                                           {2'd3, lz4[8*g + 6 +: 2]};
        end
        nz = |nzg;
        lz = nzg[0] ? {2'd0, lzg[3:0]} :
             nzg[1] ? {2'd1, lzg[7:4]} :
             nzg[2] ? {2'd2, lzg[11:8]} :
                      {2'd3, lzg[15:12]};
    end

    reg  [63:0] x1;
    reg  [5:0]  lz1;
    reg         nz1;
    generate if (LAT >= 1) begin : g_r1
        always @(posedge clk) begin x1 <= x; lz1 <= lz; nz1 <= nz; end
    end else begin : g_c1
        always @* begin x1 = x; lz1 = lz; nz1 = nz; end
    end endgenerate

    // ---------------- stage 2: normalise ----------------
    wire [63:0] sh  = x1 << lz1;       // leading one on bit 63
    localparam integer ETOP_I = 1023 + IW - 1;
    localparam [10:0]  ETOP = ETOP_I[10:0];
    wire [10:0] exp = ETOP - {5'd0, lz1};
    wire [63:0] dd  = nz1 ? {1'b0, exp, sh[62:11]} : 64'd0;

    generate if (LAT >= 2) begin : g_r2
        reg [63:0] d2;
        always @(posedge clk) d2 <= dd;
        assign d = d2;
    end else begin : g_c2
        assign d = dd;
    end endgenerate

    // sh[63] is the implicit one, sh[10:0] are zero (IW <= 53); clk unused when LAT = 0
    /* verilator lint_off UNUSEDSIGNAL */
    wire unused_ok = &{1'b0, sh[63], sh[10:0], clk};
    /* verilator lint_on UNUSEDSIGNAL */
endmodule
