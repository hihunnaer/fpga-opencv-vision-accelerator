//      // verilator_coverage annotation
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
 31380704   input  logic        clk,
 000160   input  logic        rst,
          // snoop of the accepted input beats
 962660   input  logic        in_acc,     // a beat is accepted this cycle
 038448   input  logic        in_first,   // ... and it is the first beat of a pixel
 038316   input  logic        in_last,
 006880   input  logic        in_photon,
 1400137   input  logic [9:0]  in_tdc,
 000132   input  logic [3:0]  in_l,       // the beat's L (constant over a pixel)
 000088   input  logic        in_en,      // FOURIER_EN of the pixel's frame (taken with the last beat)
 000008   input  logic [31:0] in_tdet,
 000062   input  logic [15:0] in_mm,
 000060   input  logic [15:0] in_off,
 000034   input  logic [4:0]  in_cs,
 001208   output logic        first_ok,   // a first beat of a pixel may be accepted (registered state only)
          // results, one per pixel in pixel order
 003114   output logic        res_valid,
 072012   input  logic        res_ready,
 000688   output logic        res_en,
 001072   output logic [31:0] res_word
        );
          localparam int K   = 8;
          localparam int AW  = 24;                       // accumulator width
          localparam int RFD = 1 << RF_LOG2;
          localparam int CW  = 1 + 4 + 32 + 16 + 16 + 5; // cfg record: en, l, tdet, mm, off, cs
        
          // ================================================================ front end
 006880   logic          a_v, a_first, a_last, a_ph;
 336724   logic [9:0]    a_p;
 000008   logic [CW-1:0] a_cfg;
 006880   logic          b_v, b_first, b_last, b_ph;
 000008   logic [CW-1:0] b_cfg;
 006880   logic          c_v, c_first, c_last, c_ph;     // C: ROM data registered (DP16KD clock-to-out 5.6 ns)
 000008   logic [CW-1:0] c_cfg;
 000080   logic [9:0]    pmask;
          assign pmask = 10'h3FF << (4'd10 - in_l);
        
 15690352   always_ff @(posedge clk) begin
 000400     if (rst) begin
 000400       a_v <= 1'b0;
 000400       b_v <= 1'b0;
 000400       c_v <= 1'b0;
 15689952     end else begin
 15689952       a_v <= in_acc;
 15689952       b_v <= a_v;
 15689952       c_v <= b_v;
            end
 5984279     if (in_acc) begin
 5984279       a_first <= in_first;
 5984279       a_last  <= in_last;
 5984279       a_ph    <= in_photon;
 5984279       a_p     <= in_tdc & pmask;
 028346       if (in_last) a_cfg <= {in_en, in_l, in_tdet, in_mm, in_off, in_cs};
            end
 15690352     b_first <= a_first;
 15690352     b_last  <= a_last;
 15690352     b_ph    <= a_ph;
 028346     if (a_v && a_last) b_cfg <= a_cfg;
 15690352     c_first <= b_first;
 15690352     c_last  <= b_last;
 15690352     c_ph    <= b_ph;
 028346     if (b_v && b_last) c_cfg <= b_cfg;
          end
        
          // harmonic phases k*p mod 1024 (shift-adds) and the sine addresses (x - 256 mod 1024)
 336804   logic [10*K-1:0] ph_c, ph_s;
 000080   always_comb begin
 000080     ph_c[0*10 +: 10] = a_p;
 000080     ph_c[1*10 +: 10] = a_p << 1;
 000080     ph_c[2*10 +: 10] = (a_p << 1) + a_p;
 000080     ph_c[3*10 +: 10] = a_p << 2;
 000080     ph_c[4*10 +: 10] = (a_p << 2) + a_p;
 000080     ph_c[5*10 +: 10] = ((a_p << 1) + a_p) << 1;
 000080     ph_c[6*10 +: 10] = (a_p << 3) - a_p;
 000080     ph_c[7*10 +: 10] = a_p << 3;
 000080     for (int k = 0; k < K; k++) ph_s[k*10 +: 10] = ph_c[k*10 +: 10] - 10'd256;
          end
        
 314784   logic [11*K-1:0] q_c, q_s, cq_c, cq_s;
 15690352   always_ff @(posedge clk) begin
 15690352     cq_c <= q_c;
 15690352     cq_s <= q_s;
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
 016090   logic [AW*K-1:0] acc_c, acc_s, accn_c, accn_s;
 000118   logic [13:0]     nph, nphn;
 000080   always_comb begin
 000080     for (int k = 0; k < K; k++) begin
 000640       accn_c[k*AW +: AW] = (c_first ? AW'(0) : acc_c[k*AW +: AW])
 000640                            + (c_ph ? {{(AW-11){cq_c[k*11+10]}}, cq_c[k*11 +: 11]} : AW'(0));
 000640       accn_s[k*AW +: AW] = (c_first ? AW'(0) : acc_s[k*AW +: AW])
 000640                            + (c_ph ? {{(AW-11){cq_s[k*11+10]}}, cq_s[k*11 +: 11]} : AW'(0));
            end
 000080     nphn = c_first ? 14'(c_ph) : ((nph == 14'h3FFF) ? nph : nph + 14'(c_ph));
          end
        
          // ================================================================ record hand-over
 001106   logic          h0_busy, rec_hold;
 001106   logic          mv_direct, mv_hold, h0_load;
 000004   logic [CW-1:0] rec_cfg;
%000000   logic [2:0]    n_pend;
%000000   logic [RF_LOG2:0] inflight;
 059382   logic          res_pop;
        
          assign mv_direct = c_v && c_last && !h0_busy;
          assign mv_hold   = rec_hold && !h0_busy;
          assign h0_load   = mv_direct || mv_hold;
          assign n_pend    = 3'(a_v && a_last) + 3'(b_v && b_last) + 3'(c_v && c_last) + 3'(rec_hold);
          assign first_ok  = ((n_pend == 3'd0) || (n_pend == 3'd1 && !h0_busy))
                             && (inflight != (RF_LOG2+1)'(RFD));
        
 15690352   always_ff @(posedge clk) begin
 5984279     if (c_v) begin
 5984279       acc_c <= accn_c;
 5984279       acc_s <= accn_s;
 5984279       nph   <= nphn;
            end
 000553     if (c_v && c_last && h0_busy) rec_cfg <= c_cfg;
 000400     if (rst) begin
 000400       rec_hold <= 1'b0;
 000400       inflight <= '0;
 15689952     end else begin
 000553       if (c_v && c_last && h0_busy) rec_hold <= 1'b1;
 000553       else if (mv_hold)             rec_hold <= 1'b0;
 15689952       inflight <= inflight + (RF_LOG2+1)'(in_acc && in_first) - (RF_LOG2+1)'(res_pop);
            end
          end
        
          // ================================================================ H0 and decoder
 003310   logic [AW*K-1:0] h_c, h_s;
 000088   logic            h_ovf, h_en;
 000132   logic [3:0]      h_l;
 000008   logic [31:0]     h_tdet;
 000060   logic [15:0]     h_mm, h_off;
 000034   logic [4:0]      h_cs;
        
 15690352   always_ff @(posedge clk) begin
 028346     if (h0_load) begin
 028346       h_c   <= mv_direct ? accn_c : acc_c;
 028346       h_s   <= mv_direct ? accn_s : acc_s;
 028346       h_ovf <= (mv_direct ? nphn : nph) > 14'd8192;
 028346       {h_en, h_l, h_tdet, h_mm, h_off, h_cs} <= mv_direct ? c_cfg : rec_cfg;
            end
          end
        
          localparam logic [3:0] S_IDLE = 4'd0, S_START = 4'd1, S_SRCH = 4'd2, S_FINAL = 4'd3, S_DIV = 4'd4,
                                 S_POS = 4'd5, S_MUL = 4'd6, S_DEPTH = 4'd7, S_PUSH = 4'd8, S_PREP = 4'd9;
 016576   logic [3:0] st;
        
          // ---- candidate issue
%000000   logic [9:0]  unit, gp;           // one bin / coarse step, in phase units
 015475   logic [9:0]  i_tp, i_ph;         // candidate being issued, its current harmonic phase
 709200   logic [2:0]  i_k;                // harmonic index - 1
 111112   logic        i_act;              // issuing a candidate
%000000   logic [5:0]  i_left;             // candidates still to issue in the batch (after the current one)
 016556   logic        i_role;             // 0: search candidate, 1: final neighbour
 015475   logic [9:0]  i_next;             // next candidate of the batch
%000000   logic [9:0]  i_stepc;            // step between the batch's candidates
%000000   logic [4:0]  n_out;              // candidates issued whose result has not arrived
          assign unit = 10'd1 << (4'd10 - h_l);
          assign gp   = (h_l >= 4'd5) ? 10'd32 : unit;   // max(32, unit) phase units = max(B >> 5, 1) bins
        
          // ---- datapath pipeline: M1 (ROM data), MR (ROM data registered: DP16KD clock-to-out is 5.6 ns),
          //      M2 (products), M3 (accumulate)
 016556   logic               m1_v, m1_kf, m1_kl, m1_role;
 015475   logic [9:0]         m1_tp;
 1232681   logic signed [AW-1:0] m1_c, m1_s;
 016556   logic               mr_v, mr_kf, mr_kl, mr_role;
 015475   logic [9:0]         mr_tp;
 1232681   logic signed [AW-1:0] mr_c, mr_s;
 1356890   logic signed [15:0] mr_qc, mr_qs;
 016556   logic               m2_v, m2_kf, m2_kl, m2_role;
 015475   logic [9:0]         m2_tp;
 1188942   logic signed [39:0] m2_pc, m2_ps;     // s24 x s16
 016556   logic               r_v, r_role;
 015475   logic [9:0]         r_tp;
 422750   logic signed [42:0] r_acc;            // |R| < 16 * 2^23 * 32767 < 2^42
 1356890   logic signed [15:0] d_qc, d_qs;       // decoder table TRIG_D (s16)
 1232681   logic [AW-1:0]      sel_c, sel_s;
 000080   always_comb begin   // explicit 8:1 muxes (a variable part-select can infer arithmetic, B10)
 000080     case (i_k)
 13208232       3'd0: begin sel_c = h_c[0*AW +: AW]; sel_s = h_s[0*AW +: AW]; end
 354600       3'd1: begin sel_c = h_c[1*AW +: AW]; sel_s = h_s[1*AW +: AW]; end
 354600       3'd2: begin sel_c = h_c[2*AW +: AW]; sel_s = h_s[2*AW +: AW]; end
 354600       3'd3: begin sel_c = h_c[3*AW +: AW]; sel_s = h_s[3*AW +: AW]; end
 354600       3'd4: begin sel_c = h_c[4*AW +: AW]; sel_s = h_s[4*AW +: AW]; end
 354600       3'd5: begin sel_c = h_c[5*AW +: AW]; sel_s = h_s[5*AW +: AW]; end
 354600       3'd6: begin sel_c = h_c[6*AW +: AW]; sel_s = h_s[6*AW +: AW]; end
 354600       default: begin sel_c = h_c[7*AW +: AW]; sel_s = h_s[7*AW +: AW]; end
            endcase
          end
        
          fourier_drom u_drom (.clk(clk), .en(1'b1), .addr_a(i_ph), .addr_b(i_ph - 10'd256), .q_a(d_qc), .q_b(d_qs));
        
 15690352   always_ff @(posedge clk) begin
 000400     if (rst) begin
 000400       m1_v <= 1'b0;
 000400       mr_v <= 1'b0;
 000400       m2_v <= 1'b0;
 000400       r_v  <= 1'b0;
 15689952     end else begin
 15689952       m1_v <= i_act;
 15689952       mr_v <= m1_v;
 15689952       m2_v <= mr_v;
 15689952       r_v  <= m2_v && m2_kl;
            end
 15690352     m1_kf   <= (i_k == 3'd0);
 15690352     m1_kl   <= (i_k == 3'd7);
 15690352     m1_role <= i_role;
 15690352     m1_tp   <= i_tp;
 15690352     m1_c    <= sel_c;
 15690352     m1_s    <= sel_s;
 15690352     mr_kf   <= m1_kf;
 15690352     mr_kl   <= m1_kl;
 15690352     mr_role <= m1_role;
 15690352     mr_tp   <= m1_tp;
 15690352     mr_c    <= m1_c;
 15690352     mr_s    <= m1_s;
 15690352     mr_qc   <= d_qc;
 15690352     mr_qs   <= d_qs;
 15690352     m2_kf   <= mr_kf;
 15690352     m2_kl   <= mr_kl;
 15690352     m2_role <= mr_role;
 15690352     m2_tp   <= mr_tp;
 15690352     m2_pc   <= mr_c * mr_qc;         // signed, 35-bit context
 15690352     m2_ps   <= mr_s * mr_qs;
 2836800     if (m2_v) begin
 2836800       r_acc  <= (m2_kf ? 43'sd0 : r_acc) + $signed({{3{m2_pc[39]}}, m2_pc}) + $signed({{3{m2_ps[39]}}, m2_ps});
 2836800       r_role <= m2_role;
 2836800       r_tp   <= m2_tp;
            end
          end
        
          // ---- search state
 016576   logic               best_first;   // next search result is the first of the coarse batch
 004424   logic [9:0]         best_tp;
 000118   logic signed [42:0] best_r, ym1, yp1;
%000000   logic [9:0]         s_p;          // refinement step (phase units)
 016556   logic               fin_got;      // first final neighbour (c - 1) received
        
          // ---- divider / depth
 008010   logic signed [43:0] dn_d;          // ym1 - yp1          (|.| < 2^43)
 008201   logic signed [44:0] dd_d;          // ym1 - 2 y0 + yp1   (|.| < 2^44)
 003935   logic signed [43:0] dn_q;          // registered (S_FINAL -> S_PREP)
 000230   logic signed [44:0] dd_q;
 004025   logic [43:0]        dn_a;
 004064   logic [44:0]        dd_a;
 004066   logic [9:0]         cbin;
 028393   logic [52:0]        dv_r, dv_d;    // 256 |ym1 - yp1| < 2^51; 2 |dd| << 6 < 2^51
 007986   logic [6:0]         dv_q;
 016576   logic [2:0]         dv_it;
 000214   logic               dv_big, dv_dz, dv_neg;
 000002   logic [7:0]         q8;
 007675   logic signed [8:0]  frac;
 000012   logic signed [18:0] pos, pos_q;
 000012   logic signed [35:0] pm;
 000644   logic               valid_q;
 000967   logic [7:0]         conf_q;
 000066   logic signed [20:0] dsum;
 000866   logic [15:0]        depth;
 004776   logic               valid;
 002811   logic [7:0]         conf;
 010746   logic signed [27:0] y0s;           // Y = y0 >>> 15 (detection statistic, |Y| < 2^27)
 000028   logic [27:0]        y0sh;
 000712   logic [31:0]        w_q;
 000080   logic               rf_in_ready, rf_push;
        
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
        
 15690352   always_ff @(posedge clk) begin
 000400     if (rst) begin
 000400       st      <= S_IDLE;
 000400       h0_busy <= 1'b0;
 000400       i_act   <= 1'b0;
 000400       n_out   <= '0;
 000400       rf_push <= 1'b0;
 15689952     end else begin
 15689952       rf_push <= 1'b0;
              // candidate issue engine (shared by the search and final batches)
 2836800       if (i_act) begin
 2836800         i_k  <= i_k + 3'd1;
 2836800         i_ph <= i_ph + i_tp;
 354600         if (i_k == 3'd7) begin
 055556           if (i_left != 6'd0) begin
 299044             i_left <= i_left - 6'd1;
 299044             i_tp   <= i_next;
 299044             i_ph   <= i_next;
 299044             i_next <= i_next + i_stepc;
 299044             n_out  <= n_out + 5'd1 - 5'(r_v);
 055556           end else begin
 055556             i_act <= 1'b0;
 055556             n_out <= n_out + 5'd1 - 5'(r_v);
                  end
 2482200         end else begin
 2482200           n_out <= n_out - 5'(r_v);
                end
 12853152       end else begin
 12853152         n_out <= n_out - 5'(r_v);
              end
              // results
 338024       if (r_v && !r_role) begin
 054169         if (best_first || (r_acc > best_r)) begin
 054169           best_r  <= r_acc;
 054169           best_tp <= r_tp;
                end
 338024         best_first <= 1'b0;
              end
 016576       if (r_v && r_role) begin
 008288         if (!fin_got) ym1 <= r_acc;
 008288         else          yp1 <= r_acc;
 016576         fin_got <= 1'b1;
              end
        
 15689952       case (st)
 12427512         S_IDLE: begin
 028346           if (h0_load) begin
 028346             h0_busy <= 1'b1;
 028346             st      <= S_START;
                  end
                end
 028346         S_START: begin
 008288           if (!h_en) begin
 020058             w_q     <= 32'd0;
 020058             st      <= S_PUSH;
 008288           end else begin
                    // coarse batch: tp = 0, gp, 2 gp, ... (1024 / gp candidates)
 008288             i_act      <= 1'b1;
 008288             i_k        <= 3'd0;
 008288             i_tp       <= 10'd0;
 008288             i_ph       <= 10'd0;
 008288             i_next     <= gp;
 008288             i_stepc    <= gp;
 008288             i_left     <= (h_l >= 4'd5) ? 6'd31 : 6'd15;   // 1024 / gp - 1
 008288             i_role     <= 1'b0;
 008288             best_first <= 1'b1;
 008288             s_p        <= gp >> 1;
 008288             st         <= S_SRCH;
                  end
                end
 2940532         S_SRCH: begin
                  // a batch is complete when nothing is being issued and every result has arrived
 047268           if (!i_act && n_out == 5'd0 && !r_v && !m1_v && !mr_v && !m2_v) begin
 008288             if (s_p >= unit) begin
                      // refinement level: [c, c - s, c + s], results in that order (strict >)
 038980               i_act   <= 1'b1;
 038980               i_k     <= 3'd0;
 038980               i_tp    <= best_tp - s_p;
 038980               i_ph    <= best_tp - s_p;
 038980               i_next  <= best_tp + s_p;
 038980               i_stepc <= 10'd0;
 038980               i_left  <= 6'd1;
 038980               s_p     <= s_p >> 1;
 008288             end else begin
 008288               i_act   <= 1'b1;
 008288               i_k     <= 3'd0;
 008288               i_tp    <= best_tp - unit;
 008288               i_ph    <= best_tp - unit;
 008288               i_next  <= best_tp + unit;
 008288               i_stepc <= 10'd0;
 008288               i_left  <= 6'd1;
 008288               i_role  <= 1'b1;
 008288               fin_got <= 1'b0;
 008288               st      <= S_FINAL;
                    end
                  end
                end
 174048         S_FINAL: begin
 008288           if (!i_act && n_out == 5'd0 && !r_v && !m1_v && !mr_v && !m2_v) begin
 008288             dn_q <= dn_d;
 008288             dd_q <= dd_d;
 008288             st   <= S_PREP;
                  end
                end
 008288         S_PREP: begin
 008288           begin
                    // fraction: q = min(|num| div |den|, 128), num = 256 (ym1 - yp1), den = 2 (ym1 - 2 y0 + yp1)
                    // big <=> 256 |num/256| >= 128 |den| <=> |ym1 - yp1| >= |ym1 - 2 y0 + yp1|
 008288             dv_dz  <= (dd_q == 45'sd0);
 008288             dv_neg <= (dn_q[43] != dd_q[44]) && (dn_q != 44'sd0);
 008288             dv_big <= ({1'b0, dn_a} >= dd_a);
 008288             dv_r   <= {1'b0, dn_a, 8'd0};                 // 256 |ym1 - yp1|
 008288             dv_d   <= {1'b0, dd_a, 1'b0, 6'd0};           // |den| << 6 = 2 |dd| << 6
 008288             dv_it  <= 3'd7;
 008288             dv_q   <= 7'd0;
 008288             st     <= S_DIV;
                  end
                end
 058016         S_DIV: begin
 028868           if (dv_r >= dv_d) begin
 028868             dv_r <= dv_r - dv_d;
 028868             dv_q <= {dv_q[5:0], 1'b1};
 029148           end else begin
 029148             dv_q <= {dv_q[5:0], 1'b0};
                  end
 058016           dv_d  <= dv_d >> 1;
 058016           dv_it <= dv_it - 3'd1;
                  // y0 is final since S_FINAL: detect / confidence registered here (off the depth path)
 058016           valid_q <= valid;
 058016           conf_q  <= conf;
 008288           if (dv_it == 3'd1) st <= S_POS;
                end
 008288         S_POS: begin
 008288           pos_q <= pos;                             // c * 256 + frac
 008288           st    <= S_MUL;
                end
 008288         S_MUL: begin
 008288           pm <= pos_q * $signed({1'b0, h_mm});      // signed, 36-bit context
 008288           st <= S_DEPTH;
                end
 008288         S_DEPTH: begin
 008288           w_q <= h_ovf ? 32'd0 : {valid_q, 7'd0, conf_q, depth};
 008288           st  <= S_PUSH;
                end
 028346         S_PUSH: begin
 028346           rf_push <= 1'b1;
 028346           h0_busy <= 1'b0;
 028346           st      <= S_IDLE;
                end
%000000         default: st <= S_IDLE;
              endcase
            end
          end
        
          // ================================================================ result FIFO
 000088   logic rf_en;
 003114   logic rf_out_valid;
 000688   logic [32:0] rf_out;
 15690352   always_ff @(posedge clk) begin
 028346     if (st == S_PUSH) rf_en <= h_en;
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
 031296   logic unused_f;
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
        
