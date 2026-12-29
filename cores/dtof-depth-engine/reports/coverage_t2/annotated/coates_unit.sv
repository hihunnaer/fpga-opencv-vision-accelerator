//      // verilator_coverage annotation
        // coates_unit — optional Coates pile-up correction of the histogram scan stream (docs/spec.md §4.2a).
        //
        // Sits between the hist_unit scan stream and peak_unit. Per pixel (N = SHOTS, h_i = scanned bin):
        //   D_0 = N, D_{i+1} = max(D_i - h_i, 0)
        //   lam_i = LNQ(D_i) - LNQ(D_{i+1})                     (u20, Q4.16; LNQ: coates_ln_rom / golden)
        //   C_i   = min((N * lam_i + 2^15) >> 16, 65535)          (u16, replaces h_i downstream)
        // When Coates is disabled for the pixel (CTRL.bit0 = 0 in that frame) the output is h_i unchanged.
        //
        // One LNQ evaluation per event: LNQ(D_i) is evaluated when bin i is accepted (D_0 = N at the first
        // beat), so lam_i is complete one event later. The output stream is therefore the input stream
        // shifted by one event: bin i leaves with the event of bin i+1, and bin B-1 with a "slot" event that
        // is injected in the cycle after the last beat (the only cycle in which in_ready is low for a
        // reason of this unit; peak_unit refuses a new scan for 3 cycles after a last beat anyway).
        // Pipeline: stall-together, en = !out_valid || out_ready; 10 register stages
        //   S1 event (x = D_i, raw h_{i-1}) | S2 msb/normalize | S3 ROM {T,DT}[k] | S3R ROM data register |
        //   S4 interp rows, E[e]+T | S4B interp sum | S5 LNQ | S6 lam = LNQ_prev - LNQ |
        //   S7 N*lam (16x16 DSP + 16x4 shift-add) | S8 round, sat, mux
        // Interface contract (relied on by the RTL, checked by SIM_ASSERT / the standalone test):
        //   * in_*: valid/ready stream; a scan is >= 16 beats (B >= 16 > pipeline depth + 2), in_first on
        //     its first beat and in_last on its last, never both on one beat; in_valid may drop at any time
        //     (also between bins), in_data/in_first/in_last are only sampled on an accepted beat.
        //   * in_en / in_n are sampled only with the accepted first beat of a scan (other beats: don't care).
        //   * out_*: valid/ready; out_ready is free; while out_valid && !out_ready every output and the whole
        //     pipeline hold (stall-together). in_ready is combinational in out_ready (en) and low in the slot
        //     cycle after each last beat.
        //   * one output scan per input scan, same length, same order; out_first / out_last on its first /
        //     last beat; the first output beat of a scan leaves while that scan's input is still running.
        // The per-pixel side band (sc_pc, sc_cfg, sc_l) is not delayed: hist_unit holds it for the whole
        // scan, and the first output beat of a pixel leaves while its input scan is still running (B >= 16
        // > pipeline depth + 1; checked under SIM_ASSERT).
        module coates_unit (
 34771492   input  logic        clk,
 000162   input  logic        rst,
 059892   input  logic        in_valid,
 170101   output logic        in_ready,
 000036   input  logic [15:0] in_data,
 059892   input  logic        in_first,
 059892   input  logic        in_last,
 000082   input  logic        in_en,      // Coates enable of this pixel (valid with the first beat)
 000024   input  logic [15:0] in_n,       // N (valid with the first beat)
 059892   output logic        out_valid,
 110209   input  logic        out_ready,
 000220   output logic [15:0] out_data,
 059892   output logic        out_first,
 059892   output logic        out_last
        );
 110209   logic en;
          assign en = !out_valid || out_ready;
        
          // ================================================================ S0: event generation
 059892   logic        slot_pend, ofirst_pend;
 000024   logic [15:0] dn_q, hp_q, n_in_q;
 000082   logic        en_in_q;
 059892   logic        acc, slot, ev, tfirst;
 000040   logic [15:0] x_e;
 004646   logic [16:0] dsub;
          assign in_ready = en && !slot_pend;
          assign acc      = in_valid && in_ready;
          assign slot     = en && slot_pend;
          assign ev       = acc || slot;
          assign tfirst   = acc && in_first;
          // D_i; selected without en (= out_ready) in the path: equals `tfirst ? in_n : dn_q` whenever the
          // value is used (an event), since a first beat is accepted iff it is offered and no slot is pending
          assign x_e      = (in_valid && in_first && !slot_pend) ? in_n : dn_q;
          assign dsub     = {1'b0, x_e} - {1'b0, in_data};               // D_i - h_i
        
          // S1
 059892   logic        s1_v, s1_p, s1_f, s1_l, s1_t;   // valid, produces output, out first, out last, first tag
 000036   logic [15:0] s1_x, s1_h;
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) begin
 000405       slot_pend   <= 1'b0;
 000405       ofirst_pend <= 1'b0;
 000405       s1_v        <= 1'b0;
 136955     end else if (en) begin
 029946       if (acc && in_last)  slot_pend <= 1'b1;
 029946       else if (slot)       slot_pend <= 1'b0;
 6238792       if (ev) ofirst_pend <= tfirst;
 17248386       s1_v <= ev;
            end
 136955     if (en) begin
 17248791       s1_p <= ev && !tfirst;
 17248791       s1_f <= ofirst_pend;
 17248791       s1_l <= slot;
 17248791       s1_t <= tfirst;
 17248791       s1_x <= x_e;
 17248791       s1_h <= hp_q;
 6269143       if (acc) begin
 10979648         dn_q <= dsub[16] ? 16'd0 : dsub[15:0];                   // D_{i+1}, saturated at 0
 10979648         hp_q <= in_data;
              end
 029946       if (tfirst) begin
 029946         n_in_q  <= in_n;
 029946         en_in_q <= in_en;
              end
            end
          end
        
          // ================================================================ S2: e = msb(x), f = mantissa
 000824   logic [3:0]  e_c;
 000622   logic [15:0] xs_c;
 000081   always_comb begin
 000081     e_c = 4'd0;
 000081     for (int b = 1; b < 16; b++) if (s1_x[b]) e_c = 4'(b);
 000081     xs_c = s1_x << (4'd15 - e_c);
          end
 000812   logic        s2_v, s2_p, s2_f, s2_l, s2_t, s2_z;
 000824   logic [3:0]  s2_e;
 000622   logic [14:0] s2_m;
 000036   logic [15:0] s2_h;
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) s2_v <= 1'b0;
 136955     else if (en) s2_v <= s1_v;
 136955     if (en) begin
 17248791       {s2_p, s2_f, s2_l, s2_t} <= {s1_p, s1_f, s1_l, s1_t};
 17248791       s2_z <= (s1_x == 16'd0);
 17248791       s2_e <= e_c;
 17248791       s2_m <= xs_c[14:0];
 17248791       s2_h <= s1_h;
            end
          end
        
          // ================================================================ S3: LUT read (block RAM)
 001284   logic [24:0] rom_q;
 000144   logic [19:0] e_tab;
 000812   logic        s3_v, s3_p, s3_f, s3_l, s3_t, s3_z;
 000824   logic [3:0]  s3_e;
 000622   logic [6:0]  s3_r;
 000036   logic [15:0] s3_h;
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) s3_v <= 1'b0;
 136955     else if (en) s3_v <= s2_v;
 136955     if (en) begin
 17248791       {s3_p, s3_f, s3_l, s3_t, s3_z} <= {s2_p, s2_f, s2_l, s2_t, s2_z};
 17248791       s3_e <= s2_e;
 17248791       s3_r <= s2_m[6:0];
 17248791       s3_h <= s2_h;
            end
          end
        
          // ================================================================ S3R: ROM output register
          // (ECP5 DP16KD / iCE40 SB_RAM40_4K have a slow unregistered read data path: ~5.6 ns on ECP5)
 000812   logic        s3r_v, s3r_p, s3r_f, s3r_l, s3r_t, s3r_z;
 000824   logic [3:0]  s3r_e;
 000622   logic [6:0]  s3r_r;
 000036   logic [15:0] s3r_h, s3r_tk;
 001284   logic [8:0]  s3r_dt;
          coates_ln_rom u_rom (.clk(clk), .en(en), .addr(s2_m[14:7]), .q(rom_q), .e(s3r_e), .e_tab(e_tab));
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) s3r_v <= 1'b0;
 136955     else if (en) s3r_v <= s3_v;
 136955     if (en) begin
 17248791       {s3r_p, s3r_f, s3r_l, s3r_t, s3r_z} <= {s3_p, s3_f, s3_l, s3_t, s3_z};
 17248791       s3r_e  <= s3_e;
 17248791       s3r_r  <= s3_r;
 17248791       s3r_h  <= s3_h;
 17248791       s3r_tk <= rom_q[15:0];
 17248791       s3r_dt <= rom_q[24:16];
            end
          end
        
          // ================================================================ S4: interpolation rows
          // ip = (DT * r + 64) >> 7 as a shift-add (keeps it out of the DSP blocks); DT <= 256, r <= 127.
          // S4: four partial sums of at most two rows each (+64 rounding in the last); S4B: their sum.
 000216   logic [63:0] q_c;                 // 4 x 16 bit (flat: Yosys 0.33 has no multi-dim packed arrays)
 000081   always_comb begin
 000081     q_c[15:0]  = (s3r_r[0] ? 16'(s3r_dt)        : 16'd0) + (s3r_r[1] ? (16'(s3r_dt) << 1) : 16'd0);
 000081     q_c[31:16] = (s3r_r[2] ? (16'(s3r_dt) << 2) : 16'd0) + (s3r_r[3] ? (16'(s3r_dt) << 3) : 16'd0);
 000081     q_c[47:32] = (s3r_r[4] ? (16'(s3r_dt) << 4) : 16'd0) + (s3r_r[5] ? (16'(s3r_dt) << 5) : 16'd0);
 000081     q_c[63:48] = (s3r_r[6] ? (16'(s3r_dt) << 6) : 16'd0) + 16'd64;
          end
 000812   logic        s4_v, s4_p, s4_f, s4_l, s4_t, s4_z;
 000104   logic [19:0] s4_base;
 000216   logic [63:0] s4_q;
 000036   logic [15:0] s4_h;
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) s4_v <= 1'b0;
 136955     else if (en) s4_v <= s3r_v;
 136955     if (en) begin
 17248791       {s4_p, s4_f, s4_l, s4_t, s4_z} <= {s3r_p, s3r_f, s3r_l, s3r_t, s3r_z};
 17248791       s4_base <= e_tab + {4'd0, s3r_tk};
 17248791       s4_q    <= q_c;
 17248791       s4_h    <= s3r_h;
            end
          end
        
          // ================================================================ S4B: interpolation sum
 000812   logic        s4b_v, s4b_p, s4b_f, s4b_l, s4b_t, s4b_z;
 000104   logic [19:0] s4b_base;
 001254   logic [15:0] ipp;
%000000   logic [8:0]  s4b_ip;
 000036   logic [15:0] s4b_h;
          assign ipp = (s4_q[15:0] + s4_q[31:16]) + (s4_q[47:32] + s4_q[63:48]);
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) s4b_v <= 1'b0;
 136955     else if (en) s4b_v <= s4_v;
 136955     if (en) begin
 17248791       {s4b_p, s4b_f, s4b_l, s4b_t, s4b_z} <= {s4_p, s4_f, s4_l, s4_t, s4_z};
 17248791       s4b_base <= s4_base;
 17248791       s4b_ip   <= ipp[15:7];
 17248791       s4b_h    <= s4_h;
            end
          end
        
          // ================================================================ S5: LNQ(x)
 059892   logic        s5_v, s5_p, s5_f, s5_l, s5_t;
 000104   logic [19:0] s5_ln;
 000036   logic [15:0] s5_h;
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) s5_v <= 1'b0;
 136955     else if (en) s5_v <= s4b_v;
 136955     if (en) begin
 17248791       {s5_p, s5_f, s5_l, s5_t} <= {s4b_p, s4b_f, s4b_l, s4b_t};
 17248791       s5_ln <= s4b_z ? 20'd0 : s4b_base + {11'd0, s4b_ip};
 17248791       s5_h  <= s4b_h;
            end
          end
        
          // ================================================================ S6: lam = LNQ(D_i) - LNQ(D_{i+1})
          // N / enable of the pixel are taken over when its first-tag event moves S5 -> S6: the S7 product of
          // the event then in S6 (previous pixel) still uses the old value at that edge.
 000082   logic        s6_v, s6_f, s6_l, md_m;
 000104   logic [19:0] lprev, s6_lam;
 000024   logic [15:0] s6_h, n_m;
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) s6_v <= 1'b0;
 136955     else if (en) s6_v <= s5_v && s5_p;
 136955     if (en) begin
 17248791       s6_f   <= s5_f;
 17248791       s6_l   <= s5_l;
 17248791       s6_lam <= lprev - s5_ln;
 17248791       s6_h   <= s5_h;
 6239197       if (s5_v) lprev <= s5_ln;
 029946       if (s5_v && s5_t) begin
 029946         n_m  <= n_in_q;
 029946         md_m <= en_in_q;
              end
            end
          end
        
          // ================================================================ S7: N * lam (16 x 20)
 000082   logic        s7_v, s7_f, s7_l, s7_md;
 000032   logic [31:0] s7_plo;
 000020   logic [19:0] s7_phi, phi_c;
 000036   logic [15:0] s7_h;
 000081   always_comb begin                  // adder tree (ECP5 critical path)
 000081     phi_c = ((s6_lam[16] ? 20'(n_m)        : 20'd0) + (s6_lam[17] ? (20'(n_m) << 1) : 20'd0))
 000081           + ((s6_lam[18] ? (20'(n_m) << 2) : 20'd0) + (s6_lam[19] ? (20'(n_m) << 3) : 20'd0));
          end
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) s7_v <= 1'b0;
 136955     else if (en) s7_v <= s6_v;
 136955     if (en) begin
 17248791       s7_f   <= s6_f;
 17248791       s7_l   <= s6_l;
 17248791       s7_md  <= md_m;
 17248791       s7_plo <= n_m * s6_lam[15:0];
 17248791       s7_phi <= phi_c;
 17248791       s7_h   <= s6_h;
            end
          end
        
          // ================================================================ S8: round, saturate, select
 101086   logic [36:0] sum_c;
 000248   logic [15:0] c_c;
          assign sum_c = {5'd0, s7_plo} + {1'b0, s7_phi, 16'd0} + 37'd32768;
          assign c_c   = (sum_c[36:32] != 5'd0) ? 16'hFFFF : sum_c[31:16];
 17385746   always_ff @(posedge clk) begin
 000405     if (rst) out_valid <= 1'b0;
 136955     else if (en) out_valid <= s7_v;
 136955     if (en) begin
 17248791       out_first <= s7_f;
 17248791       out_last  <= s7_l;
 17248791       out_data  <= s7_md ? c_c : s7_h;
            end
          end
        
        `ifdef COATES_FV_AUX
          // Formal-only shadow state (formal/dtof_streams.sby defines COATES_FV_AUX; never synthesized):
          // event sequence number {pixel toggle, index} per stage (index 0 = first-tag event, i = bin i-1,
          // B = slot event), beats of the current input pixel, and input/output pixel toggles. The FINV
          // invariants in formal/dtof_streams_fv.sv tie the real tags (p/f/l/t, valid bits, slot_pend,
          // ofirst_pend) to these, which makes the framing proof inductive through the stall-together pipe.
          (* keep *) logic [11:0] fv_s1, fv_s2, fv_s3, fv_s3r, fv_s4, fv_s4b, fv_s5, fv_s6, fv_s7, fv_out;
          (* keep *) logic [10:0] fv_in_cnt;
          (* keep *) logic        fv_in_tog, fv_out_tog;
          always_ff @(posedge clk) begin
            if (rst) begin
              fv_in_cnt  <= '0;
              fv_in_tog  <= 1'b0;
              fv_out_tog <= 1'b0;
            end else begin
              if (acc) begin
                fv_in_cnt <= tfirst ? 11'd1 : fv_in_cnt + 11'd1;
                if (tfirst) fv_in_tog <= !fv_in_tog;
              end
              if (out_valid && out_ready && out_first) fv_out_tog <= !fv_out_tog;
            end
            if (en) begin
              fv_s1  <= tfirst ? {!fv_in_tog, 11'd0} : {fv_in_tog, fv_in_cnt};
              fv_s2  <= fv_s1;  fv_s3  <= fv_s2;  fv_s3r <= fv_s3; fv_s4 <= fv_s3r; fv_s4b <= fv_s4;
              fv_s5  <= fv_s4b; fv_s6  <= fv_s5;  fv_s7  <= fv_s6;  fv_out <= fv_s7;
            end
          end
        `endif
        
        `ifdef SIM_ASSERT
          // input side of the current output pixel: set by the first input beat, cleared by the last
          logic in_busy;
          always_ff @(posedge clk) begin
            if (rst) in_busy <= 1'b0;
            else if (acc) in_busy <= !in_last;
          end
          always @(posedge clk) begin
            if (!rst) begin
              assert (!(acc && in_first && in_last)) else $fatal(1, "coates_unit: one-beat scan");
              assert (!(acc && in_first && in_busy)) else $fatal(1, "coates_unit: first beat inside a scan");
              assert (!(en && s5_v && s5_p && (s5_ln > lprev))) else $fatal(1, "coates_unit: lam < 0");
              // side band still held by hist_unit when the first output beat of a pixel leaves
              assert (!(out_valid && out_ready && out_first && !in_busy)) else
                $fatal(1, "coates_unit: first output beat after the input scan ended");
            end
          end
        `endif
        
          /* verilator lint_off UNUSEDSIGNAL */
 314946   logic unused_ok;
          assign unused_ok = ^{ipp[6:0], xs_c[15], sum_c[15:0]};
          /* verilator lint_on UNUSEDSIGNAL */
        endmodule
        
