// fourier_unit — optional compressive Fourier-domain depth (docs/spec.md §4.F, stretch 2).
//
// Snoops the accepted input beats of dtof_top (no part of the histogram data path) and produces one
// result per pixel, in pixel order, into a 16-entry result FIFO that dtof_top merges into
// m_axis_depth: {en, word}; en = FOURIER_EN of the pixel's frame, word = {valid, 7'b0, conf, depth}.
//
// Front end (one photon per clock, never stalls):
//   A  input register: phase p = tdc with the 10-L low bits cleared, first/last/photon flags, and the
//      pixel's cfg (taken with the last beat)
//   B  8 dual-port ROM reads TRIG[k*p], TRIG[k*p - 256] (k = 1..8)
//   C  ROM data registered
//   acc  16 wrapping s24 accumulators (+ u14 saturating photon count); a pixel's first beat adds to 0
// At the last beat (in C) the record {C_k, S_k, ovf, cfg} moves into the decode register H0, or stays
// in the accumulators (rec_hold) while H0 is busy.
// Back-pressure (first beats only, `first_ok` is a function of registers): a new pixel may start iff
//   no record is pending (last beat in A/B/C or rec_hold), or exactly one is pending and H0 is free
//   (that record will move into H0 when it reaches the accumulators) — so the accumulators are never
//   needed by two pixels — and fewer than 16 pixels are in flight (started, depth word not yet left),
//   so the result FIFO can never overflow.
// Decoder (H0): Fourier pixels: evaluations of R(t) (one harmonic per clock: ROM read -> two s24 x s11
//   products -> accumulate), coarse batch (1024/Gp candidates), halving refinement (2 candidates per
//   level), final c -/+ 1, then a 7-step restoring divider (fraction, spec §4.7 rule), depth multiply,
//   result push. Non-Fourier pixels: result {en = 0} pushed in one cycle.
// Candidates are kept in phase units tp = t << (10 - L) (10 bit): mod-B arithmetic is the natural
// 10-bit wrap and the harmonic phases are k * tp mod 1024 (one adder per harmonic step).
module fourier_unit #(
  parameter int RF_LOG2 = 4
) (
  input  logic        clk,
  input  logic        rst,
  // snoop of the accepted input beats
  input  logic        in_acc,     // a beat is accepted this cycle
  input  logic        in_first,   // ... and it is the first beat of a pixel
  input  logic        in_last,
  input  logic        in_photon,
  input  logic [9:0]  in_tdc,
  input  logic [3:0]  in_l,       // the beat's L (constant over a pixel)
  input  logic        in_en,      // FOURIER_EN of the pixel's frame (taken with the last beat)
  input  logic [31:0] in_tdet,
  input  logic [15:0] in_mm,
  input  logic [15:0] in_off,
  input  logic [4:0]  in_cs,
  output logic        first_ok,   // a first beat of a pixel may be accepted (registered state only)
  // results, one per pixel in pixel order
  output logic        res_valid,
  input  logic        res_ready,
  output logic        res_en,
  output logic [31:0] res_word
);
  localparam int K   = 8;
  localparam int AW  = 24;                       // accumulator width
  localparam int RFD = 1 << RF_LOG2;
  localparam int CW  = 1 + 4 + 32 + 16 + 16 + 5; // cfg record: en, l, tdet, mm, off, cs

  // ================================================================ front end
  logic          a_v, a_first, a_last, a_ph;
  logic [9:0]    a_p;
  logic [CW-1:0] a_cfg;
  logic          b_v, b_first, b_last, b_ph;
  logic [CW-1:0] b_cfg;
  logic          c_v, c_first, c_last, c_ph;     // C: ROM data registered (DP16KD clock-to-out 5.6 ns)
  logic [CW-1:0] c_cfg;
  logic [9:0]    pmask;
  assign pmask = 10'h3FF << (4'd10 - in_l);

  always_ff @(posedge clk) begin
    if (rst) begin
      a_v <= 1'b0;
      b_v <= 1'b0;
      c_v <= 1'b0;
    end else begin
      a_v <= in_acc;
      b_v <= a_v;
      c_v <= b_v;
    end
    if (in_acc) begin
      a_first <= in_first;
      a_last  <= in_last;
      a_ph    <= in_photon;
      a_p     <= in_tdc & pmask;
      if (in_last) a_cfg <= {in_en, in_l, in_tdet, in_mm, in_off, in_cs};
    end
    b_first <= a_first;
    b_last  <= a_last;
    b_ph    <= a_ph;
    if (a_v && a_last) b_cfg <= a_cfg;
    c_first <= b_first;
    c_last  <= b_last;
    c_ph    <= b_ph;
    if (b_v && b_last) c_cfg <= b_cfg;
  end

  // harmonic phases k*p mod 1024 (shift-adds) and the sine addresses (x - 256 mod 1024)
  logic [10*K-1:0] ph_c, ph_s;
  always_comb begin
    ph_c[0*10 +: 10] = a_p;
    ph_c[1*10 +: 10] = a_p << 1;
    ph_c[2*10 +: 10] = (a_p << 1) + a_p;
    ph_c[3*10 +: 10] = a_p << 2;
    ph_c[4*10 +: 10] = (a_p << 2) + a_p;
    ph_c[5*10 +: 10] = ((a_p << 1) + a_p) << 1;
    ph_c[6*10 +: 10] = (a_p << 3) - a_p;
    ph_c[7*10 +: 10] = a_p << 3;
    for (int k = 0; k < K; k++) ph_s[k*10 +: 10] = ph_c[k*10 +: 10] - 10'd256;
  end

  logic [11*K-1:0] q_c, q_s, cq_c, cq_s;
  always_ff @(posedge clk) begin
    cq_c <= q_c;
    cq_s <= q_s;
  end
  genvar gk;
  generate
    for (gk = 0; gk < K; gk++) begin : g_rom
      logic signed [10:0] qa, qb;
      fourier_rom u_rom (.clk(clk), .en(1'b1), .addr_a(ph_c[gk*10 +: 10]), .addr_b(ph_s[gk*10 +: 10]),
                         .q_a(qa), .q_b(qb));
      assign q_c[gk*11 +: 11] = qa;
      assign q_s[gk*11 +: 11] = qb;
    end
  endgenerate

  // accumulators
  logic [AW*K-1:0] acc_c, acc_s, accn_c, accn_s;
  logic [13:0]     nph, nphn;
  always_comb begin
    for (int k = 0; k < K; k++) begin
      accn_c[k*AW +: AW] = (c_first ? AW'(0) : acc_c[k*AW +: AW])
                           + (c_ph ? {{(AW-11){cq_c[k*11+10]}}, cq_c[k*11 +: 11]} : AW'(0));
      accn_s[k*AW +: AW] = (c_first ? AW'(0) : acc_s[k*AW +: AW])
                           + (c_ph ? {{(AW-11){cq_s[k*11+10]}}, cq_s[k*11 +: 11]} : AW'(0));
    end
    nphn = c_first ? 14'(c_ph) : ((nph == 14'h3FFF) ? nph : nph + 14'(c_ph));
  end

  // ================================================================ record hand-over
  logic          h0_busy, rec_hold;
  logic          mv_direct, mv_hold, h0_load;
  logic [CW-1:0] rec_cfg;
  logic [2:0]    n_pend;
  logic [RF_LOG2:0] inflight;
  logic          res_pop;

  assign mv_direct = c_v && c_last && !h0_busy;
  assign mv_hold   = rec_hold && !h0_busy;
  assign h0_load   = mv_direct || mv_hold;
  assign n_pend    = 3'(a_v && a_last) + 3'(b_v && b_last) + 3'(c_v && c_last) + 3'(rec_hold);
  assign first_ok  = ((n_pend == 3'd0) || (n_pend == 3'd1 && !h0_busy))
                     && (inflight != (RF_LOG2+1)'(RFD));

  always_ff @(posedge clk) begin
    if (c_v) begin
      acc_c <= accn_c;
      acc_s <= accn_s;
      nph   <= nphn;
    end
    if (c_v && c_last && h0_busy) rec_cfg <= c_cfg;
    if (rst) begin
      rec_hold <= 1'b0;
      inflight <= '0;
    end else begin
      if (c_v && c_last && h0_busy) rec_hold <= 1'b1;
      else if (mv_hold)             rec_hold <= 1'b0;
      inflight <= inflight + (RF_LOG2+1)'(in_acc && in_first) - (RF_LOG2+1)'(res_pop);
    end
  end

  // ================================================================ H0 and decoder
  logic [AW*K-1:0] h_c, h_s;
  logic            h_ovf, h_en;
  logic [3:0]      h_l;
  logic [31:0]     h_tdet;
  logic [15:0]     h_mm, h_off;
  logic [4:0]      h_cs;

  always_ff @(posedge clk) begin
    if (h0_load) begin
      h_c   <= mv_direct ? accn_c : acc_c;
      h_s   <= mv_direct ? accn_s : acc_s;
      h_ovf <= (mv_direct ? nphn : nph) > 14'd8192;
      {h_en, h_l, h_tdet, h_mm, h_off, h_cs} <= mv_direct ? c_cfg : rec_cfg;
    end
  end

  localparam logic [3:0] S_IDLE = 4'd0, S_START = 4'd1, S_SRCH = 4'd2, S_FINAL = 4'd3, S_DIV = 4'd4,
                         S_POS = 4'd5, S_MUL = 4'd6, S_DEPTH = 4'd7, S_PUSH = 4'd8, S_PREP = 4'd9;
  logic [3:0] st;

  // ---- candidate issue
  logic [9:0]  unit, gp;           // one bin / coarse step, in phase units
  logic [9:0]  i_tp, i_ph;         // candidate being issued, its current harmonic phase
  logic [2:0]  i_k;                // harmonic index - 1
  logic        i_act;              // issuing a candidate
  logic [5:0]  i_left;             // candidates still to issue in the batch (after the current one)
  logic        i_role;             // 0: search candidate, 1: final neighbour
  logic [9:0]  i_next;             // next candidate of the batch
  logic [9:0]  i_stepc;            // step between the batch's candidates
  logic [4:0]  n_out;              // candidates issued whose result has not arrived
  assign unit = 10'd1 << (4'd10 - h_l);
  assign gp   = (h_l >= 4'd5) ? 10'd32 : unit;   // max(32, unit) phase units = max(B >> 5, 1) bins

  // ---- datapath pipeline: M1 (ROM data), MR (ROM data registered: DP16KD clock-to-out is 5.6 ns),
  //      M2 (products), M3 (accumulate)
  logic               m1_v, m1_kf, m1_kl, m1_role;
  logic [9:0]         m1_tp;
  logic signed [AW-1:0] m1_c, m1_s;
  logic               mr_v, mr_kf, mr_kl, mr_role;
  logic [9:0]         mr_tp;
  logic signed [AW-1:0] mr_c, mr_s;
  logic signed [15:0] mr_qc, mr_qs;
  logic               m2_v, m2_kf, m2_kl, m2_role;
  logic [9:0]         m2_tp;
  logic signed [39:0] m2_pc, m2_ps;     // s24 x s16
  logic               r_v, r_role;
  logic [9:0]         r_tp;
  logic signed [42:0] r_acc;            // |R| < 16 * 2^23 * 32767 < 2^42
  logic signed [15:0] d_qc, d_qs;       // decoder table TRIG_D (s16)
  logic [AW-1:0]      sel_c, sel_s;
  always_comb begin   // explicit 8:1 muxes (a variable part-select can infer arithmetic, B10)
    case (i_k)
      3'd0: begin sel_c = h_c[0*AW +: AW]; sel_s = h_s[0*AW +: AW]; end
      3'd1: begin sel_c = h_c[1*AW +: AW]; sel_s = h_s[1*AW +: AW]; end
      3'd2: begin sel_c = h_c[2*AW +: AW]; sel_s = h_s[2*AW +: AW]; end
      3'd3: begin sel_c = h_c[3*AW +: AW]; sel_s = h_s[3*AW +: AW]; end
      3'd4: begin sel_c = h_c[4*AW +: AW]; sel_s = h_s[4*AW +: AW]; end
      3'd5: begin sel_c = h_c[5*AW +: AW]; sel_s = h_s[5*AW +: AW]; end
      3'd6: begin sel_c = h_c[6*AW +: AW]; sel_s = h_s[6*AW +: AW]; end
      default: begin sel_c = h_c[7*AW +: AW]; sel_s = h_s[7*AW +: AW]; end
    endcase
  end

  fourier_drom u_drom (.clk(clk), .en(1'b1), .addr_a(i_ph), .addr_b(i_ph - 10'd256), .q_a(d_qc), .q_b(d_qs));

  always_ff @(posedge clk) begin
    if (rst) begin
      m1_v <= 1'b0;
      mr_v <= 1'b0;
      m2_v <= 1'b0;
      r_v  <= 1'b0;
    end else begin
      m1_v <= i_act;
      mr_v <= m1_v;
      m2_v <= mr_v;
      r_v  <= m2_v && m2_kl;
    end
    m1_kf   <= (i_k == 3'd0);
    m1_kl   <= (i_k == 3'd7);
    m1_role <= i_role;
    m1_tp   <= i_tp;
    m1_c    <= sel_c;
    m1_s    <= sel_s;
    mr_kf   <= m1_kf;
    mr_kl   <= m1_kl;
    mr_role <= m1_role;
    mr_tp   <= m1_tp;
    mr_c    <= m1_c;
    mr_s    <= m1_s;
    mr_qc   <= d_qc;
    mr_qs   <= d_qs;
    m2_kf   <= mr_kf;
    m2_kl   <= mr_kl;
    m2_role <= mr_role;
    m2_tp   <= mr_tp;
    m2_pc   <= mr_c * mr_qc;         // signed, 35-bit context
    m2_ps   <= mr_s * mr_qs;
    if (m2_v) begin
      r_acc  <= (m2_kf ? 43'sd0 : r_acc) + $signed({{3{m2_pc[39]}}, m2_pc}) + $signed({{3{m2_ps[39]}}, m2_ps});
      r_role <= m2_role;
      r_tp   <= m2_tp;
    end
  end

  // ---- search state
  logic               best_first;   // next search result is the first of the coarse batch
  logic [9:0]         best_tp;
  logic signed [42:0] best_r, ym1, yp1;
  logic [9:0]         s_p;          // refinement step (phase units)
  logic               fin_got;      // first final neighbour (c - 1) received

  // ---- divider / depth
  logic signed [43:0] dn_d;          // ym1 - yp1          (|.| < 2^43)
  logic signed [44:0] dd_d;          // ym1 - 2 y0 + yp1   (|.| < 2^44)
  logic signed [43:0] dn_q;          // registered (S_FINAL -> S_PREP)
  logic signed [44:0] dd_q;
  logic [43:0]        dn_a;
  logic [44:0]        dd_a;
  logic [9:0]         cbin;
  logic [52:0]        dv_r, dv_d;    // 256 |ym1 - yp1| < 2^51; 2 |dd| << 6 < 2^51
  logic [6:0]         dv_q;
  logic [2:0]         dv_it;
  logic               dv_big, dv_dz, dv_neg;
  logic [7:0]         q8;
  logic signed [8:0]  frac;
  logic signed [18:0] pos, pos_q;
  logic signed [35:0] pm;
  logic               valid_q;
  logic [7:0]         conf_q;
  logic signed [20:0] dsum;
  logic [15:0]        depth;
  logic               valid;
  logic [7:0]         conf;
  logic signed [27:0] y0s;           // Y = y0 >>> 15 (detection statistic, |Y| < 2^27)
  logic [27:0]        y0sh;
  logic [31:0]        w_q;
  logic               rf_in_ready, rf_push;

  assign dn_d  = $signed({ym1[42], ym1}) - $signed({yp1[42], yp1});
  assign dd_d  = $signed({{2{ym1[42]}}, ym1}) - $signed({best_r[42], best_r, 1'b0}) + $signed({{2{yp1[42]}}, yp1});
  assign dn_a  = dn_q[43] ? 44'(-dn_q) : 44'(dn_q);
  assign dd_a  = dd_q[44] ? 45'(-dd_q) : 45'(dd_q);
  assign q8    = dv_dz ? 8'd0 : (dv_big ? 8'd128 : {1'b0, dv_q});
  assign frac  = dv_neg ? -$signed({1'b0, q8}) : $signed({1'b0, q8});
  assign cbin  = best_tp >> (4'd10 - h_l);
  assign pos   = $signed({1'b0, cbin, 8'd0}) + $signed({{10{frac[8]}}, frac});
  assign dsum  = $signed({pm[35], pm[35:16]}) + $signed({{5{h_off[15]}}, h_off});
  assign depth = dsum[20] ? 16'd0 : ((dsum[19:16] != 4'd0) ? 16'hFFFF : dsum[15:0]);
  // Y > T_DET (T_DET unsigned): Y must be >= 0, then compare magnitudes; conf = min(Y >> CS, 255)
  assign y0s   = best_r[42:15];
  assign valid = !y0s[27] && ({5'd0, y0s[26:0]} > h_tdet);
  assign y0sh  = y0s >> h_cs;                     // only used when Y > 0
  assign conf  = (y0s <= 28'sd0) ? 8'd0 : ((y0sh[27:8] != 20'd0) ? 8'hFF : y0sh[7:0]);

  always_ff @(posedge clk) begin
    if (rst) begin
      st      <= S_IDLE;
      h0_busy <= 1'b0;
      i_act   <= 1'b0;
      n_out   <= '0;
      rf_push <= 1'b0;
    end else begin
      rf_push <= 1'b0;
      // candidate issue engine (shared by the search and final batches)
      if (i_act) begin
        i_k  <= i_k + 3'd1;
        i_ph <= i_ph + i_tp;
        if (i_k == 3'd7) begin
          if (i_left != 6'd0) begin
            i_left <= i_left - 6'd1;
            i_tp   <= i_next;
            i_ph   <= i_next;
            i_next <= i_next + i_stepc;
            n_out  <= n_out + 5'd1 - 5'(r_v);
          end else begin
            i_act <= 1'b0;
            n_out <= n_out + 5'd1 - 5'(r_v);
          end
        end else begin
          n_out <= n_out - 5'(r_v);
        end
      end else begin
        n_out <= n_out - 5'(r_v);
      end
      // results
      if (r_v && !r_role) begin
        if (best_first || (r_acc > best_r)) begin
          best_r  <= r_acc;
          best_tp <= r_tp;
        end
        best_first <= 1'b0;
      end
      if (r_v && r_role) begin
        if (!fin_got) ym1 <= r_acc;
        else          yp1 <= r_acc;
        fin_got <= 1'b1;
      end

      case (st)
        S_IDLE: begin
          if (h0_load) begin
            h0_busy <= 1'b1;
            st      <= S_START;
          end
        end
        S_START: begin
          if (!h_en) begin
            w_q     <= 32'd0;
            st      <= S_PUSH;
          end else begin
            // coarse batch: tp = 0, gp, 2 gp, ... (1024 / gp candidates)
            i_act      <= 1'b1;
            i_k        <= 3'd0;
            i_tp       <= 10'd0;
            i_ph       <= 10'd0;
            i_next     <= gp;
            i_stepc    <= gp;
            i_left     <= (h_l >= 4'd5) ? 6'd31 : 6'd15;   // 1024 / gp - 1
            i_role     <= 1'b0;
            best_first <= 1'b1;
            s_p        <= gp >> 1;
            st         <= S_SRCH;
          end
        end
        S_SRCH: begin
          // a batch is complete when nothing is being issued and every result has arrived
          if (!i_act && n_out == 5'd0 && !r_v && !m1_v && !mr_v && !m2_v) begin
            if (s_p >= unit) begin
              // refinement level: [c, c - s, c + s], results in that order (strict >)
              i_act   <= 1'b1;
              i_k     <= 3'd0;
              i_tp    <= best_tp - s_p;
              i_ph    <= best_tp - s_p;
              i_next  <= best_tp + s_p;
              i_stepc <= 10'd0;
              i_left  <= 6'd1;
              s_p     <= s_p >> 1;
            end else begin
              i_act   <= 1'b1;
              i_k     <= 3'd0;
              i_tp    <= best_tp - unit;
              i_ph    <= best_tp - unit;
              i_next  <= best_tp + unit;
              i_stepc <= 10'd0;
              i_left  <= 6'd1;
              i_role  <= 1'b1;
              fin_got <= 1'b0;
              st      <= S_FINAL;
            end
          end
        end
        S_FINAL: begin
          if (!i_act && n_out == 5'd0 && !r_v && !m1_v && !mr_v && !m2_v) begin
            dn_q <= dn_d;
            dd_q <= dd_d;
            st   <= S_PREP;
          end
        end
        S_PREP: begin
          begin
            // fraction: q = min(|num| div |den|, 128), num = 256 (ym1 - yp1), den = 2 (ym1 - 2 y0 + yp1)
            // big <=> 256 |num/256| >= 128 |den| <=> |ym1 - yp1| >= |ym1 - 2 y0 + yp1|
            dv_dz  <= (dd_q == 45'sd0);
            dv_neg <= (dn_q[43] != dd_q[44]) && (dn_q != 44'sd0);
            dv_big <= ({1'b0, dn_a} >= dd_a);
            dv_r   <= {1'b0, dn_a, 8'd0};                 // 256 |ym1 - yp1|
            dv_d   <= {1'b0, dd_a, 1'b0, 6'd0};           // |den| << 6 = 2 |dd| << 6
            dv_it  <= 3'd7;
            dv_q   <= 7'd0;
            st     <= S_DIV;
          end
        end
        S_DIV: begin
          if (dv_r >= dv_d) begin
            dv_r <= dv_r - dv_d;
            dv_q <= {dv_q[5:0], 1'b1};
          end else begin
            dv_q <= {dv_q[5:0], 1'b0};
          end
          dv_d  <= dv_d >> 1;
          dv_it <= dv_it - 3'd1;
          // y0 is final since S_FINAL: detect / confidence registered here (off the depth path)
          valid_q <= valid;
          conf_q  <= conf;
          if (dv_it == 3'd1) st <= S_POS;
        end
        S_POS: begin
          pos_q <= pos;                             // c * 256 + frac
          st    <= S_MUL;
        end
        S_MUL: begin
          pm <= pos_q * $signed({1'b0, h_mm});      // signed, 36-bit context
          st <= S_DEPTH;
        end
        S_DEPTH: begin
          w_q <= h_ovf ? 32'd0 : {valid_q, 7'd0, conf_q, depth};
          st  <= S_PUSH;
        end
        S_PUSH: begin
          rf_push <= 1'b1;
          h0_busy <= 1'b0;
          st      <= S_IDLE;
        end
        default: st <= S_IDLE;
      endcase
    end
  end

  // ================================================================ result FIFO
  logic rf_en;
  logic rf_out_valid;
  logic [32:0] rf_out;
  always_ff @(posedge clk) begin
    if (st == S_PUSH) rf_en <= h_en;
  end
  dtof_fifo #(.W(33), .LOG2D(RF_LOG2)) u_rf (
    .clk(clk), .rst(rst),
    .in_valid(rf_push), .in_ready(rf_in_ready), .in_data({rf_en, w_q}),
    .out_valid(rf_out_valid), .out_ready(res_ready), .out_data(rf_out)
  );
  assign res_valid = rf_out_valid;
  assign res_en    = rf_out[32];
  assign res_word  = rf_out[31:0];
  assign res_pop   = rf_out_valid && res_ready;

  /* verilator lint_off UNUSEDSIGNAL */
  logic unused_f;
  assign unused_f = ^{rf_in_ready, best_r[14:0], pm[15:0], dsum[20]};   // FIFO ready: checked under SIM_ASSERT
  /* verilator lint_on UNUSEDSIGNAL */

`ifdef SIM_ASSERT
  always @(posedge clk) begin
    if (!rst) begin
      assert (!(rf_push && !rf_in_ready)) else $fatal(1, "fourier_unit: result FIFO overflow");
      assert (!(rec_hold && c_v)) else $fatal(1, "fourier_unit: beat reached the accumulators while a record is held");
      assert (!(h0_load && h0_busy)) else $fatal(1, "fourier_unit: H0 loaded while busy");
      assert (!(in_acc && in_first && !first_ok)) else $fatal(1, "fourier_unit: first beat accepted while blocked");
      assert (inflight <= (RF_LOG2+1)'(RFD)) else $fatal(1, "fourier_unit: in-flight count above the FIFO depth");
    end
  end
`endif
endmodule
