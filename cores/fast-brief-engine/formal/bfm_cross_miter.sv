// bfm_cross_miter -- G3 (docs/spec_v3.md): end-to-end formal check of rtl/fbe_bfm.sv against the
// two-pass definition of crossCheck and the (d, j)-lexicographic tie rule.
//
// Scenario (one complete transaction from reset, every free choice symbolic):
//   cycle 0 reset; then one TRAIN set of m_in descriptors (0..MMAX) on s_t_axis with cfg_auto_swap = 1,
//   then (after the swap) one QUERY set of n_in descriptors (0..NMAX) on s_q_axis. m_in > MAX_T /
//   n_in > MAX_Q exercise the overflow cut. Optional pure terminator beat after the last descriptor
//   (t_term / q_term). cfg_mode (all 4 values), cfg_ratio_en: symbolic constants; cfg_num / cfg_den
//   symbolic when RATIO_SYM = 1, else 3/4 (the 8x9 ratio multipliers make the SAT problem much harder
//   and are not part of the crossCheck / tie claim; one task keeps them symbolic).
//   All RAMs (train banks, bq tables, forward buffer) and all non-reset registers start with
//   ARBITRARY contents (no clearing is assumed anywhere).
//   Descriptors: KB free bits per descriptor (symbolic), spread over the 256-bit word (one bit per
//   256/KB-bit slice, different nibble positions so that every popcount adder level sees them); the
//   other 256-KB bits are a common value `base` (symbolic when SYMBASE = 1, else 0) -> distances 0..KB,
//   i.e. ties are the common case.
//   STALL = 1: tvalid of both inputs and m_axis_tready are free inputs (arbitrary gaps/back-pressure);
//              completion is then only asserted on traces without a stall (BMC of this mode explodes
//              beyond ~35 frames: not used by a task, kept for bounded experiments).
//   STALL = 2: structured: one query-input gap (q tvalid = 0) and one output back-pressure window
//              (m_axis_tready = 0), each at a symbolic start cycle (0..127) with a symbolic length
//              0..GAPMAX; completion asserted for every choice (DONE_BY must include 2*GAPMAX).
//
// Reference (combinational, from the symbolic descriptors, written as the textbook definition):
//   d(i,j) = popcount(Q_i ^ T_j)
//   forward (d1,j1),(d2,j2): scan j = 0..M-1, strict < -> the two smallest (d,j) in lexicographic order
//   f(i) = j1, b(j) = argmin_i d(i,j) (scan i = 0..N-1, strict < -> smallest i)
//   emit(i) = N>0 & M>0 & (mode < 2 | b(f(i)) == i) & (!ratio_en | pass(i))
// Checks on m_axis (every popped beat):
//   * a record is exactly the expected 64-bit record of the next emitted query index (increasing i):
//     tag, pass, valid2, d2, j2, d1, j1, reserved 0, i
//   * the footer has the exact mode/ratio_en/t_ovf/q_ovf/fmt/count/N/M (cycles field excluded) and
//     comes only after every emitted record; nothing is output after the footer
//   * completion: without stalls the footer has been popped by cycle DONE_BY (so a BMC of depth
//     > DONE_BY covers the complete transaction for every parameter choice above).
`default_nettype none

module bfm_cross_miter #(
  parameter LANES   = 1,
  parameter MAX_T   = 4,
  parameter MAX_Q   = 4,
  parameter NMAX    = 3,     // max queries sent (may exceed MAX_Q: overflow)
  parameter MMAX    = 4,     // max train descriptors sent (may exceed MAX_T: overflow)
  parameter KB      = 3,     // free bits per descriptor
  parameter SYMBASE = 0,
  parameter STALL   = 0,
  parameter RATIO_SYM = 0,   // 1: cfg_num / cfg_den symbolic; 0: fixed 3/4 (ratio_en stays symbolic)
  parameter GAPMAX  = 3,
  parameter DONE_BY = 60
) (
  input wire clk,
  input wire stall_t,
  input wire stall_q,
  input wire stall_o
);
  localparam STRIDE = 256 / KB;

  // ---------------------------------------------------------------- reset / step counter
  reg        init = 1'b1;
  reg [9:0]  step = 10'd0;
  always @(posedge clk) begin
    init <= 1'b0;
    if (step != 10'h3FF) step <= step + 1'b1;
  end
  wire rst_n = ~init;

  // ---------------------------------------------------------------- symbolic transaction
  (* anyconst *) reg [NMAX*KB-1:0] qbits;
  (* anyconst *) reg [MMAX*KB-1:0] tbits;
  (* anyconst *) reg [255:0]       base_s;
  (* anyconst *) reg [7:0]         n_in, m_in;
  (* anyconst *) reg [1:0]         mode;
  (* anyconst *) reg               ratio_en, t_term, q_term;
  (* anyconst *) reg [7:0]         num_s, den_s;
  wire [255:0] base = SYMBASE ? base_s : 256'd0;
  wire [7:0]   num  = RATIO_SYM ? num_s : 8'd3;
  wire [7:0]   den  = RATIO_SYM ? den_s : 8'd4;
  always @* begin
    assume (n_in <= NMAX);
    assume (m_in <= MMAX);
  end

  function [255:0] spread;
    input [KB-1:0] b;
    integer k;
    begin
      spread = 256'd0;
      for (k = 0; k < KB; k = k + 1)
        spread[k*STRIDE + (k*5) % STRIDE] = b[k];
    end
  endfunction

  function [8:0] popk;
    input [KB-1:0] v;
    integer k;
    begin
      popk = 9'd0;
      for (k = 0; k < KB; k = k + 1)
        popk = popk + {8'd0, v[k]};
    end
  endfunction

  // ---------------------------------------------------------------- DUT
  wire [63:0] t_tdata, q_tdata, m_tdata;
  wire        t_tvalid, t_tready, t_tlast, q_tvalid, q_tready, q_tlast;
  wire        m_tvalid, m_tready, m_tlast;
  wire        st_wbank, st_swap_pend, st_busy;

  fbe_bfm #(.LANES(LANES), .MAX_T(MAX_T), .MAX_Q(MAX_Q), .OFIFO_DEPTH(8)) dut (
    .clk(clk), .rst_n(rst_n),
    .s_t_axis_tdata(t_tdata), .s_t_axis_tvalid(t_tvalid), .s_t_axis_tready(t_tready), .s_t_axis_tlast(t_tlast),
    .s_q_axis_tdata(q_tdata), .s_q_axis_tvalid(q_tvalid), .s_q_axis_tready(q_tready), .s_q_axis_tlast(q_tlast),
    .m_axis_tdata(m_tdata), .m_axis_tvalid(m_tvalid), .m_axis_tready(m_tready), .m_axis_tlast(m_tlast),
    .cfg_mode(mode), .cfg_ratio_en(ratio_en), .cfg_num(num), .cfg_den(den),
    .cfg_auto_swap(1'b1), .swap_req(1'b0),
    .st_wbank(st_wbank), .st_swap_pend(st_swap_pend), .st_busy(st_busy));

  // ---------------------------------------------------------------- stimulus
  // train: m_in descriptors (4 beats each, tlast on the last word) [+ terminator]; m_in = 0: 1 terminator
  wire [9:0] t_tot = (m_in == 8'd0) ? 10'd1 : ({m_in, 2'b00} + {9'd0, t_term});
  wire [9:0] q_tot = (n_in == 8'd0) ? 10'd1 : ({n_in, 2'b00} + {9'd0, q_term});
  reg  [9:0] tbc, qbc;                       // beats accepted
  reg        q_go;                           // train set loaded and swapped in
  reg        stalled;
  wire       stall_en = (STALL == 1);
  (* anyconst *) reg [6:0] gq_at, go_at;      // STALL = 2: gap windows [at, at + len)
  (* anyconst *) reg [2:0] gq_len, go_len;
  always @* begin
    assume (gq_len <= GAPMAX);
    assume (go_len <= GAPMAX);
  end
  wire       gap_q = (STALL == 2) && ({3'd0, step} >= gq_at) && ({3'd0, step} < {3'd0, gq_at} + gq_len);
  wire       gap_o = (STALL == 2) && ({3'd0, step} >= go_at) && ({3'd0, step} < {3'd0, go_at} + go_len);
  assign t_tvalid = rst_n & (tbc < t_tot) & ~(stall_en & stall_t);
  assign t_tlast  = (tbc == t_tot - 1'b1);
  assign q_tvalid = rst_n & q_go & (qbc < q_tot) & ~(stall_en & stall_q) & ~gap_q;
  assign q_tlast  = (qbc == q_tot - 1'b1);
  assign m_tready = ~(stall_en & stall_o) & ~gap_o;

  reg [255:0] t_desc, q_desc;
  integer a;
  always @* begin
    t_desc = base;
    q_desc = base;
    for (a = 0; a < MMAX; a = a + 1)
      if (tbc[9:2] == a) t_desc = base ^ spread(tbits[a*KB +: KB]);
    for (a = 0; a < NMAX; a = a + 1)
      if (qbc[9:2] == a) q_desc = base ^ spread(qbits[a*KB +: KB]);
  end
  assign t_tdata = t_desc[64*tbc[1:0] +: 64];
  assign q_tdata = q_desc[64*qbc[1:0] +: 64];

  always @(posedge clk) begin
    if (t_tvalid & t_tready) tbc <= tbc + 1'b1;
    if (q_tvalid & q_tready) qbc <= qbc + 1'b1;
    if (tbc == t_tot && st_wbank && !st_swap_pend) q_go <= 1'b1;
    if (stall_en & (stall_t | stall_q | stall_o)) stalled <= 1'b1;
    if (!rst_n) begin
      tbc <= 10'd0;
      qbc <= 10'd0;
      q_go <= 1'b0;
      stalled <= 1'b0;
    end
  end

  // ---------------------------------------------------------------- reference (two-pass definition)
  wire [7:0] n_eff = (n_in > MAX_Q) ? MAX_Q : n_in;
  wire [7:0] m_eff = (m_in > MAX_T) ? MAX_T : m_in;
  wire       t_ovf = (m_in > MAX_T);
  wire       q_ovf = (n_in > MAX_Q);
  wire       v2    = (m_eff >= 8'd2);

  reg [NMAX*9-1:0]  r_d1, r_d2;
  reg [NMAX*10-1:0] r_j1, r_j2;
  reg [MMAX*10-1:0] r_b;                     // b(j)
  reg [NMAX-1:0]    r_emit;
  reg [NMAX*64-1:0] r_rec;
  reg [10:0]        r_cnt;
  reg [8:0]  dd, b1, b2, bd;
  reg [9:0]  c1, c2, bi, bsel;
  reg        keep, pass;
  reg [16:0] p1, p2;
  integer i, j;
  always @* begin
    for (i = 0; i < NMAX; i = i + 1) begin
      b1 = 9'd511; b2 = 9'd511; c1 = 10'd0; c2 = 10'd0;
      for (j = 0; j < MMAX; j = j + 1)
        if (j < m_eff) begin
          dd = popk(qbits[i*KB +: KB] ^ tbits[j*KB +: KB]);
          if (dd < b1) begin
            b2 = b1; c2 = c1; b1 = dd; c1 = j;
          end else if (dd < b2) begin
            b2 = dd; c2 = j;
          end
        end
      r_d1[i*9 +: 9] = b1; r_j1[i*10 +: 10] = c1;
      r_d2[i*9 +: 9] = b2; r_j2[i*10 +: 10] = c2;
    end
    for (j = 0; j < MMAX; j = j + 1) begin
      bd = 9'd511; bi = 10'd0;
      for (i = 0; i < NMAX; i = i + 1)
        if (i < n_eff) begin
          dd = popk(qbits[i*KB +: KB] ^ tbits[j*KB +: KB]);
          if (dd < bd) begin
            bd = dd; bi = i;
          end
        end
      r_b[j*10 +: 10] = bi;
    end
    r_cnt = 11'd0;
    for (i = 0; i < NMAX; i = i + 1) begin
      bsel = 10'd0;
      for (j = 0; j < MMAX; j = j + 1)
        if (r_j1[i*10 +: 10] == j) bsel = r_b[j*10 +: 10];
      keep = (bsel == i);
      p1 = {9'd0, den} * {8'd0, r_d1[i*9 +: 9]};
      p2 = {9'd0, num} * {8'd0, r_d2[i*9 +: 9]};
      pass = v2 & (p1 < p2);
      r_emit[i] = (i < n_eff) & (m_eff != 8'd0) & (~mode[1] | keep) & (~ratio_en | pass);
      r_rec[i*64 +: 64] = {4'h3, pass, v2 & (mode != 2'd0),
                           (v2 & (mode != 2'd0)) ? r_d2[i*9 +: 9] : 9'd0,
                           (v2 & (mode != 2'd0)) ? r_j2[i*10 +: 10] : 10'd0,
                           r_d1[i*9 +: 9], r_j1[i*10 +: 10], 10'd0, i[9:0]};
      r_cnt = r_cnt + {10'd0, r_emit[i]};
    end
  end

  // ---------------------------------------------------------------- output checker
  reg  [9:0]  ptr;                           // all emitted indices < ptr have been output
  reg         done;
  reg  [9:0]  nxt;                           // next expected index (NMAX = none)
  reg  [63:0] exp_rec;
  always @* begin
    nxt = NMAX;
    exp_rec = 64'd0;
    for (i = NMAX - 1; i >= 0; i = i - 1)
      if (i >= ptr && r_emit[i]) begin
        nxt = i;
        exp_rec = r_rec[i*64 +: 64];
      end
  end
  wire [63:0] exp_ftr = {4'hF, mode, ratio_en, t_ovf, q_ovf, 1'b0, r_cnt, {3'd0, n_eff}, {3'd0, m_eff}, 21'd0};
  wire [63:0] FTR_MASK = ~64'h1F_FFFF;
  wire        pop = m_tvalid & m_tready;

  always @(posedge clk) begin
    if (rst_n) begin
      if (pop) begin
        assert (!done);
        if (!m_tlast) begin
          assert (nxt != NMAX);
          assert (m_tdata == exp_rec);
        end else begin
          assert (nxt == NMAX);
          assert ((m_tdata & FTR_MASK) == exp_ftr);
        end
      end
      if (done) assert (!m_tvalid);
      if (step >= DONE_BY && !stalled) assert (done);
    end
    if (pop) begin
      if (m_tlast) done <= 1'b1;
      else         ptr  <= m_tdata[9:0] + 1'b1;
    end
    if (!rst_n) begin
      ptr  <= 10'd0;
      done <= 1'b0;
    end
  end
endmodule

`default_nettype wire
