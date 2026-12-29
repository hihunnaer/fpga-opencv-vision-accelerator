// Cascade evaluation engine: evaluates one 24x24 window at a time, stage by stage,
// stump by stump, with early exit.  Bit-exact with cv::CascadeClassifier:
//   S_k   = exact rectangle sum (integral image mod 2^18 is enough: S_k < 2^18)
//   v     = -S0 + w1*S1 (+ 2*S2)                         (exact integer)
//   value = RN_float32(v * vnf)                          (one float32 multiply)
//   leaf  = value < thr ? left : right                   (float32 compare)
//   sum  += leaf   (exact: all leaves are multiples of 2^-38 -> 48-bit fixed point)
//   reject stage s if sum < (float)(stageThr[s] - 1e-5f)  (pre-converted to fixed point)
//
// Band memory: NCOPY copies of the integral band, each with two read ports, so the
// engine reads 2*NCOPY corners per cycle: NCOPY=1 -> one rectangle per 2 cycles,
// NCOPY=2 -> one rectangle per cycle.  Issue is speculative across stage boundaries;
// in-flight work is flushed on early exit or when the window is cancelled (kill).
// SPDX-License-Identifier: MIT
module haar_engine #(
  parameter integer NCOPY    = 1,
  parameter integer ROWLEN   = 321,     // integral row length = MAX_W + 1
  parameter integer BAW      = 14,      // band address width
  parameter integer TW       = 6,       // queue tag width
  parameter integer NSTUMPS  = 2913
) (
  input  logic                   clk,
  input  logic                   rst,
  // window start / cancel
  input  logic                   start,
  input  logic [TW-1:0]          start_tag,
  input  logic [10:0]            start_x,
/* verilator lint_off UNUSEDSIGNAL */
  input  logic [15:0]            start_g,
  input  logic [31:0]            start_vnf,
/* verilator lint_on UNUSEDSIGNAL */
  input  logic                   kill,
  input  logic [4:0]             max_stages,
  output logic                   busy,
  output logic [TW-1:0]          cur_tag,
  // cascade ROM (shared port, see haar_rom_arb)
  output logic                   rom_req,
  output logic [11:0]            rom_addr,
  input  logic                   rom_gnt,
  input  logic                   rom_rvalid,
  input  logic [158:0]           rom_rdata,
  // integral band read ports: copy c port A = index 2c, port B = index 2c+1
  input  logic                   band_stall,
  output logic [2*NCOPY*BAW-1:0] b_addr,
  input  logic [2*NCOPY*18-1:0]  b_data,
  // results
  output logic                   rep_s0_v,
  output logic                   rep_s0_rej,
  output logic                   rep_done_v,
  output logic                   rep_pass,
  output logic [4:0]             rep_exit,
  output logic [TW-1:0]          rep_tag,
  output logic                   stat_stump,
  output logic                   stat_issue_stall
);
/* verilator lint_off UNUSEDPARAM */
`include "cascade_stage.vh"
/* verilator lint_on UNUSEDPARAM */

  // ---------------------------------------------------------------- window state
  logic [10:0] wx;
  logic [4:0]  wslot;
  logic [23:0] vm;      // vnf significand with hidden bit
  logic [7:0]  ve;      // vnf biased exponent
  logic        flush;   // end of window this cycle (decision or kill)

  assign cur_tag = rep_tag;

  // ---------------------------------------------------------------- ROM prefetch FIFO (2 words)
  logic [158:0] fw0, fw1;
  logic [1:0]   fcnt;
  logic [1:0]   inflight;
  logic [1:0]   drop_cnt;
  logic [11:0]  kf;
  logic         pop;
  logic         push_w;

  assign rom_req  = busy && !flush && (({1'b0, fcnt} + {1'b0, inflight}) < 3'd2) && (kf < NSTUMPS[11:0]);
  assign rom_addr = kf;
  assign push_w   = rom_rvalid && (drop_cnt == 2'd0);

  // ---------------------------------------------------------------- issue state
  logic [2:0]  ju;          // unit index inside the stump
  logic [4:0]  st_iss;      // stage of the stump at the FIFO head
  logic        first_iss;   // stump at the FIFO head is the first of its stage
  logic        stop_iss;    // all stumps of the last effective stage issued

  logic [19:0] rect0, rect1, rect2;
  logic [1:0]  wtype;
  logic        w_last;
  logic [31:0] w_thr, w_left, w_right;
  assign rect0   = fw0[19:0];
  assign rect1   = fw0[39:20];
  assign rect2   = fw0[59:40];
  assign wtype   = fw0[61:60];
  assign w_last  = fw0[62];
  assign w_thr   = fw0[94:63];
  assign w_left  = fw0[126:95];
  assign w_right = fw0[158:127];

  logic [2:0] nunits;      // units per stump
  assign nunits = (NCOPY == 2) ? ((wtype == 2'd2) ? 3'd3 : 3'd2)
                               : ((wtype == 2'd2) ? 3'd6 : 3'd4);

  logic can_issue, issue, last_unit;
  assign can_issue = busy && !flush && !stop_iss && (fcnt != 2'd0) && !band_stall;
  assign issue     = can_issue;
  assign last_unit = (ju == nunits - 3'd1);
  assign pop       = issue && last_unit;
  assign stat_issue_stall = busy && !flush && !stop_iss && (fcnt != 2'd0) && band_stall;

  // rectangle of the current unit
  logic [1:0]  ridx;
  logic [19:0] rsel;
  generate
    if (NCOPY == 2) begin : g_r2
      assign ridx = ju[1:0];
    end else begin : g_r1
      assign ridx = ju[2:1];
    end
  endgenerate
  always @* begin
    case (ridx)
      2'd0:    rsel = rect0;
      2'd1:    rsel = rect1;
      default: rsel = rect2;
    endcase
  end
  logic [4:0] rx, ry, rw, rh;
  assign rx = rsel[4:0];
  assign ry = rsel[9:5];
  assign rw = rsel[14:10];
  assign rh = rsel[19:15];

  function automatic [BAW-1:0] band_addr;
    input [4:0]  slot;
    input [10:0] col;
    begin
      band_addr = slot * ROWLEN[BAW-1:0] + {{(BAW-11){1'b0}}, col};
    end
  endfunction

  logic [4:0]  slot_top, slot_bot;
  logic [10:0] col_l, col_r;
  assign slot_top = wslot + ry;
  assign slot_bot = wslot + ry + rh;
  assign col_l    = wx + {6'd0, rx};
  assign col_r    = wx + {6'd0, rx} + {6'd0, rw};

  // band addresses are registered: the RAM is read the cycle after issue.  band_stall
  // therefore means "the producer writes the band NEXT cycle" (port A busy then).
  logic [2*NCOPY*BAW-1:0] b_addr_c;
  logic        p0_v, p0_bot, p0_lastu;
  logic [1:0]  p0_r, p0_wt;
  logic [31:0] p0_thr, p0_left, p0_right;
  logic        p0_slast, p0_first;
  logic [4:0]  p0_st;
  generate
    if (NCOPY == 2) begin : g_c2
      assign b_addr_c[0*BAW +: BAW] = band_addr(slot_top, col_l);
      assign b_addr_c[1*BAW +: BAW] = band_addr(slot_top, col_r);
      assign b_addr_c[2*BAW +: BAW] = band_addr(slot_bot, col_l);
      assign b_addr_c[3*BAW +: BAW] = band_addr(slot_bot, col_r);
    end else begin : g_c1
      assign b_addr_c[0*BAW +: BAW] = band_addr(ju[0] ? slot_bot : slot_top, col_l);
      assign b_addr_c[1*BAW +: BAW] = band_addr(ju[0] ? slot_bot : slot_top, col_r);
    end
  endgenerate

  // ---------------------------------------------------------------- pipeline
  // p1: RAM data returns         pa: data registered          pb: corner differences
  // pc: rectangle sum * weight    p2: weighted value v          p3: |v| * vnf significand
  // p3b: normalisation shift      p4: float32 value (RNE)       p5: leaf (fixed point)
  // p6: stage sum -> decision
  logic        p1_v, p1_bot, p1_lastu;
  logic [1:0]  p1_r, p1_wt;
  logic [31:0] p1_thr, p1_left, p1_right;
  logic        p1_slast, p1_first;
  logic [4:0]  p1_st;

  logic        pa_v, pa_bot, pa_lastu;
  logic [1:0]  pa_r, pa_wt;
  logic [31:0] pa_thr, pa_left, pa_right;
  logic        pa_slast, pa_first;
  logic [4:0]  pa_st;
  logic [2*NCOPY*18-1:0] pa_data;

  logic        pb_v, pb_bot, pb_lastu;
  logic [1:0]  pb_r, pb_wt;
  logic [31:0] pb_thr, pb_left, pb_right;
  logic        pb_slast, pb_first;
  logic [4:0]  pb_st;
  logic [17:0] pb_dtop;
  /* verilator lint_off UNUSEDSIGNAL */
  logic [17:0] pb_dbot;          // NCOPY=2 only
  /* verilator lint_on UNUSEDSIGNAL */

  logic        pc_v, pc_sumv, pc_lastu;
  logic [1:0]  pc_r;
  logic signed [20:0] pc_term;
  logic [31:0] pc_thr, pc_left, pc_right;
  logic        pc_slast, pc_first;
  logic [4:0]  pc_st;

  logic                p2_v;
  logic                p2_neg, p2_zero;
  logic [19:0]         p2_abs;
  logic [31:0]         p2_thr, p2_left, p2_right;
  logic                p2_slast, p2_first;
  logic [4:0]          p2_st;
  logic                p3_v, p3_neg, p3_zero;
  logic [43:0]         p3_prod;
  logic [31:0]         p3_thr, p3_left, p3_right;
  logic                p3_slast, p3_first;
  logic [4:0]          p3_st;
  logic                q3_v, q3_neg, q3_zero;
  logic [43:0]         q3_prod;
  logic [4:0]          q3_sh;
  logic [31:0]         q3_thr, q3_left, q3_right;
  logic                q3_slast, q3_first;
  logic [4:0]          q3_st;
  logic                p4_v;
  logic [31:0]         p4_value;
  logic [31:0]         p4_thr, p4_left, p4_right;
  logic                p4_slast, p4_first;
  logic [4:0]          p4_st;
  logic                p5_v;
  logic signed [47:0]  p5_leaf;
  logic                p5_slast, p5_first;
  logic [4:0]          p5_st;
  logic                p6_v, p6_slast;
  logic [4:0]          p6_st;
  logic                p6_rej;          // stage sum < threshold (computed in p5)
  logic signed [47:0]  p5_thr;          // stage threshold of the p5 token
  logic                p6_final;        // p6 stage is the last evaluated stage
  logic [4:0]          ms_m1;           // max_stages - 1 (registered; constant during a frame)
  always_ff @(posedge clk) ms_m1 <= max_stages - 5'd1;

  logic signed [47:0]  acc;

  // ---- pb: corner differences (each an 18-bit modular difference)
  logic [17:0] dtop_c, dbot_c;
  assign dtop_c = pa_data[1*18 +: 18] - pa_data[0*18 +: 18];
  generate
    if (NCOPY == 2) begin : g_d2
      assign dbot_c = pa_data[3*18 +: 18] - pa_data[2*18 +: 18];
    end else begin : g_d1
      assign dbot_c = dtop_c;
    end
  endgenerate

  // ---- pc: rectangle sum and weighting (weights -1, 2, 3 by shift/add)
  /* verilator lint_off UNUSEDSIGNAL */
  logic [17:0] tmp_top;          // NCOPY=1 only
  /* verilator lint_on UNUSEDSIGNAL */
  logic [17:0] ssum;
  logic signed [20:0] s21, vterm;
  generate
    if (NCOPY == 2) begin : g_s2
      assign ssum = pb_dbot - pb_dtop;
    end else begin : g_s1
      assign ssum = pb_dtop - tmp_top;
    end
  endgenerate
  assign s21 = $signed({3'b000, ssum});
  always @* begin
    case (pb_r)
      2'd0:    vterm = -s21;
      2'd1:    vterm = (pb_wt == 2'd0) ? (s21 <<< 1) + s21 : (s21 <<< 1);
      default: vterm = s21 <<< 1;
    endcase
  end
  logic pb_sumv;   // pb token completes a rectangle
  assign pb_sumv = pb_v && ((NCOPY == 2) || pb_bot);

  // ---- p2: accumulate the weighted value of the stump
  logic signed [20:0] vacc, vnext;
  assign vnext = (pc_r == 2'd0) ? pc_term : vacc + pc_term;

  // ---- q3: normalisation shift of the product (bit length 24..44)
  logic [4:0] sh_c;
  integer bi;
  always @* begin
    sh_c = 5'd0;
    for (bi = 24; bi < 44; bi = bi + 1)
      if (p3_prod[bi]) sh_c = bi[4:0] - 5'd23;
  end

  // ---- p4: round to nearest even
/* verilator lint_off UNUSEDSIGNAL */
  logic [43:0] pm;
  logic [24:0] mr;
/* verilator lint_on UNUSEDSIGNAL */
  // r3: shifted significand + guard / sticky bits (registered), p4: round half to even
  logic [43:0] smask;
  logic        g_c, s_c;
  always @* begin
    pm = q3_prod >> q3_sh;
    g_c = (q3_sh != 5'd0) && q3_prod[{1'b0, q3_sh} - 6'd1];
    smask = (q3_sh <= 5'd1) ? 44'd0 : ((44'd1 << (q3_sh - 5'd1)) - 44'd1);
    s_c = (q3_prod & smask) != 44'd0;
  end
  logic                r3_v, r3_neg, r3_zero, r3_g, r3_s;
  logic [23:0]         r3_pm;
  logic [4:0]          r3_sh;
  logic [31:0]         r3_thr, r3_left, r3_right;
  logic                r3_slast, r3_first;
  logic [4:0]          r3_st;
  logic        rup;
  logic [31:0] value_c;
  always @* begin
    rup = r3_g && (r3_s || r3_pm[0]);
    mr = {1'b0, r3_pm} + {24'd0, rup};
    if (r3_zero)     value_c = 32'd0;
    else if (mr[24]) value_c = {r3_neg, ve + {3'd0, r3_sh} + 8'd1, 23'd0};
    else             value_c = {r3_neg, ve + {3'd0, r3_sh}, mr[22:0]};
  end

  // ---- p5: compare and leaf to fixed point
  // IEEE-754 a < b for finite floats (+0 == -0), sign/magnitude form: one 31-bit compare
  function automatic flt;
    input [31:0] a;
    input [31:0] b;
    reg az, bz, an, bn, mlt, mgt;
    begin
      az = (a[30:0] == 31'd0);
      bz = (b[30:0] == 31'd0);
      an = a[31] && !az;
      bn = b[31] && !bz;
      mlt = a[30:0] < b[30:0];
      mgt = a[30:0] > b[30:0];
      case ({an, bn})
        2'b00:   flt = mlt;
        2'b01:   flt = 1'b0;
        2'b10:   flt = 1'b1;
        default: flt = mgt;
      endcase
    end
  endfunction
  function automatic signed [47:0] leaf_fix;
    input [31:0] b;
    reg [47:0] mag;
    reg [7:0]  e;
    begin
      e = b[30:23];
      if (b[30:0] == 31'd0) mag = 48'd0;
      else mag = {24'd0, 1'b1, b[22:0]} << (e - 8'd112);
      leaf_fix = b[31] ? -$signed(mag) : $signed(mag);
    end
  endfunction
  logic        lt;
  assign lt = flt(p4_value, p4_thr);
  // pl: selected leaf (float bits), converted to fixed point in p5
  logic        pl_v, pl_slast, pl_first;
  logic [4:0]  pl_st;
  logic [31:0] pl_leaf;

  // ---- p6: stage sum (acc holds the running sum of the stage in flight)
  logic signed [47:0] acc_new;
  assign acc_new = (p5_first ? 48'sd0 : acc) + p5_leaf;
  // reject test as the sign of base + leaf - thr (one 3-input add), registered into p6
  /* verilator lint_off UNUSEDSIGNAL */
  logic signed [48:0] rej5;       // only the sign is used
  /* verilator lint_on UNUSEDSIGNAL */
  assign rej5 = {acc_new[47], acc_new} - {p5_thr[47], p5_thr};

  logic rej, dec_v;
  assign rej   = p6_rej;
  assign dec_v = p6_v && p6_slast;
  assign rep_s0_v   = dec_v && (p6_st == 5'd0);
  assign rep_s0_rej = rej;
  assign rep_done_v = dec_v && (rej || p6_final);
  assign rep_pass   = !rej;
  assign rep_exit   = rej ? p6_st : max_stages;
  assign flush      = rep_done_v || kill;
  assign stat_stump = p6_v;

  // ---------------------------------------------------------------- sequential
  always_ff @(posedge clk) begin
    if (rst) begin
      busy <= 1'b0;
      fcnt <= 2'd0;
      inflight <= 2'd0;
      drop_cnt <= 2'd0;
      p0_v <= 1'b0; p1_v <= 1'b0; pa_v <= 1'b0; pb_v <= 1'b0; pc_v <= 1'b0; p2_v <= 1'b0;
      p3_v <= 1'b0; q3_v <= 1'b0; r3_v <= 1'b0; p4_v <= 1'b0; pl_v <= 1'b0; p5_v <= 1'b0; p6_v <= 1'b0;
      ju <= 3'd0; st_iss <= 5'd0; first_iss <= 1'b1; stop_iss <= 1'b0; kf <= 12'd0;
      acc <= 48'sd0; vacc <= 21'sd0; tmp_top <= 18'd0;
      rep_tag <= '0; wx <= 11'd0; wslot <= 5'd0; vm <= 24'd0; ve <= 8'd0;
    end else begin
      // ROM response bookkeeping (independent of flush)
      begin : rom_bk
        logic [1:0] infl_n;
        infl_n = inflight + (rom_req && rom_gnt ? 2'd1 : 2'd0) - (rom_rvalid ? 2'd1 : 2'd0);
        inflight <= infl_n;
        if (rom_rvalid && drop_cnt != 2'd0) drop_cnt <= drop_cnt - 2'd1;
        if (flush || start) begin
          // every response still outstanding after this edge belongs to the old window
          drop_cnt <= infl_n;
        end
      end
      if (flush || start) begin
        p0_v <= 1'b0; p1_v <= 1'b0; pa_v <= 1'b0; pb_v <= 1'b0; pc_v <= 1'b0; p2_v <= 1'b0;
        p3_v <= 1'b0; q3_v <= 1'b0; r3_v <= 1'b0; p4_v <= 1'b0; pl_v <= 1'b0; p5_v <= 1'b0; p6_v <= 1'b0;
        fcnt <= 2'd0;
      end
      if (flush) begin
        busy <= 1'b0;
        stop_iss <= 1'b1;
      end else if (start) begin
        busy <= 1'b1;
        rep_tag <= start_tag;
        wx <= start_x;
        wslot <= start_g[4:0];
        vm <= {1'b1, start_vnf[22:0]};
        ve <= start_vnf[30:23];
        kf <= 12'd0;
        ju <= 3'd0;
        st_iss <= 5'd0;
        first_iss <= 1'b1;
        stop_iss <= 1'b0;
      end else begin
        // ---- fetch FIFO
        if (rom_req && rom_gnt) kf <= kf + 12'd1;
        case ({push_w, pop})
          2'b10: begin
            if (fcnt == 2'd0) fw0 <= rom_rdata; else fw1 <= rom_rdata;
            fcnt <= fcnt + 2'd1;
          end
          2'b01: begin
            fw0 <= fw1;
            fcnt <= fcnt - 2'd1;
          end
          2'b11: begin
            if (fcnt == 2'd1) fw0 <= rom_rdata;
            else begin fw0 <= fw1; fw1 <= rom_rdata; end
          end
          default: ;
        endcase
        // ---- issue
        if (issue) begin
          if (last_unit) begin
            ju <= 3'd0;
            if (w_last) begin
              st_iss <= st_iss + 5'd1;
              first_iss <= 1'b1;
              if (st_iss == ms_m1) stop_iss <= 1'b1;
            end else begin
              first_iss <= 1'b0;
            end
          end else begin
            ju <= ju + 3'd1;
          end
        end
        p0_v     <= issue;
        p0_bot   <= ju[0];
        p0_r     <= ridx;
        p0_lastu <= last_unit;
        p0_wt    <= wtype;
        p0_thr   <= w_thr;
        p0_left  <= w_left;
        p0_right <= w_right;
        p0_slast <= w_last;
        p0_first <= first_iss;
        p0_st    <= st_iss;
        p1_v <= p0_v; p1_bot <= p0_bot; p1_r <= p0_r; p1_lastu <= p0_lastu; p1_wt <= p0_wt;
        p1_thr <= p0_thr; p1_left <= p0_left; p1_right <= p0_right;
        p1_slast <= p0_slast; p1_first <= p0_first; p1_st <= p0_st;
        b_addr <= b_addr_c;
        // ---- pa: register RAM data
        pa_v <= p1_v; pa_bot <= p1_bot; pa_lastu <= p1_lastu; pa_r <= p1_r; pa_wt <= p1_wt;
        pa_thr <= p1_thr; pa_left <= p1_left; pa_right <= p1_right;
        pa_slast <= p1_slast; pa_first <= p1_first; pa_st <= p1_st;
        pa_data <= b_data;
        // ---- pb: differences
        pb_v <= pa_v; pb_bot <= pa_bot; pb_lastu <= pa_lastu; pb_r <= pa_r; pb_wt <= pa_wt;
        pb_thr <= pa_thr; pb_left <= pa_left; pb_right <= pa_right;
        pb_slast <= pa_slast; pb_first <= pa_first; pb_st <= pa_st;
        pb_dtop <= dtop_c;
        pb_dbot <= dbot_c;
        // ---- pc: weighted rectangle sum
        if (pb_v && NCOPY == 1 && !pb_bot) tmp_top <= pb_dtop;
        pc_v <= pb_v; pc_sumv <= pb_sumv; pc_lastu <= pb_lastu; pc_r <= pb_r;
        pc_term <= vterm;
        pc_thr <= pb_thr; pc_left <= pb_left; pc_right <= pb_right;
        pc_slast <= pb_slast; pc_first <= pb_first; pc_st <= pb_st;
        // ---- p2: v of the stump
        if (pc_v && pc_sumv) vacc <= vnext;
        p2_v     <= pc_v && pc_sumv && pc_lastu;
        p2_neg   <= vnext < 0;
        p2_zero  <= vnext == 21'sd0;
        p2_abs   <= (vnext < 0) ? -vnext[19:0] : vnext[19:0];
        p2_thr   <= pc_thr;
        p2_left  <= pc_left;
        p2_right <= pc_right;
        p2_slast <= pc_slast;
        p2_first <= pc_first;
        p2_st    <= pc_st;
        // ---- p3: |v| * significand(vnf)
        p3_v     <= p2_v;
        p3_neg   <= p2_neg;
        p3_zero  <= p2_zero;
        p3_prod  <= {24'd0, p2_abs} * {20'd0, vm};
        p3_thr   <= p2_thr;
        p3_left  <= p2_left;
        p3_right <= p2_right;
        p3_slast <= p2_slast;
        p3_first <= p2_first;
        p3_st    <= p2_st;
        // ---- q3: shift amount
        q3_v <= p3_v; q3_neg <= p3_neg; q3_zero <= p3_zero; q3_prod <= p3_prod; q3_sh <= sh_c;
        q3_thr <= p3_thr; q3_left <= p3_left; q3_right <= p3_right;
        q3_slast <= p3_slast; q3_first <= p3_first; q3_st <= p3_st;
        // ---- p4: float value
        r3_v <= q3_v; r3_neg <= q3_neg; r3_zero <= q3_zero; r3_pm <= pm[23:0]; r3_g <= g_c; r3_s <= s_c;
        r3_sh <= q3_sh; r3_thr <= q3_thr; r3_left <= q3_left; r3_right <= q3_right;
        r3_slast <= q3_slast; r3_first <= q3_first; r3_st <= q3_st;
        p4_v     <= r3_v;
        p4_value <= value_c;
        p4_thr   <= r3_thr;
        p4_left  <= r3_left;
        p4_right <= r3_right;
        p4_slast <= r3_slast;
        p4_first <= r3_first;
        p4_st    <= r3_st;
        // ---- pl: leaf select
        pl_v     <= p4_v;
        pl_leaf  <= lt ? p4_left : p4_right;
        pl_slast <= p4_slast;
        pl_first <= p4_first;
        pl_st    <= p4_st;
        // ---- p5: leaf in fixed point
        p5_v     <= pl_v;
        p5_leaf  <= leaf_fix(pl_leaf);
        p5_slast <= pl_slast;
        p5_first <= pl_first;
        p5_st    <= pl_st;
        // ---- p6: stage sum
        if (p5_v) acc <= acc_new;
        p6_v     <= p5_v;
        p5_thr   <= haar_stage_thr(pl_st);
        p6_slast <= p5_slast;
        p6_st    <= p5_st;
        p6_rej   <= rej5[48];
        p6_final <= (p5_st == ms_m1);
      end
    end
  end
endmodule
