// h264_cavlc_blk -- CAVLC residual block encoder (H.264 7.3.5.3.2 / 9.2).
//
// Bit-exact with golden `cavlc_block()`: emits the same bit sequence as a
// stream of right-aligned codewords (code_len 1..32, MSB first).
//
// Codeword grouping (one codeword per cycle when code_ready is held high):
//   TOKEN : coeff_token followed by the TrailingOnes sign flags (<= 16+3 bits)
//   LEVEL : one codeword per non-T1 level = level_prefix + level_suffix (<= 28 bits)
//   TZ    : total_zeros (only when TotalCoeff < max_num)
//   RUN   : one run_before per coefficient while zerosLeft > 0 (the lowest
//           coefficient's run is never coded)
//
// Timing: the inputs are registered at `start`; the block analysis
// (TotalCoeff, TrailingOnes, their signs, total_zeros, the level-pass mask)
// then runs over two pipelined cycles (S_ANA1: nonzero map, popcount, highest
// coefficient; S_ANA2: 2nd highest; S_ANA2B: 3rd highest, T1, signs) so no cycle contains the
// three chained priority encoders. start -> first code_valid = 6 cycles (S_ANA3 prefetches
// the first level coefficient so the level coder only sees a register), then 1 codeword
// per cycle, except run_before codewords which take 2 (S_RUNP prepares each one).
//
// Coefficients are walked from high to low frequency with one shared 16-bit
// priority encoder over a "remaining" mask (mask_r): datapath = one 16:1 x
// 13-bit lane mux + the level coder + small case-ROMs (h264_cavlc_tables.svh).
module h264_cavlc_blk (
  input  logic         clk,
  input  logic         rst_n,
  input  logic         start,
  input  logic [255:0] coefs,      // 16 x signed16, scan order, lane k at [16k +: 16];
                                   // contract: |coef| <= 2063 (only 13 bits per lane are used)
  input  logic [4:0]   max_num,    // 4, 15 or 16
  input  logic [5:0]   nc,         // signed: -1 = chroma DC, else 0..16
  output logic         code_valid,
  input  logic         code_ready,
  output logic [5:0]   code_len,
  output logic [31:0]  code_bits,
  output logic         busy,
  output logic         done,
  output logic [4:0]   total_coeff
);

  `include "h264_cavlc_tables.svh"

  // index of the highest set bit (0 if none)
  function automatic [3:0] prio16(input [15:0] m);
    begin
      prio16 = 4'd0;
      for (int i = 0; i < 16; i++)
        if (m[i]) prio16 = 4'(i);
    end
  endfunction

  localparam logic [3:0] S_IDLE  = 4'd0;
  localparam logic [3:0] S_TOKEN = 4'd1;
  localparam logic [3:0] S_LEVEL = 4'd2;
  localparam logic [3:0] S_TZ    = 4'd3;
  localparam logic [3:0] S_RUN   = 4'd4;
  localparam logic [3:0] S_ANA1  = 4'd5;
  localparam logic [3:0] S_ANA2  = 4'd6;
  localparam logic [3:0] S_ANA3  = 4'd7;
  localparam logic [3:0] S_ANA2B = 4'd8;   // 2nd analysis cycle (3rd-highest coefficient)
  localparam logic [3:0] S_RUNP  = 4'd9;   // run_before preparation (timing)

  // ---------------------------------------------------------------- state
  logic [3:0]   state;
  logic [207:0] coef_r;     // 16 x 13-bit two's complement (|coef| <= 2063 fits)
  logic [15:0]  nz_r;       // nonzero & lane < max_num
  logic [15:0]  mask_r;     // remaining coefficients of the current pass
  logic         cdc_r;      // nC == -1
  logic [1:0]   tab_r;      // nC class 0..3
  logic         tclt_r;     // TotalCoeff < max_num (total_zeros is coded)
  logic [4:0]   tc_r;
  logic [1:0]   t1_r;
  logic [2:0]   sgn_r;      // T1 sign flags, right-aligned, first one in the MSB
  logic [3:0]   tz_r;
  logic [3:0]   cur_r;      // position of the coefficient whose run_before is coded next
  logic [3:0]   zl_r;       // zerosLeft
  logic [2:0]   sl_r;       // suffixLength
  logic         first_r;    // next level is the first non-T1 level
  logic         out_last;
  logic [12:0]  fc_r;       // prefetched level coefficient (level pass: mask_r = not yet fetched)
  logic         lv_has;     // the level pass has at least one coefficient

  // ---------------------------------------------------------------- input analysis (start cycle)
  // TotalCoeff = popcount(nz). The trailing ones are the top T1 nonzero lanes,
  // so three chained priority encoders give the positions p0 > p1 > p2 of the
  // three highest nonzero coefficients and the masks with those removed
  // (= the level-pass mask for T1 = 1..3).
  // stage 0 (start): raw inputs registered
  logic [207:0] cin_r;       // 16 x 13-bit lanes
  logic [4:0]   max_r;
  logic [5:0]   nc_in_r;
  // stage 1 (S_ANA1): nonzero / one / sign maps, TotalCoeff, highest nonzero p0
  logic [15:0] nz_in, one_in, sgn_in;
  logic [4:0]  tc_c;
  logic [3:0]  p0;
  logic [15:0] mk1;
  logic [11:0] pcn;          // 4 x 3-bit nibble popcounts
  always_comb begin
    for (int i = 0; i < 16; i++) begin
      // the low 13 bits are exact under the |coef| <= 2063 precondition
      nz_in[i]  = (cin_r[13*i +: 13] != 13'd0) && (5'(i) < max_r);
      one_in[i] = cin_r[13*i] && ((cin_r[13*i+1 +: 12] == 12'd0) || (cin_r[13*i+1 +: 12] == 12'hFFF));
      sgn_in[i] = cin_r[13*i + 12];
    end
    for (int i = 0; i < 4; i++)
      pcn[3*i +: 3] = ({2'd0, nz_in[4*i]}   + {2'd0, nz_in[4*i+1]}) +
                      ({2'd0, nz_in[4*i+2]} + {2'd0, nz_in[4*i+3]});
    tc_c = ({2'd0, pcn[2:0]} + {2'd0, pcn[5:3]}) + ({2'd0, pcn[8:6]} + {2'd0, pcn[11:9]});
    p0  = prio16(nz_in);
    mk1 = nz_in & ~(16'd1 << p0);
  end
  logic [15:0] a_nz, a_one, a_sgn, a_mk1;
  logic [4:0]  a_tc;
  logic [3:0]  a_p0;
  // stage 2 (S_ANA2): p1, p2, TrailingOnes, signs, level mask, total_zeros
  logic [1:0]  t1_c;
  logic [2:0]  sgn_c;
  logic [3:0]  tz_c;
  logic [3:0]  p1, p2;
  logic [15:0] mk2, mk3, lvl_mask_c;
  logic [3:0]  b_p1;          // S_ANA2 -> S_ANA2B registers
  logic [15:0] b_mk2;
  always_comb begin
    p1  = prio16(a_mk1);         // S_ANA2
    mk2 = a_mk1 & ~(16'd1 << p1);
    p2  = prio16(b_mk2);         // S_ANA2B (from registers)
    mk3 = b_mk2 & ~(16'd1 << p2);
    if (a_tc != 5'd0 && a_one[a_p0]) begin
      if (a_tc > 5'd1 && a_one[b_p1]) begin
        if (a_tc > 5'd2 && a_one[p2]) t1_c = 2'd3;
        else                          t1_c = 2'd2;
      end else                        t1_c = 2'd1;
    end else                          t1_c = 2'd0;
    case (t1_c)       // sign of the highest trailing one is emitted first
      2'd3: begin sgn_c = {a_sgn[a_p0], a_sgn[b_p1], a_sgn[p2]}; lvl_mask_c = mk3;   end
      2'd2: begin sgn_c = {1'b0, a_sgn[a_p0], a_sgn[b_p1]};      lvl_mask_c = b_mk2; end
      2'd1: begin sgn_c = {2'b0, a_sgn[a_p0]};                 lvl_mask_c = a_mk1; end
      default: begin sgn_c = 3'd0;                             lvl_mask_c = a_nz;  end
    endcase
    // total_zeros = (highest position + 1) - TotalCoeff  (used only when tc > 0)
    tz_c = 4'(({1'b0, a_p0} + 5'd1) - a_tc);
  end

  // ---------------------------------------------------------------- shared priority encoder
  logic [3:0]  hi_idx;
  logic [15:0] mask_clr;          // mask_r without its highest bit
  assign hi_idx   = prio16(mask_r);
  assign mask_clr = mask_r & ~(16'd1 << hi_idx);

  // explicit 16:1 lane mux (an indexed part-select [13*idx +: 13] would make
  // Yosys build a barrel shifter over all 208 bits)
  logic [12:0] cur_coef;
  always_comb begin
    case (hi_idx)
      4'd0:  cur_coef = coef_r[13*0  +: 13];
      4'd1:  cur_coef = coef_r[13*1  +: 13];
      4'd2:  cur_coef = coef_r[13*2  +: 13];
      4'd3:  cur_coef = coef_r[13*3  +: 13];
      4'd4:  cur_coef = coef_r[13*4  +: 13];
      4'd5:  cur_coef = coef_r[13*5  +: 13];
      4'd6:  cur_coef = coef_r[13*6  +: 13];
      4'd7:  cur_coef = coef_r[13*7  +: 13];
      4'd8:  cur_coef = coef_r[13*8  +: 13];
      4'd9:  cur_coef = coef_r[13*9  +: 13];
      4'd10: cur_coef = coef_r[13*10 +: 13];
      4'd11: cur_coef = coef_r[13*11 +: 13];
      4'd12: cur_coef = coef_r[13*12 +: 13];
      4'd13: cur_coef = coef_r[13*13 +: 13];
      4'd14: cur_coef = coef_r[13*14 +: 13];
      default: cur_coef = coef_r[13*15 +: 13];
    endcase
  end

  // ---------------------------------------------------------------- coeff_token (+ T1 signs)
  logic [20:0] tok4x4;
  logic [11:0] tokcdc;
  logic [4:0]  tok_len;
  logic [15:0] tok_bits;
  always_comb begin
    tok4x4 = cavlc_coeff_token(tab_r, tc_r, t1_r);
    tokcdc = cavlc_cdc_coeff_token(tc_r[2:0], t1_r);
    if (cdc_r) begin
      tok_len  = {1'b0, tokcdc[11:8]};
      tok_bits = {8'd0, tokcdc[7:0]};
    end else begin
      tok_len  = tok4x4[20:16];
      tok_bits = tok4x4[15:0];
    end
  end

  // ---------------------------------------------------------------- level coder
  // With |level| <= 2063 (12 bits):
  //   m1        = |level| - 1  = level>0 ? level-1 : ~level
  //   levelCode = 2*|level| - 2 + (level<0) - 2*adj = {m1 - adj, sign}
  //               (adj = first non-T1 level and T1 < 3)
  //   escape bound E = 30 (suffixLength 0) or 15 << suffixLength;
  //   level_prefix 15 (12-bit suffix = levelCode - E) iff levelCode >= E
  //   suffixLength 0, 14 <= levelCode < 30: level_prefix 14 + 4-bit suffix
  //   |level| > (3 << (sL'-1))  <=>  m1 >= (3 << (sL'-1))
  logic        lsign;
  logic [11:0] m1;
  logic [11:0] lc_hi;
  logic [12:0] lc;          // levelCode (<= 4125)
  logic [12:0] esc_e;       // escape bound E
  /* verilator lint_off UNUSEDSIGNAL */
  logic [12:0] lc_sh;       // levelCode >> suffixLength (only [3:0] used: < 15 when not escaped)
  logic [13:0] esc_d;       // lc - E (bit 13 = borrow; bit 12 is 0 when there is no borrow)
  /* verilator lint_on UNUSEDSIGNAL */
  logic [6:0]  sfx_one, sfx_mask;
  logic [3:0]  p14_sfx;
  logic [5:0]  lvl_len;
  logic [31:0] lvl_bits;
  logic [2:0]  sl1, sl_next;
  logic [11:0] inc_thr;
  always_comb begin
    lsign = fc_r[12];
    m1    = lsign ? ~fc_r[11:0] : (fc_r[11:0] - 12'd1);
    lc_hi = m1 - {11'd0, (first_r && t1_r != 2'd3)};
    lc    = {lc_hi, lsign};
    case (sl_r)
      3'd0, 3'd1: esc_e = 13'd30;
      3'd2:       esc_e = 13'd60;
      3'd3:       esc_e = 13'd120;
      3'd4:       esc_e = 13'd240;
      3'd5:       esc_e = 13'd480;
      default:    esc_e = 13'd960;
    endcase
    esc_d    = {1'b0, lc} - {1'b0, esc_e};
    lc_sh    = lc >> sl_r;
    sfx_one  = 7'd1 << sl_r;
    sfx_mask = sfx_one - 7'd1;
    p14_sfx  = lc[3:0] + 4'd2;                              // (lc - 14) mod 16
    if (!esc_d[13]) begin
      lvl_len  = 6'd28;                                     // prefix 15 + 12-bit suffix
      lvl_bits = {20'd1, esc_d[11:0]};
    end else if (sl_r == 3'd0) begin
      if (lc < 13'd14) begin
        lvl_len  = {2'd0, lc[3:0]} + 6'd1;                  // prefix lc, no suffix
        lvl_bits = 32'd1;
      end else begin
        lvl_len  = 6'd19;                                   // prefix 14 + 4-bit suffix
        lvl_bits = {28'd1, p14_sfx};
      end
    end else begin
      lvl_len  = {2'd0, lc_sh[3:0]} + 6'd1 + {3'd0, sl_r};
      lvl_bits = {25'd0, sfx_one | (lc[6:0] & sfx_mask)};
    end
    // suffixLength update (order matters: 0 -> 1 first, then the threshold test)
    sl1 = (sl_r == 3'd0) ? 3'd1 : sl_r;
    case (sl1)
      3'd1:    inc_thr = 12'd3;
      3'd2:    inc_thr = 12'd6;
      3'd3:    inc_thr = 12'd12;
      3'd4:    inc_thr = 12'd24;
      default: inc_thr = 12'd48;
    endcase
    sl_next = (m1 >= inc_thr && sl1 < 3'd6) ? (sl1 + 3'd1) : sl1;
  end

  // ---------------------------------------------------------------- total_zeros / run_before
  logic [12:0] tz4x4;
  logic [4:0]  tzcdc;
  logic [5:0]  tz_len;
  logic [31:0] tz_bits;
  always_comb begin
    tz4x4 = cavlc_total_zeros(tc_r[3:0], tz_r);
    tzcdc = cavlc_cdc_total_zeros(tc_r[1:0], tz_r[1:0]);
    if (cdc_r) begin
      tz_len  = {4'd0, tzcdc[4:3]};
      tz_bits = {29'd0, tzcdc[2:0]};
    end else begin
      tz_len  = {2'd0, tz4x4[12:9]};
      tz_bits = {23'd0, tz4x4[8:0]};
    end
  end

  logic [3:0]  run_c;
  logic [2:0]  zlc;
  logic [14:0] rb;
  logic [3:0]  zl_next;
  // S_RUNP registers the next coefficient position, its run and zerosLeft; S_RUN only looks up
  logic [3:0]  rp_hi, rp_run, rp_zl;
  logic [15:0] rp_clr;
  always_comb begin
    run_c   = cur_r - hi_idx - 4'd1;           // used in S_RUNP
    zl_next = zl_r - run_c;
    zlc     = (zl_r > 4'd7) ? 3'd7 : zl_r[2:0];
    rb      = cavlc_run_before(zlc, rp_run);
  end

  // ---------------------------------------------------------------- next code / next state
  logic [5:0]  n_len;
  logic [31:0] n_bits;
  logic        n_last;
  logic [3:0]  n_state;
  always_comb begin
    n_len   = 6'd0;
    n_bits  = 32'd0;
    n_last  = 1'b0;
    n_state = S_IDLE;
    case (state)
      S_TOKEN: begin
        n_len  = {1'b0, tok_len} + {4'd0, t1_r};
        n_bits = ({16'd0, tok_bits} << t1_r) | {29'd0, sgn_r};
        if (tc_r == 5'd0)          n_last  = 1'b1;
        else if (lv_has)           n_state = S_LEVEL;
        else if (tclt_r)           n_state = S_TZ;
        else                       n_last  = 1'b1;
      end
      S_LEVEL: begin
        n_len  = lvl_len;
        n_bits = lvl_bits;
        if (mask_r != 16'd0)       n_state = S_LEVEL;     // another coefficient left to fetch
        else if (tclt_r)           n_state = S_TZ;
        else                       n_last  = 1'b1;
      end
      S_TZ: begin
        n_len  = tz_len;
        n_bits = tz_bits;
        if (tz_r != 4'd0 && tc_r > 5'd1) n_state = S_RUNP;
        else                             n_last  = 1'b1;
      end
      S_RUN: begin
        n_len  = {2'd0, rb[14:11]};
        n_bits = {21'd0, rb[10:0]};
        if (rp_zl != 4'd0 && rp_clr != 16'd0) n_state = S_RUNP;
        else                                      n_last  = 1'b1;
      end
      default: ;
    endcase
  end

  // ---------------------------------------------------------------- sequential
  logic adv;
  assign adv  = !code_valid || code_ready;
  assign busy = (state != S_IDLE) || code_valid;
  assign total_coeff = tc_r;

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      state      <= S_IDLE;
      code_valid <= 1'b0;
      code_len   <= 6'd0;
      code_bits  <= 32'd0;
      out_last   <= 1'b0;
      done       <= 1'b0;
      tc_r       <= 5'd0;
      t1_r       <= 2'd0;
      sgn_r      <= 3'd0;
      tz_r       <= 4'd0;
      cur_r      <= 4'd0;
      zl_r       <= 4'd0;
      sl_r       <= 3'd0;
      first_r    <= 1'b0;
      mask_r     <= 16'd0;
      nz_r       <= 16'd0;
      coef_r     <= 208'd0;
      cdc_r      <= 1'b0;
      tab_r      <= 2'd0;
      tclt_r     <= 1'b0;
      cin_r      <= 208'd0;
      max_r      <= 5'd0;
      nc_in_r    <= 6'd0;
      fc_r <= '0; lv_has <= 1'b0;
      a_nz <= '0; a_one <= '0; a_sgn <= '0; a_mk1 <= '0; a_tc <= '0; a_p0 <= '0;
    end else begin
      done <= 1'b0;
      if (code_valid && code_ready) begin
        code_valid <= 1'b0;
        if (out_last) done <= 1'b1;
      end
      if (state == S_IDLE) begin
        if (start && !busy) begin
          for (int i = 0; i < 16; i++)
            cin_r[13*i +: 13] <= coefs[16*i +: 13];
          max_r   <= max_num;
          nc_in_r <= nc;
          state   <= S_ANA1;
        end
      end else if (state == S_ANA1) begin
        a_nz <= nz_in; a_one <= one_in; a_sgn <= sgn_in; a_mk1 <= mk1; a_tc <= tc_c; a_p0 <= p0;
        coef_r <= cin_r;
        cdc_r  <= (nc_in_r == 6'h3F);
        if (nc_in_r[5] || nc_in_r < 6'd2) tab_r <= 2'd0;
        else if (nc_in_r < 6'd4)          tab_r <= 2'd1;
        else if (nc_in_r < 6'd8)          tab_r <= 2'd2;
        else                              tab_r <= 2'd3;
        state  <= S_ANA2;
      end else if (state == S_ANA2) begin
        b_p1  <= p1;
        b_mk2 <= mk2;
        state <= S_ANA2B;
      end else if (state == S_ANA2B) begin
        nz_r    <= a_nz;
        mask_r  <= lvl_mask_c;
        tc_r    <= a_tc;
        t1_r    <= t1_c;
        sgn_r   <= sgn_c;
        tz_r    <= tz_c;
        cur_r   <= a_p0;
        tclt_r  <= (a_tc < max_r);
        sl_r    <= (a_tc > 5'd10 && t1_c != 2'd3) ? 3'd1 : 3'd0;
        first_r <= 1'b1;
        state   <= S_ANA3;
      end else if (state == S_ANA3) begin   // prefetch the first level coefficient
        fc_r    <= cur_coef;
        mask_r  <= mask_clr;
        lv_has  <= (mask_r != 16'd0);
        state   <= S_TOKEN;
      end else if (state == S_RUNP) begin
        rp_hi  <= hi_idx;
        rp_run <= run_c;
        rp_zl  <= zl_next;
        rp_clr <= mask_clr;
        state  <= S_RUN;
      end else if (adv) begin
        code_valid <= 1'b1;
        code_len   <= n_len;
        code_bits  <= n_bits;
        out_last   <= n_last;
        state      <= n_state;
        case (state)
          S_LEVEL: begin
            fc_r    <= cur_coef;                  // prefetch next (ignored if none left)
            mask_r  <= mask_clr;
            sl_r    <= sl_next;
            first_r <= 1'b0;
          end
          S_TZ: begin
            mask_r  <= nz_r & ~(16'd1 << cur_r);           // all but the highest coefficient
            zl_r    <= tz_r;
          end
          S_RUN: begin
            mask_r  <= rp_clr;
            cur_r   <= rp_hi;
            zl_r    <= rp_zl;
          end
          default: ;
        endcase
      end
    end
  end

endmodule
