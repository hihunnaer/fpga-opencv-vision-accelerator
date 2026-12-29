// fbe_fast_score_comb -- combinational stage functions of fbe_fast_score.
//
// Factored out so that the formal proof (formal/score_miter.sby) can check the
// optimised score tree piecewise against the naive reference:
//   c2(c1(circ))       = per-arc extrema (lo9_k = min p_k..p_k+8, hi9_k = max ...)
//   c5(c4(c3(lo,hi)))  = corner/score as a function of the 16 arc extrema
// Several small modules in one file: Verilator DECLFILENAME waived on purpose.
/* verilator lint_off DECLFILENAME */
`default_nettype none

// stage 1: e2_k = ext(p_k, p_k+1), e4_k = ext(e2_k, e2_k+2)   (indices mod 16)
module fbe_fast_c1 (
  input  wire [127:0] circ,
  output wire [127:0] lo4,
  output wire [127:0] hi4
);
  wire [127:0] lo2, hi2;
  genvar k;
  for (k = 0; k < 16; k = k + 1) begin : g_a
    wire [7:0] a = circ[8*k +: 8];
    wire [7:0] b = circ[8*((k+1)%16) +: 8];
    wire       altb = (a < b);
    assign lo2[8*k +: 8] = altb ? a : b;
    assign hi2[8*k +: 8] = altb ? b : a;
  end
  for (k = 0; k < 16; k = k + 1) begin : g_b
    wire [7:0] la = lo2[8*k +: 8], lb = lo2[8*((k+2)%16) +: 8];
    wire [7:0] ha = hi2[8*k +: 8], hb = hi2[8*((k+2)%16) +: 8];
    assign lo4[8*k +: 8] = (la < lb) ? la : lb;
    assign hi4[8*k +: 8] = (ha > hb) ? ha : hb;
  end
endmodule

// stage 2: e8_k = ext(e4_k, e4_k+4), e9_k = ext(e8_k, e8_k+1) = ext(p_k .. p_k+8)
module fbe_fast_c2 (
  input  wire [127:0] lo4,
  input  wire [127:0] hi4,
  output wire [127:0] lo9,
  output wire [127:0] hi9
);
  wire [127:0] lo8, hi8;
  genvar k;
  for (k = 0; k < 16; k = k + 1) begin : g_a
    wire [7:0] la = lo4[8*k +: 8], lb = lo4[8*((k+4)%16) +: 8];
    wire [7:0] ha = hi4[8*k +: 8], hb = hi4[8*((k+4)%16) +: 8];
    assign lo8[8*k +: 8] = (la < lb) ? la : lb;
    assign hi8[8*k +: 8] = (ha > hb) ? ha : hb;
  end
  for (k = 0; k < 16; k = k + 1) begin : g_b
    wire [7:0] la = lo8[8*k +: 8], lb = lo8[8*((k+1)%16) +: 8];
    wire [7:0] ha = hi8[8*k +: 8], hb = hi8[8*((k+1)%16) +: 8];
    assign lo9[8*k +: 8] = (la < lb) ? la : lb;
    assign hi9[8*k +: 8] = (ha > hb) ? ha : hb;
  end
endmodule

// stage 3: 16 -> 2 reduction. bmx = max_k lo9_k (best bright arc),
//          dmn = min_k hi9_k (best dark arc); entry h = circle half h.
module fbe_fast_c3 (
  input  wire [127:0] lo9,
  input  wire [127:0] hi9,
  output wire [15:0]  bmx2,
  output wire [15:0]  dmn2
);
  wire [63:0] bmx8, dmn8;
  genvar k;
  for (k = 0; k < 8; k = k + 1) begin : g_a
    wire [7:0] la = lo9[16*k +: 8], lb = lo9[16*k+8 +: 8];
    wire [7:0] ha = hi9[16*k +: 8], hb = hi9[16*k+8 +: 8];
    assign bmx8[8*k +: 8] = (la > lb) ? la : lb;
    assign dmn8[8*k +: 8] = (ha < hb) ? ha : hb;
  end
  for (k = 0; k < 2; k = k + 1) begin : g_b
    wire [7:0] la = bmx8[32*k +: 8],    lb = bmx8[32*k+8 +: 8];
    wire [7:0] lc = bmx8[32*k+16 +: 8], ld = bmx8[32*k+24 +: 8];
    wire [7:0] ha = dmn8[32*k +: 8],    hb = dmn8[32*k+8 +: 8];
    wire [7:0] hc = dmn8[32*k+16 +: 8], hd = dmn8[32*k+24 +: 8];
    wire [7:0] lab = (la > lb) ? la : lb, lcd = (lc > ld) ? lc : ld;
    wire [7:0] hab = (ha < hb) ? ha : hb, hcd = (hc < hd) ? hc : hd;
    assign bmx2[8*k +: 8] = (lab > lcd) ? lab : lcd;
    assign dmn2[8*k +: 8] = (hab < hcd) ? hab : hcd;
  end
endmodule

// stage 4: 2 -> 1, candidate scores A-1 = v - dmn - 1 = v + ~dmn and
//          B-1 = bmx - v - 1 = bmx + ~v (10-bit two's complement, -256..254)
module fbe_fast_c4 (
  input  wire [15:0] bmx2,
  input  wire [15:0] dmn2,
  input  wire [7:0]  v,
  output wire [9:0]  am1,
  output wire [9:0]  bm1
);
  wire [7:0] bmx = (bmx2[7:0] > bmx2[15:8]) ? bmx2[7:0] : bmx2[15:8];
  wire [7:0] dmn = (dmn2[7:0] < dmn2[15:8]) ? dmn2[7:0] : dmn2[15:8];
  assign am1 = {2'b00, v}   + {2'b11, ~dmn};
  assign bm1 = {2'b00, bmx} + {2'b11, ~v};
endmodule

// stage 5: M = max(A, B); corner <=> M > t <=> (A-1 >= t) | (B-1 >= t);
//          score = M - 1 = max(A-1, B-1) (0..254 for a corner), 0 otherwise.
module fbe_fast_c5 (
  input  wire [9:0] am1,
  input  wire [9:0] bm1,
  input  wire [7:0] t,
  input  wire       vld,
  output wire       cor,
  output wire [7:0] scr
);
  wire signed [9:0] sa1 = $signed(am1);
  wire signed [9:0] sb1 = $signed(bm1);
  wire signed [9:0] st  = $signed({2'b00, t});
  wire [7:0]        smx = (sa1 > sb1) ? am1[7:0] : bm1[7:0];
  assign cor = vld & ((sa1 >= st) | (sb1 >= st));
  assign scr = cor ? smx : 8'd0;
endmodule
`default_nettype wire
/* verilator lint_on DECLFILENAME */
