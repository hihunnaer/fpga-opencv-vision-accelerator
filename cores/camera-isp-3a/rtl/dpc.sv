// dpc -- defect pixel correction on a win5 5x5 window (docs/spec.md 3.3,
// golden/isp_ref.py::stage_dpc).
//
//   same-colour neighbours: (+-2,0), (0,+-2), (+-2,+-2)
//   defect  iff  c > max8 + T  or  c < min8 - T   (signed, no wrap)
//   correction = (m1 + m2 + 1) >> 1, m1/m2 = middle two of the 4 orthogonal
//   neighbours (+-2,0),(0,+-2).  Detection and correction use the
//   uncorrected window.  Bypass: centre, out_fire = 0.
//
// Middle-two network: the classic 5-comparator 4-sorter is
//   (a,b)->(lo1,hi1), (c,d)->(lo2,hi2), min(lo1,lo2), max(hi1,hi2),
//   then one comparator ordering m1 = max(lo1,lo2) and m2 = min(hi1,hi2).
//   Only m1 + m2 is needed (order irrelevant), so the global min/max and the
//   final ordering comparator are dropped: 4 comparators remain, 2 levels.
//
// Latency: 3 ce-cycles (stage 0 registers the first comparator level: timing of the 2 px/clk wrapper).
// Every stage register advances only when ce=1. dpc_t/bypass are frame-static
// (shadow registers) and are used in stage 2.
// rst only clears the valid bits.
module dpc #(
  parameter SBW = 1
) (
  input  logic             clk,
  input  logic             rst,
  input  logic             ce,
  input  logic             in_valid,
  input  logic [25*12-1:0] in_win,
  input  logic [SBW-1:0]   in_sb,
  input  logic [10:0]      in_x,
  input  logic [10:0]      in_y,
  input  logic             in_sof,
  input  logic             in_eol,
  input  logic             in_eof,
  input  logic [11:0]      dpc_t,
  input  logic             bypass,
  output logic             out_valid,
  output logic [11:0]      out_pix,
  output logic             out_fire,
  output logic [SBW-1:0]   out_sb,
  output logic [10:0]      out_x,
  output logic [10:0]      out_y,
  output logic             out_sof,
  output logic             out_eol,
  output logic             out_eof
);
  // tap (dy,dx) of the window
  function automatic [11:0] tap(input [25*12-1:0] w, input integer dy, input integer dx);
    tap = w[((dy + 2) * 5 + (dx + 2)) * 12 +: 12];
  endfunction

  function automatic [11:0] umax(input [11:0] a, input [11:0] b);
    umax = (a > b) ? a : b;
  endfunction

  function automatic [11:0] umin(input [11:0] a, input [11:0] b);
    umin = (a < b) ? a : b;
  endfunction

  // ------------------------------------------------------------------
  // Stage 1: max8 / min8 trees, middle-two network
  // ------------------------------------------------------------------
  logic [11:0] c, nn, ss, ww, ee, nw, ne, sw, se;
  logic [11:0] mx_a, mx_b, mx_c, mx_d, mn_a, mn_b, mn_c, mn_d, mx8, mn8;
  logic [11:0] lo1, hi1, lo2, hi2, mid_a, mid_b;

  always_comb begin
    c  = tap(in_win,  0,  0);
    nn = tap(in_win, -2,  0);
    ss = tap(in_win,  2,  0);
    ww = tap(in_win,  0, -2);
    ee = tap(in_win,  0,  2);
    nw = tap(in_win, -2, -2);
    ne = tap(in_win, -2,  2);
    sw = tap(in_win,  2, -2);
    se = tap(in_win,  2,  2);
    mx_a = umax(nn, ss);  mn_a = umin(nn, ss);
    mx_b = umax(ww, ee);  mn_b = umin(ww, ee);
    mx_c = umax(nw, ne);  mn_c = umin(nw, ne);
    mx_d = umax(sw, se);  mn_d = umin(sw, se);
  end

  // ------------------------------------------------------------------
  // Stage 0 (timing, 2 px/clk P&R): register the first comparator level
  // ------------------------------------------------------------------
  logic           s0_valid;
  logic [11:0]    s0_c, s0_mxa, s0_mxb, s0_mxc, s0_mxd, s0_mna, s0_mnb, s0_mnc, s0_mnd;
  logic [SBW-1:0] s0_sb;
  logic [10:0]    s0_x, s0_y;
  logic           s0_sof, s0_eol, s0_eof;
  always_ff @(posedge clk) begin
    if (rst) s0_valid <= 1'b0;
    else if (ce) s0_valid <= in_valid;
  end
  always_ff @(posedge clk) begin
    if (ce) begin
      s0_c <= c;
      s0_mxa <= mx_a; s0_mxb <= mx_b; s0_mxc <= mx_c; s0_mxd <= mx_d;
      s0_mna <= mn_a; s0_mnb <= mn_b; s0_mnc <= mn_c; s0_mnd <= mn_d;
      s0_sb <= in_sb; s0_x <= in_x; s0_y <= in_y; s0_sof <= in_sof; s0_eol <= in_eol; s0_eof <= in_eof;
    end
  end
  always_comb begin
    mx8  = umax(umax(s0_mxa, s0_mxb), umax(s0_mxc, s0_mxd));
    mn8  = umin(umin(s0_mna, s0_mnb), umin(s0_mnc, s0_mnd));
    // orthogonal: (nn,ss) and (ww,ee) pairs are already sorted above
    lo1 = s0_mna;  hi1 = s0_mxa;
    lo2 = s0_mnb;  hi2 = s0_mxb;
    mid_a = umax(lo1, lo2);
    mid_b = umin(hi1, hi2);
  end

  logic           s1_valid;
  logic [11:0]    s1_c, s1_mx, s1_mn, s1_ma, s1_mb;
  logic [SBW-1:0] s1_sb;
  logic [10:0]    s1_x, s1_y;
  logic           s1_sof, s1_eol, s1_eof;

  always_ff @(posedge clk) begin
    if (rst) s1_valid <= 1'b0;
    else if (ce) s1_valid <= s0_valid;
  end

  always_ff @(posedge clk) begin
    if (ce) begin
      s1_c   <= s0_c;
      s1_mx  <= mx8;
      s1_mn  <= mn8;
      s1_ma  <= mid_a;
      s1_mb  <= mid_b;
      s1_sb  <= s0_sb;
      s1_x   <= s0_x;
      s1_y   <= s0_y;
      s1_sof <= s0_sof;
      s1_eol <= s0_eol;
      s1_eof <= s0_eof;
    end
  end

  // ------------------------------------------------------------------
  // Stage 2: detection, correction, select
  // ------------------------------------------------------------------
  logic [13:0] thr_hi, thr_lo, cs;   // signed 14-bit
  logic        fire;
  // msum[0] is discarded by the ">> 1" of the rounding average
  /* verilator lint_off UNUSEDSIGNAL */
  logic [12:0] msum;
  /* verilator lint_on UNUSEDSIGNAL */
  logic [11:0] corr;

  always_comb begin
    cs     = {2'b00, s1_c};
    thr_hi = {2'b00, s1_mx} + {2'b00, dpc_t};
    thr_lo = {2'b00, s1_mn} - {2'b00, dpc_t};
    fire   = ($signed(cs) > $signed(thr_hi)) || ($signed(cs) < $signed(thr_lo));
  end

  assign msum = {1'b0, s1_ma} + {1'b0, s1_mb} + 13'd1;
  assign corr = msum[12:1];

  always_ff @(posedge clk) begin
    if (rst) out_valid <= 1'b0;
    else if (ce) out_valid <= s1_valid;
  end

  always_ff @(posedge clk) begin
    if (ce) begin
      out_pix  <= (!bypass && fire) ? corr : s1_c;
      out_fire <= !bypass && fire;
      out_sb   <= s1_sb;
      out_x    <= s1_x;
      out_y    <= s1_y;
      out_sof  <= s1_sof;
      out_eol  <= s1_eol;
      out_eof  <= s1_eof;
    end
  end
endmodule
