// Circular line buffer of one camera: 2^LOGN rows x 2^AW pixels, split into four simple-dual-port
// banks by (row parity, column parity). Any 2x2 neighbourhood touches each bank exactly once, so the
// four bilinear neighbours are read in one clock with one read port per bank.
//
// Timing (all steps gated by en): read issue -> bank data (EBR register) -> block mux register ->
// {p11, p10, p01, p00} register (swizzled back to p<row><col>), i.e. three enabled clocks.
module rect_line_buf #(
    parameter LOGN = 5,
    parameter AW = 10
) (
    input  wire            clk,
    // write port: one pixel per clock
    input  wire            we,
    input  wire [LOGN-1:0] wrow,
    input  wire [AW-1:0]   wcol,
    input  wire [7:0]      wpix,
    // read port: top-left neighbour (row, col), modulo the buffer size
    input  wire            en,
    input  wire [LOGN-1:0] rrow,
    input  wire [AW-1:0]   rcol,
    output reg  [31:0]     quad
);
    localparam BA  = LOGN + AW - 2;               // address bits of one parity bank
    localparam KA  = 11;                          // one DP16KD = 2048 x 9
    localparam NK  = 1 << (BA - KA);              // DP16KD blocks per bank
    localparam SB  = BA - KA;                     // block-select bits

    // row r, r+1: the even row is (r+1)>>1 in the even bank, the odd row is r>>1 in the odd bank
    wire [LOGN-1:0] rrow1 = rrow + {{(LOGN-1){1'b0}}, 1'b1};
    wire [AW-1:0]   rcol1 = rcol + {{(AW-1){1'b0}}, 1'b1};
    wire [BA-1:0]   wa = {wrow[LOGN-1:1], wcol[AW-1:1]};

    reg par_r0, par_c0, par_r1, par_c1;           // parity of (row, col), one per stage
    reg [31:0] m;                                 // {odd/odd, odd/even, even/odd, even/even}
    genvar b, k;
    generate
        for (b = 0; b < 4; b = b + 1) begin : bank
            wire [LOGN-2:0] ar = (b >= 2) ? rrow[LOGN-1:1] : rrow1[LOGN-1:1];
            wire [AW-2:0]   ac = (b % 2 == 1) ? rcol[AW-1:1] : rcol1[AW-1:1];
            wire [BA-1:0]   ra = {ar, ac};
            wire            bw = we && (wrow[0] == (b >= 2)) && (wcol[0] == (b % 2 == 1));
            wire [NK*9-1:0] rd;
            reg  [SB-1:0]   rs;
            for (k = 0; k < NK; k = k + 1) begin : blk
                sdp_ram #(.DW(9), .AW(KA)) u_ram (
                    .clk(clk), .we(bw && (wa[BA-1:KA] == k[SB-1:0])), .waddr(wa[KA-1:0]), .wdata({1'b0, wpix}),
                    .re(en), .raddr(ra[KA-1:0]), .rdata(rd[k*9 +: 9]));
            end
            always @(posedge clk) if (en) begin
                rs <= ra[BA-1:KA];
                m[b*8 +: 8] <= rd[rs*9 +: 8];
            end
        end
    endgenerate

    always @(posedge clk) if (en) begin
        par_r0 <= rrow[0]; par_c0 <= rcol[0];
        par_r1 <= par_r0;  par_c1 <= par_c0;
        quad[0*8 +: 8] <= m[{par_r1,  par_c1,  3'b000} +: 8];   // p00: (row,   col)
        quad[1*8 +: 8] <= m[{par_r1,  ~par_c1, 3'b000} +: 8];   // p01: (row,   col+1)
        quad[2*8 +: 8] <= m[{~par_r1, par_c1,  3'b000} +: 8];   // p10: (row+1, col)
        quad[3*8 +: 8] <= m[{~par_r1, ~par_c1, 3'b000} +: 8];   // p11: (row+1, col+1)
    end
endmodule
