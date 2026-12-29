// Formal-only checker for hist_unit4 (BPC_P = 4), textually included inside the module when FORMAL is
// defined; the same properties as formal/hist_unit_fv.svh (hist_unit), restated for the banked memory and
// the 4-bin scan beats. Setting (task kind4 / bmc4 / cover4 of formal/hist_conservation.sby): LOG2B_P = 4,
// CNT_W = 4 (saturation at 15): L is always 4 after clamping, a scan is 4 groups of 4 bins. The tracked bin
// f_t (anyconst, declared in hist_unit4.sv) lives in lane f_t[1:0] at group address f_t >> 2; fv_words holds
// its word in each of the 8 sub-banks.
//
// Shadow model (ports only): f_cur = saturating count of accepted photons in bin f_t in the pixel being
// received; f_q0/f_q1 = completed, not fully scanned pixels; f_idx = group index of the head scan beat.
// Properties: P1 lane f_t[1:0] of the scan beat of group f_t >> 2 == f_q0 (conservation incl. saturation);
// P2 sc_first / sc_last on groups 0 / (1<<(L-2))-1, scans in pixel order, <= 2 outstanding pixels;
// P3 in_ready never 0 inside a pixel, 0 during init; P4 sc_l of the scan == the pixel's L. INV lines are
// strengthening invariants (forwarding H1/H2 incl. the bank id, drain H5, clear H6, swap H7).

  function automatic logic [CNT_W-1:0] f_sinc(input logic [CNT_W-1:0] x, input logic en);
    f_sinc = (en && x != CMAX) ? x + 1'b1 : x;
  endfunction

  logic [GW-1:0] f_tg;                         // group of the tracked bin
  logic [1:0]    f_tl;                         // its lane
  assign f_tg = f_t[AW-1:2];
  assign f_tl = f_t[1:0];

  logic [CNT_W-1:0] f_cur, f_cur_nxt, f_q0, f_q1;
  logic [3:0]       f_ql0, f_ql1;
  logic [1:0]       f_qn;
  logic [GW-1:0]    f_idx;
  logic             f_mid, f_push, f_pop;
  logic [GW-1:0]    f_fa0, f_fa1, f_fa2;       // scan group address carried by each FIFO slot

  assign f_cur_nxt = f_sinc(f_cur, in_fire && in_photon && (in_bin == f_t));
  assign f_push    = tl;
  assign f_pop     = sc_fire && sc_last;

  always_ff @(posedge clk) begin
    if (rst) begin
      f_cur <= '0; f_qn <= 2'd0; f_idx <= '0; f_mid <= 1'b0;
      f_q0 <= '0; f_q1 <= '0; f_ql0 <= LMAX; f_ql1 <= LMAX;
    end else begin
      if (in_fire) f_mid <= !in_last;
      f_cur <= f_push ? '0 : f_cur_nxt;
      if (sc_fire) f_idx <= sc_last ? '0 : f_idx + 1'b1;
      case ({f_push, f_pop})
        2'b10: begin
          if (f_qn == 2'd0) begin f_q0 <= f_cur_nxt; f_ql0 <= lc; end
          else              begin f_q1 <= f_cur_nxt; f_ql1 <= lc; end
          f_qn <= f_qn + 2'd1;
        end
        2'b01: begin
          f_q0 <= f_q1; f_ql0 <= f_ql1;
          f_qn <= f_qn - 2'd1;
        end
        2'b11: begin
          if (f_qn == 2'd1) begin f_q0 <= f_cur_nxt; f_ql0 <= lc; end
          else begin f_q0 <= f_q1; f_ql0 <= f_ql1; f_q1 <= f_cur_nxt; f_ql1 <= lc; end
        end
        default: ;
      endcase
    end
    if (rd_v && wp == 2'd0) f_fa0 <= rd_addr;
    if (rd_v && wp == 2'd1) f_fa1 <= rd_addr;
    if (rd_v && wp == 2'd2) f_fa2 <= rd_addr;
  end

  // ---- derived views
  function automatic logic [CNT_W-1:0] f_lane(input logic [DW-1:0] g, input logic [1:0] l);
    f_lane = g[CNT_W*l +: CNT_W];
  endfunction
  logic [CNT_W-1:0] f_m0, f_m1, f_ma, f_mi, f_rdi, f_rd1;
  assign f_m0  = fv_words[CNT_W*{1'b0, f_tl} +: CNT_W];   // bank 0, word of f_t
  assign f_m1  = fv_words[CNT_W*{1'b1, f_tl} +: CNT_W];   // bank 1
  assign f_ma  = act ? f_m1 : f_m0;
  assign f_mi  = act ? f_m0 : f_m1;
  assign f_rdi = f_lane(rd_idle, f_tl);
  assign f_rd1 = rd_all[32'(s1_sel)*CNT_W +: CNT_W];      // read data seen by the photon in S1

  logic f_n1a, f_n2a, f_n1i, f_n2i, f_any1i, f_any2i;
  assign f_n1a   = s1_v && (s1_bk == act)  && (s1_bin == f_t);
  assign f_n2a   = s2_v && (s2_bk == act)  && (s2_bin == f_t);
  assign f_n1i   = s1_v && (s1_bk != act)  && (s1_bin == f_t);
  assign f_n2i   = s2_v && (s2_bk != act)  && (s2_bin == f_t);
  assign f_any1i = s1_v && (s1_bk != act);
  assign f_any2i = s2_v && (s2_bk != act);

  logic [1:0]    f_p1, f_p2;
  logic [GW-1:0] f_ha, f_a1, f_a2;
  logic [FW-1:0] f_e1, f_e2;
  assign f_p1 = inc3(rp);
  assign f_p2 = inc3(f_p1);
  function automatic logic [GW-1:0] f_fa_at(input logic [1:0] p, input logic [GW-1:0] a0,
                                            input logic [GW-1:0] a1, input logic [GW-1:0] a2);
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

  // scan progress in groups (GW+1 bits): popped < f_idx <= in FIFO < f_idx+fcnt <= rd stage < issued
  logic [GW:0] f_cleared, f_issued, f_len, f_tt;
  assign f_cleared = {1'b0, f_idx} + (GW+1)'(fcnt);
  assign f_issued  = f_cleared + (GW+1)'(rd_v);
  assign f_len     = {1'b0, sc_gmask} + 1'b1;
  assign f_tt      = {1'b0, f_tg};

  logic f_ok;
  always_comb begin
    f_ok = 1'b1;
    if (!rst) begin
      f_ok = f_ok && !(rmw[0] && clr[0]) && !(rmw[1] && clr[1]);
      f_ok = f_ok && !(init_q && (s1_v || s2_v || w1_v || w2_v || rd_v || scan_busy || pend));
      f_ok = f_ok && !(pend && !scan_busy);
      // P2 outstanding pixels
      f_ok = f_ok && (f_qn == {1'b0, scan_busy} + {1'b0, pend}) && (f_qn != 2'd3) && !(f_qn == 2'd2 && in_ready);
      // P3 back-pressure rule
      f_ok = f_ok && !(f_mid && !in_ready) && !(init_busy && in_ready) && !(pend && f_mid);
      // P2 / P4 / P1 on the presented scan beat
      if (sc_valid) begin
        f_ok = f_ok && (f_qn != 2'd0) && (sc_first == (f_idx == '0)) && (sc_last == (f_idx == sc_gmask))
                    && (sc_l == f_ql0);
        if (f_idx == f_tg) f_ok = f_ok && (f_lane(sc_data, f_tl) == f_q0);           // P1
      end
      // INV scan engine
      if (!scan_busy) begin
        f_ok = f_ok && iss_done && !rd_v && (fcnt == 2'd0) && (f_idx == '0) && !f_any1i && !f_any2i;
      end else begin
        f_ok = f_ok && (sc_l == f_ql0) && (sc_gmask == gmask_of(f_ql0));
        if (iss_done) f_ok = f_ok && (f_issued == f_len);
        else          f_ok = f_ok && (f_issued == {1'b0, iss_addr}) && (f_issued < f_len);
        f_ok = f_ok && (f_cleared <= f_len);
        if (f_issued != '0) f_ok = f_ok && !f_any1i && !f_any2i;                    // H5 drain
      end
      if (pend) f_ok = f_ok && (hold_l == f_ql1);
      f_ok = f_ok && (f_ql0 == 4'd4) && (f_ql1 == 4'd4) && (sc_l == 4'd4) && (sc_gmask == gmask_of(sc_l));
      f_ok = f_ok && (fcnt != 2'd3 || !rd_v) && (rp != 2'd3) && (wp != 2'd3);
      f_ok = f_ok && (wp == (fcnt == 2'd0 ? rp : (fcnt == 2'd1 ? f_p1 : (fcnt == 2'd2 ? f_p2 : rp))));
      if (rd_v) f_ok = f_ok && (rd_addr == f_cleared[GW-1:0]) && (rd_first == (rd_addr == '0))
                            && (rd_last == (rd_addr == sc_gmask));
      if (fcnt >= 2'd1) f_ok = f_ok && (f_ha == f_idx) && (sc_first == (f_ha == '0));
      if (fcnt >= 2'd2) f_ok = f_ok && (f_a1 == f_idx + 1'b1) && (f_e1[DW] == (f_a1 == '0))
                                    && (f_e1[DW+1] == (f_a1 == sc_gmask));
      if (fcnt == 2'd3) f_ok = f_ok && (f_a2 == f_idx + 2'd2) && (f_e2[DW] == (f_a2 == '0))
                                    && (f_e2[DW+1] == (f_a2 == sc_gmask));
      if (fcnt >= 2'd2 && f_a1 == f_tg) f_ok = f_ok && (f_lane(f_e1[DW-1:0], f_tl) == f_q0);
      if (fcnt == 2'd3 && f_a2 == f_tg) f_ok = f_ok && (f_lane(f_e2[DW-1:0], f_tl) == f_q0);
      // INV forwarding network for bin f_t (H1 / H2 / H3, bank id included)
      if (s2_v && s2_bin == f_t) f_ok = f_ok && (base == (s2_bk ? f_m1 : f_m0));
      if (s1_v && s1_bin == f_t
          && !(s2_v && s2_bk == s1_bk && s2_bin == s1_bin)
          && !(w1_v && w1_bk == s1_bk && w1_bin == s1_bin))
        f_ok = f_ok && (f_rd1 == (s1_bk ? f_m1 : f_m0));
      if (w1_v && w1_bin == f_t) f_ok = f_ok && (w1_val == (w1_bk ? f_m1 : f_m0));
      // INV bank contents for bin f_t
      if (init_q) begin
        if (f_tg < init_cnt) f_ok = f_ok && (f_m0 == '0) && (f_m1 == '0);
        f_ok = f_ok && (f_cur == '0) && !f_mid;
      end else begin
        if (!pend) f_ok = f_ok && (f_cur == f_sinc(f_sinc(f_ma, f_n2a), f_n1a));
        else       f_ok = f_ok && (f_q1 == f_sinc(f_sinc(f_ma, f_n2a), f_n1a)) && (f_cur == '0);
        if (!scan_busy) f_ok = f_ok && (f_mi == '0);
        else if (f_issued <= f_tt) f_ok = f_ok && (f_q0 == f_sinc(f_sinc(f_mi, f_n2i), f_n1i));
        else if (f_cleared <= f_tt) f_ok = f_ok && (f_rdi == f_q0);
        else f_ok = f_ok && (f_mi == '0);
      end
    end
  end
  always_comb assert (f_ok);

  always_comb begin
    if (!rst) begin
      cover (sc_fire && f_idx == f_tg && f_lane(sc_data, f_tl) == CMAX);
      cover (f_pop && pend);
      cover (sc_fire && sc_last && f_q0 == CNT_W'(3));
    end
  end
