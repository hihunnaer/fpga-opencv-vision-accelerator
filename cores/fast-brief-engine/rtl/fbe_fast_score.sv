// fbe_fast_score -- FAST-9/16 corner decision + score, optionally pipelined.
//
// Inputs: 16 circle pixels p_k (OpenCV order, p_k at circ[8k +: 8]), centre v,
// threshold t.  Outputs (after STAGES enabled clocks when PIPE=1, combinational
// when PIPE=0):
//   corner = vld & (some 9-arc is all bright or all dark)
//   score  = corner ? max(t, max_arcs min(d), max_arcs min(-d)) - 1 : 0
//   (d_k = v - p_k), i.e. the smap value of fast_golden.
//
// Datapath (all 8-bit unsigned, no per-pixel subtractors):
//   min over an arc of (v - p) = v - max_arc(p);  min over arc of (p - v) = min_arc(p) - v
//   => A = v - min_k(max_arc_k p)   (best dark arc)
//      B = max_k(min_arc_k p) - v   (best bright arc)
//      M = max(A, B);  corner <=> M > t  (an arc is all-dark iff its min(d) > t,
//      all-bright iff its min(-d) > t);  when corner, max(t, M) = M so score = M - 1.
// Arc extrema by sliding-window decomposition (circular index mod 16):
//   e2_k = ext(p_k, p_k+1); e4_k = ext(e2_k, e2_k+2); e8_k = ext(e4_k, e4_k+4);
//   e9_k = ext(e8_k, e8_k+1)  (= extremum over p_k .. p_k+8)
// followed by a 16 -> 2 -> 1 reduction tree.  Stage logic lives in
// rtl/fbe_fast_score_comb.sv (fbe_fast_c1..c5); stages: 1 = pairs/quads,
// 2 = octets/9-arcs, 3 = 16->2, 4 = 2->1 + (A-1, B-1) adders,
// 5 = compares against t + max + score mux.
//
// Equivalence to the textbook definition (9-bit signed d, bright/dark masks,
// OR of 16 ANDs, 16 arcs x 9 min) is proven formally in formal/score_miter.sby
// (piecewise on fbe_fast_c1..c5 + bounded check of the PIPE=1 pipeline).
//
// Pipeline (PIPE=1): STAGES = 5 registers, all enabled by `en`; `vld` and the
// side-band bus `side` travel through the same registers.  `clr`/`rst_n` clear
// only the valid flags.  `t` is NOT pipelined (it is a per-frame constant and only
// used in the last stage).
`default_nettype none
module fbe_fast_score #(
  parameter integer PIPE = 1,
  parameter integer SW   = 1
) (
  input  wire          clk,
  input  wire          rst_n,
  input  wire          clr,
  input  wire          en,
  input  wire [127:0]  circ,
  input  wire [7:0]    v,
  input  wire [7:0]    t,
  input  wire          vld_in,
  input  wire [SW-1:0] side_in,
  output wire          vld_out,
  output wire [SW-1:0] side_out,
  output wire          corner,
  output wire [7:0]    score
);
  localparam integer STAGES = (PIPE != 0) ? 5 : 0;

  // ---------------- stage 1: pairs and quads ----------------
  wire [127:0] lo4, hi4;
  fbe_fast_c1 u_c1 (.circ(circ), .lo4(lo4), .hi4(hi4));

  wire         v1;
  wire [SW-1:0] sd1;
  wire [7:0]   cv1;
  wire [127:0] lo4q, hi4q;
  fbe_fast_preg #(.W(SW+8+256), .PIPE(PIPE)) u_r1 (
    .clk(clk), .rst_n(rst_n), .clr(clr), .en(en),
    .vd(vld_in), .d({side_in, v, lo4, hi4}),
    .vq(v1),     .q({sd1, cv1, lo4q, hi4q}));

  // ---------------- stage 2: octets and 9-arcs ----------------
  wire [127:0] lo9, hi9;
  fbe_fast_c2 u_c2 (.lo4(lo4q), .hi4(hi4q), .lo9(lo9), .hi9(hi9));

  wire         v2;
  wire [SW-1:0] sd2;
  wire [7:0]   cv2;
  wire [127:0] lo9q, hi9q;
  fbe_fast_preg #(.W(SW+8+256), .PIPE(PIPE)) u_r2 (
    .clk(clk), .rst_n(rst_n), .clr(clr), .en(en),
    .vd(v1), .d({sd1, cv1, lo9, hi9}),
    .vq(v2), .q({sd2, cv2, lo9q, hi9q}));

  // ---------------- stage 3: 16 -> 2 reduction ----------------
  wire [15:0] bmx2, dmn2;
  fbe_fast_c3 u_c3 (.lo9(lo9q), .hi9(hi9q), .bmx2(bmx2), .dmn2(dmn2));

  wire         v3;
  wire [SW-1:0] sd3;
  wire [7:0]   cv3;
  wire [15:0]  bmx2q, dmn2q;
  fbe_fast_preg #(.W(SW+8+32), .PIPE(PIPE)) u_r3 (
    .clk(clk), .rst_n(rst_n), .clr(clr), .en(en),
    .vd(v2), .d({sd2, cv2, bmx2, dmn2}),
    .vq(v3), .q({sd3, cv3, bmx2q, dmn2q}));

  // ---------------- stage 4: 2 -> 1, candidate scores ----------------
  wire [9:0] am1, bm1;
  fbe_fast_c4 u_c4 (.bmx2(bmx2q), .dmn2(dmn2q), .v(cv3), .am1(am1), .bm1(bm1));

  wire         v4;
  wire [SW-1:0] sd4;
  wire [9:0]   am1q, bm1q;
  fbe_fast_preg #(.W(SW+20), .PIPE(PIPE)) u_r4 (
    .clk(clk), .rst_n(rst_n), .clr(clr), .en(en),
    .vd(v3), .d({sd3, am1, bm1}),
    .vq(v4), .q({sd4, am1q, bm1q}));

  // ---------------- stage 5: decision + score ----------------
  wire       cor;
  wire [7:0] scr;
  fbe_fast_c5 u_c5 (.am1(am1q), .bm1(bm1q), .t(t), .vld(v4), .cor(cor), .scr(scr));

  wire         v5;
  wire [SW-1:0] sd5;
  wire         cor5;
  wire [7:0]   scr5;
  fbe_fast_preg #(.W(SW+9), .PIPE(PIPE)) u_r5 (
    .clk(clk), .rst_n(rst_n), .clr(clr), .en(en),
    .vd(v4), .d({sd4, cor, scr}),
    .vq(v5), .q({sd5, cor5, scr5}));

  // vld gates cor already; clr also clears v5 -> mask corner with it so a clr
  // in the last stage cannot leave a stale corner.
  assign vld_out  = v5;
  assign side_out = sd5;
  assign corner   = cor5 & v5;
  assign score    = scr5;

  // STAGES is documentation for the integrator (fbe_fast_nms.LAT = STAGES + 2).
  wire unused_ok = &{1'b0, STAGES[0]};
endmodule

`default_nettype wire
