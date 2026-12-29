// score_miter -- formal equivalence of the optimised FAST score tree
// (rtl/fbe_fast_score.sv + rtl/fbe_fast_score_comb.sv) with the naive reference
// (formal/fast_score_naive.sv), for ALL 16 circle pixels + centre v + threshold t.
//
// A monolithic SAT miter (144 free input bits, naive 9-bit-d arcs vs. extrema form)
// does not finish in reasonable time (abc pdr / &cec / z3 > 20 min: the solver has to
// rediscover that v - a < v - b <=> a > b across 16 x 9 subtractions).  The proof is
// therefore done by induction over the naive reference's own step chains.  Notation:
// all values are 12-bit signed, lo/hi zero-extended.
//
//   P_arc(s, lo, hi):  s.amin == v - hi,  s.bmin == lo - v,
//                      s.allb == (lo - v > t),  s.alld == (v - hi > t)
//   Q(c, B, D):        c.amax == v - D,  c.bmax == B - v,
//                      c.corner == (B - v > t) | (v - D > t)
//
//  ARC0 : step(init, p) satisfies P_arc(., p, p)                    (base)
//  ARC1 : P_arc(s, lo, hi) => P_arc(step(s, p), min(lo,p), max(hi,p))  (induction)
//         => after the 9 pixels of arc k: P_arc(st9_k, lo_k, hi_k) with
//            lo_k/hi_k = running min/max over the arc = fast_arc_chain
//  WIN  : fbe_fast_c2(fbe_fast_c1(circ)) == fast_arc_chain(arc k), k = 0..15
//  CMB0 : comb_step(init, arc(lo,hi)) satisfies Q(., lo, hi)        (base)
//  CMB1 : Q(c, B, D) => Q(comb_step(c, arc(lo,hi)), max(B,lo), min(D,hi))
//         (arc(lo,hi) = the P_arc values of an arc with extrema lo, hi)
//         => after 16 arcs: Q(cs16, max_k lo_k, min_k hi_k)
//  TAIL : for ALL 16 (lo_k, hi_k): fbe_fast_c5(fbe_fast_c4(fbe_fast_c3(lo, hi), v), t)
//         == fast_naive_final({v - D, B - v, (B-v > t)|(v-D > t)}), B = max lo_k,
//         D = min hi_k: corner equal; for corners score equal and in 0..254;
//         RTL score 0 for non-corners.
//  SEQ  : fbe_fast_score PIPE=1 (en = 1, arbitrary clr, t constant) == fbe_fast_score
//         PIPE=0 on the input of 5 clocks earlier, incl. vld and side band
//         (BMC from reset, depth 10; the pipeline is feed-forward and 5 deep).
//  HOLD : from any state, a cycle with en = 0 (no clr) changes no output
//         (unbounded, abc pdr).  SEQ + HOLD: with arbitrary adv gaps the pipeline
//         is the en=1 pipeline with stutter steps.
// fast_score_naive is literally init -> 9 x arc_step (x16) -> 16 x comb_step -> final and
// fbe_fast_score(PIPE=0) is literally c5(c4(c3(c2(c1(circ))))), so ARC0/1 + WIN +
// CMB0/1 + TAIL compose to: fbe_fast_score == fast_score_naive for all inputs.
`default_nettype none
module score_miter (
  input wire         clk,
  input wire [127:0] circ,
  input wire [255:0] x,       // extra free values (task specific)
  input wire [7:0]   v,
  input wire         en,
  input wire         clr
);
  (* anyconst *) reg [7:0] t;
  wire signed [11:0] sv = $signed({4'b0, v});
  wire signed [11:0] st = $signed({4'b0, t});

`ifdef ARC
  // free previous state + extrema; one step with pixel p
  wire [7:0] p  = circ[7:0];
  wire [7:0] lo = circ[15:8];
  wire [7:0] hi = circ[23:16];
  wire [25:0] si = x[25:0];
  wire [25:0] so;
  wire [7:0]  lo2, hi2;
`ifdef BASE
  fast_naive_arc_step u_s (.si({12'sd1000, 12'sd1000, 1'b1, 1'b1}), .p(p), .v(v), .t(t),
                           .so(so));
  assign lo2 = p;
  assign hi2 = p;
`else
  fast_naive_arc_step u_s (.si(si), .p(p), .v(v), .t(t), .so(so));
  assign lo2 = (p < lo) ? p : lo;
  assign hi2 = (p > hi) ? p : hi;
  wire signed [11:0] slo = $signed({4'b0, lo}), shi = $signed({4'b0, hi});
  always @* begin
    assume ($signed(si[25:14]) == sv - shi);
    assume ($signed(si[13:2])  == slo - sv);
    assume (si[1] == ((slo - sv) > st));
    assume (si[0] == ((sv - shi) > st));
  end
`endif
  wire signed [11:0] slo2 = $signed({4'b0, lo2}), shi2 = $signed({4'b0, hi2});
  always @* begin
    assert ($signed(so[25:14]) == sv - shi2);
    assert ($signed(so[13:2])  == slo2 - sv);
    assert (so[1] == ((slo2 - sv) > st));
    assert (so[0] == ((sv - shi2) > st));
  end
  wire unused = &{1'b0, clk, en, clr, circ[127:24], x[255:26]};
`endif

`ifdef WIN
  wire [127:0] lo4, hi4, lo9, hi9;
  fbe_fast_c1 u_c1 (.circ(circ), .lo4(lo4), .hi4(hi4));
  fbe_fast_c2 u_c2 (.lo4(lo4), .hi4(hi4), .lo9(lo9), .hi9(hi9));
  genvar k, j;
  for (k = 0; k < 16; k = k + 1) begin : g_arc
    wire [71:0] p9;
    wire [7:0] lo, hi;
    for (j = 0; j < 9; j = j + 1) begin : g_p
      assign p9[8*j +: 8] = circ[8*((k+j)%16) +: 8];
    end
    fast_arc_chain u_ch (.p9(p9), .lo(lo), .hi(hi));
    always @* begin
      assert (lo9[8*k +: 8] == lo);
      assert (hi9[8*k +: 8] == hi);
    end
  end
  wire unused = &{1'b0, clk, en, clr, x, v, t};
`endif

`ifdef CMB
  // arc with extrema (lo, hi) in P_arc form; free previous state with extrema (B, D)
  wire [7:0] lo = circ[7:0];
  wire [7:0] hi = circ[15:8];
  wire [7:0] B  = circ[23:16];
  wire [7:0] D  = circ[31:24];
  wire signed [11:0] slo = $signed({4'b0, lo}), shi = $signed({4'b0, hi});
  wire signed [11:0] a_amin = sv - shi;
  wire signed [11:0] a_bmin = slo - sv;
  wire a_allb = (slo - sv) > st;
  wire a_alld = (sv - shi) > st;
  wire [24:0] ci = x[24:0];
  wire [24:0] co;
  wire [7:0]  B2, D2;
`ifdef BASE
  fast_naive_comb_step u_c (.si({-12'sd1000, -12'sd1000, 1'b0}), .amin(a_amin),
                            .bmin(a_bmin), .allb(a_allb), .alld(a_alld), .so(co));
  assign B2 = lo;
  assign D2 = hi;
`else
  fast_naive_comb_step u_c (.si(ci), .amin(a_amin), .bmin(a_bmin), .allb(a_allb),
                            .alld(a_alld), .so(co));
  assign B2 = (lo > B) ? lo : B;
  assign D2 = (hi < D) ? hi : D;
  wire signed [11:0] sB = $signed({4'b0, B}), sD = $signed({4'b0, D});
  always @* begin
    assume ($signed(ci[24:13]) == sv - sD);
    assume ($signed(ci[12:1])  == sB - sv);
    assume (ci[0] == (((sB - sv) > st) | ((sv - sD) > st)));
  end
`endif
  wire signed [11:0] sB2 = $signed({4'b0, B2}), sD2 = $signed({4'b0, D2});
  always @* begin
    assert ($signed(co[24:13]) == sv - sD2);
    assert ($signed(co[12:1])  == sB2 - sv);
    assert (co[0] == (((sB2 - sv) > st) | ((sv - sD2) > st)));
  end
  wire unused = &{1'b0, clk, en, clr, circ[127:32], x[255:25]};
`endif

`ifdef TAIL
  wire [127:0] lo9 = circ;     // 16 free lo_k
  wire [127:0] hi9 = x[127:0]; // 16 free hi_k
  wire [15:0] bmx2, dmn2;
  wire [9:0]  am1, bm1;
  wire        o_cor;
  wire [7:0]  o_scr;
  fbe_fast_c3 u_c3 (.lo9(lo9), .hi9(hi9), .bmx2(bmx2), .dmn2(dmn2));
  fbe_fast_c4 u_c4 (.bmx2(bmx2), .dmn2(dmn2), .v(v), .am1(am1), .bm1(bm1));
  fbe_fast_c5 u_c5 (.am1(am1), .bm1(bm1), .t(t), .vld(1'b1), .cor(o_cor), .scr(o_scr));
  // B = running max of lo_k, D = running min of hi_k (naive chains)
  reg [7:0] B, D;
  integer k;
  always @* begin
    B = 8'h00;
    D = 8'hFF;
    for (k = 0; k < 16; k = k + 1) begin
      if (lo9[8*k +: 8] > B) B = lo9[8*k +: 8];
      if (hi9[8*k +: 8] < D) D = hi9[8*k +: 8];
    end
  end
  wire signed [11:0] sB = $signed({4'b0, B}), sD = $signed({4'b0, D});
  wire        n_cor;
  wire signed [11:0] n_scr;
  fast_naive_final u_f (.si({sv - sD, sB - sv, ((sB - sv) > st) | ((sv - sD) > st)}),
                        .t(t), .corner(n_cor), .score(n_scr));
  always @* begin
    assert (o_cor == n_cor);
    if (n_cor) begin
      assert (n_scr >= 0 && n_scr <= 254);
      assert ({4'b0, o_scr} == n_scr);
    end else begin
      assert (o_scr == 8'd0);
    end
  end
  wire unused = &{1'b0, clk, en, clr, x[255:128]};
`endif

`ifdef SEQ
  // en tied to 1 here (the stall behaviour is covered by HOLD): with en free the
  // unrolled miter is not structurally comparable and bmc stalls.
  reg [135:0] dl1, dl2, dl3, dl4, dl5;
  reg [4:0]   vl;
  reg         init = 1'b1;
  wire rst_n = !init;
  always @(posedge clk) begin
    init <= 1'b0;
    if (init || clr) vl <= 5'b0;
    else             vl <= {vl[3:0], 1'b1};
    dl1 <= {v, circ}; dl2 <= dl1; dl3 <= dl2; dl4 <= dl3; dl5 <= dl4;
  end
  wire        p_cor, p_vld, c_cor, c_vld;
  wire [7:0]  p_scr, c_scr, p_side, c_side;
  fbe_fast_score #(.PIPE(1), .SW(8)) u_p (
    .clk(clk), .rst_n(rst_n), .clr(clr), .en(1'b1),
    .circ(circ), .v(v), .t(t), .vld_in(1'b1), .side_in(v),
    .vld_out(p_vld), .side_out(p_side), .corner(p_cor), .score(p_scr));
  fbe_fast_score #(.PIPE(0), .SW(8)) u_c (
    .clk(clk), .rst_n(1'b1), .clr(1'b0), .en(1'b1),
    .circ(dl5[127:0]), .v(dl5[135:128]), .t(t), .vld_in(1'b1), .side_in(dl5[135:128]),
    .vld_out(c_vld), .side_out(c_side), .corner(c_cor), .score(c_scr));
  always @* begin
    if (!init) begin
      assert (p_vld == vl[4]);
      if (p_vld) begin
        assert (p_side == c_side);
        assert (p_cor == c_cor);
        assert (p_scr == c_scr);
      end else begin
        assert (!p_cor);
      end
    end
  end
  wire unused = &{1'b0, c_vld, x, sv, st, en};
`endif

`ifdef HOLD
  // every register of the pipeline is enabled by en: a cycle with en = 0 (and no
  // clr / reset) leaves all outputs unchanged, from ANY state
  reg         init = 1'b1;
  reg         was_idle;
  reg [17:0]  prev;
  wire        p_cor, p_vld;
  wire [7:0]  p_scr, p_side;
  fbe_fast_score #(.PIPE(1), .SW(8)) u_p (
    .clk(clk), .rst_n(1'b1), .clr(clr), .en(en),
    .circ(circ), .v(v), .t(t), .vld_in(x[0]), .side_in(x[8:1]),
    .vld_out(p_vld), .side_out(p_side), .corner(p_cor), .score(p_scr));
  always @(posedge clk) begin
    init     <= 1'b0;
    was_idle <= !en && !clr;
    prev     <= {p_vld, p_cor, p_side, p_scr};
  end
  always @* begin
    if (!init && was_idle) assert ({p_vld, p_cor, p_side, p_scr} == prev);
  end
  wire unused = &{1'b0, x[255:9], sv, st};
`endif
endmodule
`default_nettype wire
