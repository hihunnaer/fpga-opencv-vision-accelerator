// Formal-only checker for hist_unit, textually included inside the module when FORMAL is defined
// (Yosys 0.33 has no bind / hierarchical references, and the inductive invariants need internal
// state). Nothing here drives a design signal. Formal settings:
//   default   LOG2B_P=4: L is always 4 after clamping and every bin is inside the scan range.
//   FV_LFREE  LOG2B_P=5 (tasks *_l5): in_l free, so L in {4,5} per pixel (clamped). Partial scans
//             (L < LOG2B_P: only bins 0..15 scanned and cleared) and L changes between pixels
//             (stale-bin clearing) are covered. Environment contract of dtof_top (assumed here):
//             L is constant within a pixel, and an accepted photon's bin is < 1<<L (dtof_top
//             bins as tdc >> (10-L)). Without the bin contract a photon in a bin >= 1<<L is never
//             scanned nor cleared and resurfaces in a later pixel with a larger L (see
//             docs/bug_log_hist.md).
//
// Shadow model (from the ports only):
//   f_cur    saturating count of accepted photons with bin f_t in the pixel being received
//   f_q0/q1  FIFO of completed, not fully scanned pixels (q0 = the one being / next scanned)
//   f_idx    index of the scan beat currently at the head of the scan stream
// Properties (all immediate assertions; f_t is an anyconst bin):
//   P1 sc_data == f_q0 whenever the head scan beat is bin f_t (conservation incl. saturation)
//   P2 sc_first/sc_last exactly on beats 0 and (1<<L)-1, scans in pixel order, never a scan
//      beat without an outstanding pixel, never more than 2 outstanding pixels
//   P3 in_ready never 0 in the middle of a pixel; 0 during init
//   P4 sc_l (and sc_pc under PC_CHECK) of the scan == the pixel's values
// Everything tagged "INV" is a strengthening invariant (also proven) that makes the property
// inductive; they describe the forwarding network (H1/H2), drain (H5), clear (H6) and swap (H7).

  (* anyconst *) logic [AW-1:0] f_t;

  function automatic logic [CNT_W-1:0] f_sinc(input logic [CNT_W-1:0] x, input logic en);
    f_sinc = (en && x != CMAX) ? x + 1'b1 : x;
  endfunction

  logic [CNT_W-1:0] f_cur, f_cur_nxt, f_q0, f_q1;
  logic [3:0]       f_ql0, f_ql1;
  logic [1:0]       f_qn;
  logic [AW-1:0]    f_idx;
  logic             f_mid, f_push, f_pop;
  logic [AW-1:0]    f_fa0, f_fa1, f_fa2;       // scan address carried by each FIFO slot

  assign f_cur_nxt = f_sinc(f_cur, in_fire && in_photon && (in_bin == f_t));
  assign f_push    = tl;
  assign f_pop     = sc_fire && sc_last;

`ifdef PC_CHECK
  logic [19:0] f_pcur, f_pcur_nxt, f_pq0, f_pq1;
  assign f_pcur_nxt = (in_fire && in_photon && f_pcur != 20'hFFFFF) ? f_pcur + 20'd1 : f_pcur;
`endif

  always_ff @(posedge clk) begin
    if (rst) begin
      f_cur <= '0; f_qn <= 2'd0; f_idx <= '0; f_mid <= 1'b0;
      f_q0 <= '0; f_q1 <= '0; f_ql0 <= LMAX; f_ql1 <= LMAX;
`ifdef PC_CHECK
      f_pcur <= '0; f_pq0 <= '0; f_pq1 <= '0;
`endif
    end else begin
      if (in_fire) f_mid <= !in_last;
      f_cur <= f_push ? '0 : f_cur_nxt;
`ifdef PC_CHECK
      f_pcur <= f_push ? '0 : f_pcur_nxt;
`endif
      if (sc_fire) f_idx <= sc_last ? '0 : f_idx + 1'b1;
      case ({f_push, f_pop})
        2'b10: begin
          if (f_qn == 2'd0) begin f_q0 <= f_cur_nxt; f_ql0 <= lc; end
          else              begin f_q1 <= f_cur_nxt; f_ql1 <= lc; end
`ifdef PC_CHECK
          if (f_qn == 2'd0) f_pq0 <= f_pcur_nxt; else f_pq1 <= f_pcur_nxt;
`endif
          f_qn <= f_qn + 2'd1;
        end
        2'b01: begin
          f_q0 <= f_q1; f_ql0 <= f_ql1;
`ifdef PC_CHECK
          f_pq0 <= f_pq1;
`endif
          f_qn <= f_qn - 2'd1;
        end
        2'b11: begin
          if (f_qn == 2'd1) begin f_q0 <= f_cur_nxt; f_ql0 <= lc; end
          else begin f_q0 <= f_q1; f_ql0 <= f_ql1; f_q1 <= f_cur_nxt; f_ql1 <= lc; end
`ifdef PC_CHECK
          if (f_qn == 2'd1) f_pq0 <= f_pcur_nxt; else begin f_pq0 <= f_pq1; f_pq1 <= f_pcur_nxt; end
`endif
        end
        default: ;
      endcase
    end
    if (rd_v && wp == 2'd0) f_fa0 <= rd_addr;
    if (rd_v && wp == 2'd1) f_fa1 <= rd_addr;
    if (rd_v && wp == 2'd2) f_fa2 <= rd_addr;
  end

  // ---- derived views
  logic [CNT_W-1:0] f_m0, f_m1, f_ma, f_mi, f_rda, f_rdi;
  assign f_m0  = mem0[f_t];
  assign f_m1  = mem1[f_t];
  assign f_ma  = act ? f_m1 : f_m0;          // active bank word f_t
  assign f_mi  = act ? f_m0 : f_m1;          // idle bank word f_t
  assign f_rdi = rd_idle;

  logic f_n1a, f_n2a, f_n1i, f_n2i, f_any1i, f_any2i;
  assign f_n1a   = s1_v && (s1_bk == act)  && (s1_bin == f_t);
  assign f_n2a   = s2_v && (s2_bk == act)  && (s2_bin == f_t);
  assign f_n1i   = s1_v && (s1_bk != act)  && (s1_bin == f_t);
  assign f_n2i   = s2_v && (s2_bk != act)  && (s2_bin == f_t);
  assign f_any1i = s1_v && (s1_bk != act);
  assign f_any2i = s2_v && (s2_bk != act);

  // FIFO slot views (slot k positions after the head)
  logic [1:0]    f_p1, f_p2;
  logic [AW-1:0] f_ha, f_a1, f_a2;
  logic [FW-1:0] f_e1, f_e2;
  assign f_p1 = inc3(rp);
  assign f_p2 = inc3(f_p1);
  function automatic logic [AW-1:0] f_fa_at(input logic [1:0] p, input logic [AW-1:0] a0,
                                            input logic [AW-1:0] a1, input logic [AW-1:0] a2);
    f_fa_at = (p == 2'd0) ? a0 : ((p == 2'd1) ? a1 : a2);
  endfunction
  function automatic logic [FW-1:0] f_fq_at(input logic [1:0] p, input logic [FW-1:0] e0,
                                            input logic [FW-1:0] e1, input logic [FW-1:0] e2);
    f_fq_at = (p == 2'd0) ? e0 : ((p == 2'd1) ? e1 : e2);
  endfunction
  assign f_ha = f_fa_at(rp, f_fa0, f_fa1, f_fa2);
  assign f_a1 = f_fa_at(f_p1, f_fa0, f_fa1, f_fa2);
  assign f_a2 = f_fa_at(f_p2, f_fa0, f_fa1, f_fa2);
  assign f_e1 = f_fq_at(f_p1, fq0, fq1, fq2);
  assign f_e2 = f_fq_at(f_p2, fq0, fq1, fq2);

  // scan progress in AW+1 bits: popped < f_idx <= in FIFO < f_idx+fcnt <= rd stage < issued
  logic [AW:0] f_cleared, f_issued, f_len, f_tt;
  assign f_cleared = {1'b0, f_idx} + {{(AW-1){1'b0}}, fcnt};
  assign f_issued  = f_cleared + {{AW{1'b0}}, rd_v};
  assign f_len     = {1'b0, sc_mask} + 1'b1;
  assign f_tt      = {1'b0, f_t};

`ifdef FV_LFREE
  // ---- environment contract (see header): L constant within a pixel, bin < 1<<L
  logic [3:0] f_lpix;                        // clamped L of the pixel being received (f_mid)
  always_ff @(posedge clk) if (in_fire && !f_mid) f_lpix <= lc;
  always_comb begin
    if (!rst) begin
      if (in_fire && f_mid) assume (lc == f_lpix);
`ifndef FV_NO_BINC   // (drop the bin contract: demonstrates the stale-count failure, bug log)
      if (in_fire && in_photon) assume (in_bin <= mask_of(lc));
`endif
    end
  end
`endif

// FV_A(c): by default all checks are AND-ed into one assertion f_ok (abc pdr proves each output
// separately, so one combined output lets it use every invariant at once); with FV_SPLIT each
// check is its own assertion (for locating a failure with smtbmc).
`ifdef FV_SPLIT
`define FV_A(c) assert (c)
`else
`define FV_A(c) f_ok = f_ok && (c)
`endif
  // Combinational immediate assertions: they constrain the *current* state, so the conjunction of
  // properties + invariants is directly an inductive invariant for PDR (a clocked assert would
  // only check last cycle's values through an extra flop, hiding the invariants from the solver).
  logic f_ok;
  always_comb begin
    f_ok = 1'b1;
    if (!rst) begin
      // ---------------- design-level sanity
      `FV_A(!(rmw0 && clr0));
      `FV_A(!(rmw1 && clr1));
      // (all checks are on state only, no inputs: PDR's bad states are then plain latch cubes)
      `FV_A(!(init_q && (s1_v || s2_v || w1_v || w2_v || rd_v || scan_busy || pend)));
      `FV_A(!(pend && !scan_busy));
      // ---------------- P2: outstanding-pixel bookkeeping
      `FV_A(f_qn == {1'b0, scan_busy} + {1'b0, pend});            // INV (also no-loss)
      `FV_A(f_qn != 2'd3);
      `FV_A(!(f_qn == 2'd2 && in_ready));          // => a 3rd outstanding pixel can't be pushed
      // ---------------- P3: back-pressure rule
      `FV_A(!(f_mid && !in_ready));
      `FV_A(!(init_busy && in_ready));
      `FV_A(!(pend && f_mid));                                    // INV
      // ---------------- P2 / P4 on every presented scan beat
      if (sc_valid) begin
        `FV_A(f_qn != 2'd0);
        `FV_A(sc_first == (f_idx == '0));
        `FV_A(sc_last  == (f_idx == sc_mask));
        `FV_A(sc_l == f_ql0);
        // ---- P1: conservation for the tracked bin
        if (f_idx == f_t) `FV_A(sc_data == f_q0);
      end
`ifdef PC_CHECK
      if (scan_busy) `FV_A(sc_pc == f_pq0);
      if (pend) `FV_A(hold_pc == f_pq1);
      if (!pend) `FV_A(pc_acc == f_pcur);
      else       `FV_A(f_pcur == '0 && pc_acc == '0);
`endif
      // ---------------- INV: scan engine bookkeeping
      if (!scan_busy) begin
        `FV_A(iss_done && !rd_v && fcnt == 2'd0 && f_idx == '0);
        `FV_A(!f_any1i && !f_any2i);                               // nothing in flight to idle
      end else begin
        `FV_A(sc_l == f_ql0 && sc_mask == mask_of(f_ql0));
        if (iss_done) `FV_A(f_issued == f_len);
        else          `FV_A(f_issued == {1'b0, iss_addr} && f_issued < f_len);
        `FV_A(f_cleared <= f_len);
        if (f_issued != '0) `FV_A(!f_any1i && !f_any2i);           // H5 drain before scan
      end
      if (pend) `FV_A(hold_l == f_ql1);
      `FV_A(f_ql0 >= 4'd4 && f_ql0 <= LMAX && f_ql1 >= 4'd4 && f_ql1 <= LMAX);
      `FV_A(sc_l >= 4'd4 && sc_l <= LMAX && sc_mask == mask_of(sc_l));
      `FV_A(fcnt != 2'd3 || !rd_v);
      `FV_A(rp != 2'd3);
      `FV_A(wp != 2'd3);
      `FV_A(wp == (fcnt == 2'd0 ? rp : (fcnt == 2'd1 ? f_p1 : (fcnt == 2'd2 ? f_p2 : rp))));
      if (rd_v) `FV_A(rd_addr == f_cleared[AW-1:0] && rd_first == (rd_addr == '0)
                        && rd_last == (rd_addr == sc_mask));
      if (fcnt >= 2'd1) `FV_A(f_ha == f_idx && sc_first == (f_ha == '0));
      if (fcnt >= 2'd2) `FV_A(f_a1 == f_idx + 1'b1 && f_e1[CNT_W] == (f_a1 == '0)
                                && f_e1[CNT_W+1] == (f_a1 == sc_mask));
      if (fcnt == 2'd3) `FV_A(f_a2 == f_idx + 2'd2 && f_e2[CNT_W] == (f_a2 == '0)
                                && f_e2[CNT_W+1] == (f_a2 == sc_mask));
      if (fcnt >= 2'd2 && f_a1 == f_t) `FV_A(f_e1[CNT_W-1:0] == f_q0);
      if (fcnt == 2'd3 && f_a2 == f_t) `FV_A(f_e2[CNT_W-1:0] == f_q0);
      // ---------------- INV: forwarding network, restricted to bin f_t (H1/H2/H3)
      if (s2_v && s2_bin == f_t) `FV_A(base == (s2_bk ? f_m1 : f_m0));
      if (s1_v && s1_bin == f_t
          && !(s2_v && s2_bk == s1_bk && s2_bin == s1_bin)
          && !(w1_v && w1_bk == s1_bk && w1_bin == s1_bin))
        `FV_A((s1_bk ? rd1 : rd0) == (s1_bk ? f_m1 : f_m0));
      if (w1_v && w1_bin == f_t) `FV_A(w1_val == (w1_bk ? f_m1 : f_m0));
      // ---------------- INV: bank contents for bin f_t
      if (init_q) begin
        if (f_t < init_cnt) `FV_A(f_m0 == '0 && f_m1 == '0);
        `FV_A(f_cur == '0 && !f_mid);
      end else begin
        // active bank: in-flight + committed == shadow of the pixel it holds
        if (!pend) `FV_A(f_cur == f_sinc(f_sinc(f_ma, f_n2a), f_n1a));
        else       `FV_A(f_q1  == f_sinc(f_sinc(f_ma, f_n2a), f_n1a) && f_cur == '0);
        // idle bank (H6/H7)
        if (!scan_busy) `FV_A(f_mi == '0);
        else if (f_issued <= f_tt) `FV_A(f_q0 == f_sinc(f_sinc(f_mi, f_n2i), f_n1i));
        else if (f_cleared <= f_tt) `FV_A(f_rdi == f_q0);         // read in flight (rd stage)
        else `FV_A(f_mi == '0);                                   // already read and cleared
      end
`ifdef FV_LFREE
`ifndef FV_NO_BINC
      // ---------------- INV (partial scans): the tracked bin's shadow count is 0 in every pixel
      // whose L puts f_t outside the scan range (nothing scans it then; with the idle-bank
      // invariant above this says "bank word f_t is 0": no stale count survives into a pixel
      // with a larger L)
      if (!f_mid) `FV_A(f_cur == '0);
      else `FV_A(f_lpix >= 4'd4 && f_lpix <= LMAX && (f_t <= mask_of(f_lpix) || f_cur == '0));
      if (f_qn != 2'd0 && f_t > mask_of(f_ql0)) `FV_A(f_q0 == '0);
      if (f_qn == 2'd2 && f_t > mask_of(f_ql1)) `FV_A(f_q1 == '0);
`endif
`endif
    end
  end
`ifndef FV_SPLIT
  always_comb assert (f_ok);
`endif

`ifdef FV_LFREE
  logic f_seen4;             // a partial (L=4) scan has completed
  always_ff @(posedge clk) begin
    if (rst) f_seen4 <= 1'b0;
    else if (sc_fire && sc_last && sc_l == 4'd4) f_seen4 <= 1'b1;
  end
`endif
  // reachability (cover task)
  always_comb begin
    if (!rst) begin
      cover (sc_fire && f_idx == f_t && sc_data == CMAX);
      cover (f_pop && pend);
      cover (sc_fire && sc_last && f_q0 == CNT_W'(3));
`ifdef FV_LFREE
      // a partial scan (L=4: 16 of the 32 bins scanned and cleared) completes (step ~52)
      cover (sc_fire && sc_last && sc_l == 4'd4);
`ifdef FV_COVER_DEEP
      // an L=5 pixel, scanned after a partial scan, shows a non-zero count in an upper bin
      // (f_t >= 16; step ~70, slow for smtbmc: task cover_l5_deep, not in the default list)
      cover (sc_fire && f_idx == f_t && f_t > mask_of(4'd4) && sc_data != '0 && f_seen4);
`endif
`endif
    end
  end
