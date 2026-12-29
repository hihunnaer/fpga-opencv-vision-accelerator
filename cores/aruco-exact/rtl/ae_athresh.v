// ae_athresh -- streaming adaptive threshold, 3 windows, bit-exact with
// cv2.adaptiveThreshold(src, 255, ADAPTIVE_THRESH_MEAN_C, THRESH_BINARY_INV, k, C).
// Reference model: golden/aexact/athresh.py. Contract: docs/architecture.md (ae_athresh).
//
// Algorithm (per window w, k = 2r+1, A = k*k, R = max r over the 3 windows):
//  * The block runs "steps" j = 0 .. H-1+R. In step j (< H) input row j is received; steps
//    j >= H are internally generated bottom-flush steps (s_tready low). Step j produces output
//    row y = j-R (if j >= R).
//  * Vertical: per column x a running column sum cs_w[x] over the virtual (clamped) row
//    sequence:  cs_w = sum_{v=y-r..y+r} p(clamp(v), x).  With d = R-r:
//        j == 0 : cs_w = k * p(0,x)
//        j >= 1 : cs_w += p(clamp(j-d), x) - p(clamp(j-d-k), x)
//    Rows come from a line buffer of NS = 24 row slots (slot = row mod NS, MAX_K+1 rounded up
//    to a multiple of 4), all read at the same column; 4 slots share one 32-bit RAM word
//    (byte-lane writes, 6 x DP16KD); the row being received is bypassed. Column sums live
//    in a W x 39 bit RAM (read-modify-write, >= 3 ticks per step avoids the RAW hazard).
//  * Horizontal: per step, virtual column ticks a = 0 .. W-1+R (non-output steps only W
//    ticks; at least 3 ticks per step). With b = a-d:
//        b <= 0 : S_w = k * cs_w(0)
//        b >  0 : S_w += cs_w(clamp(b)) - cs_w(clamp(b-k))
//    cs values of the current row are kept in a 32-entry ring (column mod 32). Output pixel
//    x = a-R is valid for a >= R.
//  * mean = ((S + add) * mul) >> sh (ROM below, exhaustively verified), bit = src+idelta <= mean.
//    (The mean extraction below assumes the generated ROM: MG_SHW = 4, MG_SHMAX-MG_SHMIN <= 15.)
//  * Fully stallable pipeline (global advance = output skid buffer empty); no combinational
//    path from m_ready to s_tready.
//
// Cycles/frame with continuous input and m_ready=1 (W,H = cfg, R = (max k - 1)/2):
//     R*max(W,3) + H*max(W+R,3) + 10  (2 cycles SOF latch/prep, 8 pipeline drain)
//
// Config (cfg_*) is sampled in the first cycle where the block is idle and an SOF beat is
// presented (s_tvalid & s_tuser); it must be stable until that beat is accepted.
// Out-of-range config is sanitised (k: <3 -> 3, >MAX_K -> MAX_K, even -> k+1; W,H clamped
// to 1..MAX). Non-SOF beats offered while idle are accepted and dropped.
//
// Framing errors (recovery):
//  * Short frame: a beat with TUSER=1 offered while the current frame still expects input
//    pixels (other than its own first pixel) is NOT consumed. The rest of the current frame
//    is padded internally with pixel value 0 (output = adaptive threshold of the image with
//    the missing pixels set to 0), err_short_frame pulses once, then the held SOF beat
//    starts the next frame normally.
//  * TLAST is ignored for framing (rows are cfg_w pixels). Every consumed (non-padded)
//    beat whose TLAST differs from (x == cfg_w-1) gives one err_tlast pulse (early TLAST:
//    1 pulse, missing TLAST: 1 pulse, late TLAST = missing + early: 2 pulses).
//  * A frame with more than W*H pixels: the extra non-SOF beats are dropped while idle.
`default_nettype none

module ae_athresh #(
    parameter MAX_W = 320,
    parameter MAX_H = 240,
    parameter MAX_K = 23        // odd, <= 27 (32-col ring, 5-bit slot); ROM covers 3..23
) (
    input  wire              clk,
    input  wire              rst_n,
    input  wire [15:0]       cfg_w,
    input  wire [15:0]       cfg_h,
    input  wire [4:0]        cfg_k0,
    input  wire [4:0]        cfg_k1,
    input  wire [4:0]        cfg_k2,
    input  wire signed [8:0] cfg_idelta,
    input  wire [7:0]        s_tdata,
    input  wire              s_tvalid,
    output wire              s_tready,
    input  wire              s_tuser,
    input  wire              s_tlast,    // checked only (err_tlast), framing uses cfg_w
    output wire              m_valid,
    input  wire              m_ready,
    output wire [2:0]        m_bits,
    output wire [15:0]       m_x,
    output wire [15:0]       m_y,
    output wire              m_sof,
    output wire              m_eof,
    output reg               err_short_frame,  // 1-cycle pulse: frame padded (early SOF)
    output reg               err_tlast         // 1-cycle pulse: TLAST != (x == W-1) on a beat
);

  // ---------------------------------------------------------------- parameters
  localparam NS  = ((MAX_K + 4) / 4) * 4;            // line buffer row slots (>= MAX_K+1, mult. of 4)
  localparam [4:0] NS5 = NS;
  localparam LAW = (MAX_W > 1) ? $clog2(MAX_W) : 1;  // column address width
  localparam CSW = $clog2(255 * MAX_K + 1);          // column-sum width (13)
  localparam HSW = $clog2(255 * MAX_K * MAX_K + 1);  // box-sum width (18)
  localparam integer MAXW_I = MAX_W;
  localparam integer MAXH_I = MAX_H;
  localparam [15:0] MAXW16 = MAXW_I[15:0];
  localparam [15:0] MAXH16 = MAXH_I[15:0];
  localparam [4:0]  MAXK5  = MAX_K;

  // BEGIN GENERATED MAGIC (scripts/gen_athresh_magic.py)
  // ((S + add) * mul) >> sh == (S + (k*k-1)/2) div (k*k), exhaustively checked
  // for all S in 0..255*k*k. ROM holds {add, mul, sh - MG_SHMIN}. Do not edit by hand.
  localparam MG_ADDW  = 9;
  localparam MG_MULW  = 18;
  localparam MG_SHW   = 4;
  localparam MG_SHMIN = 14;
  localparam MG_SHMAX = 26;
  function [30:0] magic_rom;
    input [4:0] k;
    begin
      case (k)
        5'd3 : magic_rom = {9'd4, 18'd1821, 4'd0};  // A=9 sh=14
        5'd5 : magic_rom = {9'd12, 18'd5243, 4'd3};  // A=25 sh=17
        5'd7 : magic_rom = {9'd24, 18'd2675, 4'd3};  // A=49 sh=17
        5'd9 : magic_rom = {9'd40, 18'd6473, 4'd5};  // A=81 sh=19
        5'd11: magic_rom = {9'd60, 18'd4333, 4'd5};  // A=121 sh=19
        5'd13: magic_rom = {9'd84, 18'd49637, 4'd9};  // A=169 sh=23
        5'd15: magic_rom = {9'd112, 18'd37283, 4'd9};  // A=225 sh=23
        5'd17: magic_rom = {9'd144, 18'd58053, 4'd10};  // A=289 sh=24
        5'd19: magic_rom = {9'd180, 18'd92949, 4'd11};  // A=361 sh=25
        5'd21: magic_rom = {9'd220, 18'd152175, 4'd12};  // A=441 sh=26
        5'd23: magic_rom = {9'd264, 18'd31715, 4'd10};  // A=529 sh=24
        default: magic_rom = {31{1'b0}};
      endcase
    end
  endfunction
  // END GENERATED MAGIC

  localparam MGW = MG_ADDW + MG_MULW + MG_SHW;
  localparam PRW = MG_SHMAX + 8;                     // product bits needed (mean <= 255)
  localparam PW  = PRW - MG_SHMIN;                   // product bits kept (>= MG_SHMIN)

  // ---------------------------------------------------------------- helpers
  function [4:0] ksan;
    input [4:0] k;
    begin
      if (k < 5'd3)        ksan = 5'd3;
      else if (k > MAXK5)  ksan = MAXK5;
      else                 ksan = k | 5'd1;
    end
  endfunction

  // slot of row clamp(j-off, 0, H-1); jm = j mod NS, fl = (j > H-1), fdd = j-(H-1)
  function [4:0] slot_of;
    input [15:0] jj;
    input [4:0]  jmm;
    input        fl;
    input [15:0] fdd;
    input [4:0]  off;
    reg   [4:0]  eff;
    reg   [5:0]  diff;
    begin
      eff  = (fl && (fdd > {11'd0, off})) ? fdd[4:0] : off;
      diff = {1'b0, jmm} - {1'b0, eff};
      if (jj < {11'd0, off}) slot_of = 5'd0;
      else if (diff[5])      slot_of = diff[4:0] + NS5;
      else                   slot_of = diff[4:0];
    end
  endfunction

  // ring address of column clamp(a-off, 0, W-1)
  function [4:0] col_of;
    input [15:0] aa;
    input [5:0]  off;
    input [15:0] wm1;
    reg   [16:0] t;
    begin
      t = {1'b0, aa} - {11'd0, off};
      if (t[16])                 col_of = 5'd0;
      else if (t[15:0] > wm1)    col_of = wm1[4:0];
      else                       col_of = t[4:0];
    end
  endfunction

  // NS:1 byte mux over the line-buffer read data, written as an explicit binary tree
  // (a variable part-select / priority if-chain synthesises ~3x larger in Yosys 0.33).
  // In-place: level l writes element i from elements 2i, 2i+1 (never read again).
  function [7:0] lb_pick;
    input [NS*8-1:0] v;
    input [4:0]      sel;
    reg   [255:0]    t;
    integer l, i;
    begin
      t = {{(256-NS*8){1'b0}}, v};
      for (l = 0; l < 5; l = l + 1)
        for (i = 0; i < (16 >> l); i = i + 1)
          t[i*8 +: 8] = sel[l] ? t[(2*i+1)*8 +: 8] : t[(2*i)*8 +: 8];
      lb_pick = t[7:0];
    end
  endfunction

  // k * v by shift-add (k <= 31), kept out of the DSPs
  function [CSW-1:0] kmul_p;
    input [4:0] k;
    input [7:0] v;
    reg   [CSW-1:0] x;
    begin
      x = {{(CSW-8){1'b0}}, v};
      // balanced adder tree (depth 3) instead of a 5-deep chain
      kmul_p = ((k[0] ? x : {CSW{1'b0}}) + (k[1] ? x << 1 : {CSW{1'b0}}))
             + ((k[2] ? x << 2 : {CSW{1'b0}}) + (k[3] ? x << 3 : {CSW{1'b0}}))
             + (k[4] ? x << 4 : {CSW{1'b0}});
    end
  endfunction

  function [HSW-1:0] kmul_c;
    input [4:0]     k;
    input [CSW-1:0] v;
    reg   [HSW-1:0] x;
    begin
      x = {{(HSW-CSW){1'b0}}, v};
      kmul_c = ((k[0] ? x : {HSW{1'b0}}) + (k[1] ? x << 1 : {HSW{1'b0}}))
             + ((k[2] ? x << 2 : {HSW{1'b0}}) + (k[3] ? x << 3 : {HSW{1'b0}}))
             + (k[4] ? x << 4 : {HSW{1'b0}});
    end
  endfunction

  // ---------------------------------------------------------------- control state
  localparam [1:0] ST_IDLE = 2'd0, ST_PREP = 2'd1, ST_RUN = 2'd2, ST_DRAIN = 2'd3;
  reg  [1:0]  st;

  // shadow config (latched at SOF) and derived values (computed in PREP)
  reg  [15:0] c_wm1, c_hm1;
  reg  [14:0] c_k;                 // 3 x 5 bit
  reg  signed [8:0] c_id;
  reg  [3:0]  rmax;
  reg  [11:0] c_d;                 // 3 x 4 bit, d = R - r
  reg  [17:0] c_soff;              // 3 x 6 bit, d + k (<= 2*MAX_K)
  reg  [15:0] a_end_in, a_end_out, j_last;
  reg  [3*MGW-1:0] c_mg;

  // R = max r, computed from the sanitised cfg while latching (IDLE), used from PREP on
  wire [4:0] ks0 = ksan(cfg_k0);
  wire [4:0] ks1 = ksan(cfg_k1);
  wire [4:0] ks2 = ksan(cfg_k2);
  wire [3:0] r0 = ks0[4:1];
  wire [3:0] r1 = ks1[4:1];
  wire [3:0] r2 = ks2[4:1];
  wire [3:0] rm01  = (r0 > r1) ? r0 : r1;
  wire [3:0] rmx_c = (rm01 > r2) ? rm01 : r2;
  wire [15:0] rmax16 = {12'd0, rmax};

  // sequencer
  reg  [15:0] j, a;
  reg  [4:0]  jm;

  // pipeline valid bits, global advance
  reg  v1, v2, v3, v4, v5, v6;
  reg  v1b;
  wire adv;
  wire pipe_busy = v1 | v1b | v2 | v3 | v4 | v5 | v6;

  wire run     = (st == ST_RUN);
  wire is_col  = (a <= c_wm1);
  wire flush   = (j > c_hm1);
  wire [15:0] fd = j - c_hm1;
  wire need_in = is_col & ~flush;
  wire out_row = (j >= rmax16);
  wire [15:0] a_end = out_row ? a_end_out : a_end_in;
  // short-frame padding: SOF seen inside a frame -> pad the rest with zeros
  reg  pad;
  wire first   = (j == 16'd0) & (a == 16'd0);
  wire sof_in  = s_tvalid & s_tuser & ~first;
  wire pad_eff = pad | sof_in;
  wire fire    = adv & run & (~need_in | pad_eff | s_tvalid);
  wire take    = fire & need_in & ~pad_eff;          // input beat consumed
  wire [7:0] pin = pad_eff ? 8'd0 : s_tdata;
  wire [15:0] x0 = a - rmax16;
  wire out0    = out_row & (a >= rmax16) & (x0 <= c_wm1);
  wire [LAW-1:0] a_lo  = a[LAW-1:0];
  wire [LAW-1:0] lb_ra = is_col ? a_lo : {LAW{1'b0}};
  wire lb_we   = fire & need_in;

  assign s_tready = (run & adv & need_in & ~pad_eff) | ((st == ST_IDLE) & ~s_tuser);

  wire [15:0] w_san = (cfg_w == 16'd0) ? 16'd1 : ((cfg_w > MAXW16) ? MAXW16 : cfg_w);
  wire [15:0] h_san = (cfg_h == 16'd0) ? 16'd1 : ((cfg_h > MAXH16) ? MAXH16 : cfg_h);
  wire [15:0] aeo   = c_wm1 + rmax16;

  integer wi;
  always @(posedge clk) begin
    if (!rst_n) begin
      st  <= ST_IDLE;
      j   <= 16'd0;
      a   <= 16'd0;
      jm  <= 5'd0;
      pad <= 1'b0;
      err_short_frame <= 1'b0;
      err_tlast       <= 1'b0;
    end else begin
      err_short_frame <= fire & need_in & sof_in & ~pad;
      err_tlast       <= take & (s_tlast ^ (a == c_wm1));
      if (fire & need_in & sof_in) pad <= 1'b1;
      if (st == ST_PREP) pad <= 1'b0;
      case (st)
        ST_IDLE: if (s_tvalid && s_tuser) begin
          c_wm1 <= w_san - 16'd1;
          c_hm1 <= h_san - 16'd1;
          c_k   <= {ks2, ks1, ks0};
          rmax  <= rmx_c;
          c_id  <= cfg_idelta;
          st    <= ST_PREP;
        end
        ST_PREP: begin
          for (wi = 0; wi < 3; wi = wi + 1) begin
            c_d[wi*4 +: 4]    <= rmax - c_k[wi*5+1 +: 4];
            c_soff[wi*6 +: 6] <= {2'b00, rmax - c_k[wi*5+1 +: 4]} + {1'b0, c_k[wi*5 +: 5]};
            c_mg[wi*MGW +: MGW] <= magic_rom(c_k[wi*5 +: 5]);
          end
          a_end_in  <= (c_wm1 < 16'd2) ? 16'd2 : c_wm1;
          a_end_out <= (aeo < 16'd2) ? 16'd2 : aeo;
          j_last    <= c_hm1 + rmax16;
          j  <= 16'd0;
          a  <= 16'd0;
          jm <= 5'd0;
          st <= ST_RUN;
        end
        ST_RUN: if (fire) begin
          if (a == a_end) begin
            a  <= 16'd0;
            j  <= j + 16'd1;
            jm <= (jm == NS5 - 5'd1) ? 5'd0 : jm + 5'd1;
            if (j == j_last) st <= ST_DRAIN;
          end else begin
            a <= a + 16'd1;
          end
        end
        default: if (!pipe_busy) st <= ST_IDLE;   // ST_DRAIN
      endcase
    end
  end

  // ---------------------------------------------------------------- T0 -> T1
  reg  [7:0]  p1;
  reg  [15:0] a1;
  reg         col1, init1, out1;
  reg  [14:0] asel1, ssel1;        // 3 x 5 bit slot selects
  reg  [2:0]  acur1;
  reg  [4:0]  csel1;
  reg  [LAW-1:0] ra1;

  wire [14:0] asel0, ssel0;
  wire [2:0]  acur0;
  genvar gw;
  generate
    for (gw = 0; gw < 3; gw = gw + 1) begin : g_sel
      wire [4:0] doff = {1'b0, c_d[gw*4 +: 4]};
      assign asel0[gw*5 +: 5] = slot_of(j, jm, flush, fd, doff);
      assign ssel0[gw*5 +: 5] = slot_of(j, jm, flush, fd, c_soff[gw*6 +: 5]);
      assign acur0[gw] = (doff == 5'd0) & ~flush;
    end
  endgenerate
  wire [4:0] csel0 = slot_of(j, jm, 1'b0, 16'd0, {1'b0, rmax});

  always @(posedge clk) begin
    if (!rst_n) v1 <= 1'b0;
    else if (adv) v1 <= fire;
    if (adv && fire) begin
      p1    <= pin;
      a1    <= a;
      col1  <= is_col;
      init1 <= (j == 16'd0);
      out1  <= out0;
      asel1 <= asel0;
      ssel1 <= ssel0;
      acur1 <= acur0;
      csel1 <= csel0;
      ra1   <= lb_ra;
    end
  end

  // line buffer: NS row slots (slot = row mod NS), all read at the same column. Four slots
  // share one 32-bit wide RAM (byte-lane write enables) -> NS/4 DP16KD in 512x36 mode.
  wire [NS*8-1:0] lbq;
  genvar gs;
  generate
    for (gs = 0; gs < NS / 4; gs = gs + 1) begin : g_lb
      localparam [2:0] GRP = gs;
      reg [31:0] mem [0:MAX_W-1];
      reg [31:0] q;
      always @(posedge clk) begin
        if (lb_we && (jm[4:2] == GRP)) begin
          if (jm[1:0] == 2'd0) mem[a_lo][7:0]   <= pin;
          if (jm[1:0] == 2'd1) mem[a_lo][15:8]  <= pin;
          if (jm[1:0] == 2'd2) mem[a_lo][23:16] <= pin;
          if (jm[1:0] == 2'd3) mem[a_lo][31:24] <= pin;
        end
        if (adv) q <= mem[lb_ra];
      end
      assign lbq[gs*32 +: 32] = q;
    end
  endgenerate

  // column-sum RAM (3 windows packed), read at T1, written at T2 (stage 1 -> 1b -> 2)
  reg  [3*CSW-1:0] csm [0:MAX_W-1];
  reg  [3*CSW-1:0] csq;
  wire [3*CSW-1:0] csn;
  reg  [15:0] a2;
  reg         col2;
  wire cs_we = adv & v2 & col2;
  always @(posedge clk) begin
    if (cs_we) csm[a2[LAW-1:0]] <= csn;
    if (adv) csq <= csm[ra1];
  end

  // ---------------------------------------------------------------- T1 -> T1b
  // (DP16KD clock-to-out is slow: register the raw line-buffer words first)
  reg  [NS*8-1:0]  lbr;
  reg  [7:0]       p1b;
  reg  [15:0]      a1b;
  reg              col1b, init1b, out1b;
  reg  [14:0]      asel1b, ssel1b;
  reg  [2:0]       acur1b;
  reg  [4:0]       csel1b;
  always @(posedge clk) begin
    if (!rst_n) v1b <= 1'b0;
    else if (adv) v1b <= v1;
    if (adv && v1) begin
      lbr    <= lbq;
      p1b    <= p1;
      a1b    <= a1;
      col1b  <= col1;
      init1b <= init1;
      out1b  <= out1;
      asel1b <= asel1;
      ssel1b <= ssel1;
      acur1b <= acur1;
      csel1b <= csel1;
    end
  end

  // ---------------------------------------------------------------- T1b -> T2
  reg  [7:0]  cen2;
  reg  [26:0] dif2;                // 3 x 9: add row - sub row (signed)
  reg  [3*CSW-1:0] kp2;            // 3 x k*p (init step)
  reg  [3*CSW-1:0] cs2;
  reg         init2, out2;

  wire [7:0] cen1 = lb_pick(lbr, csel1b);
  always @(posedge clk) begin
    if (!rst_n) v2 <= 1'b0;
    else if (adv) v2 <= v1b;
    if (adv && v1b) begin
      cen2  <= cen1;
      cs2   <= csq;
      a2    <= a1b;
      col2  <= col1b;
      init2 <= init1b;
      out2  <= out1b;
    end
  end

  generate
    for (gw = 0; gw < 3; gw = gw + 1) begin : g_mux
      wire [7:0] addp = lb_pick(lbr, asel1b[gw*5 +: 5]);
      wire [7:0] subp = lb_pick(lbr, ssel1b[gw*5 +: 5]);
      wire [8:0] dif1 = {1'b0, (acur1b[gw] ? p1b : addp)} - {1'b0, subp};
      wire [CSW-1:0] kp1 = kmul_p(c_k[gw*5 +: 5], p1b);
      always @(posedge clk) begin
        if (adv && v1b) begin
          dif2[gw*9 +: 9]     <= dif1;
          kp2[gw*CSW +: CSW]  <= kp1;
        end
      end
    end
  endgenerate

  // ---------------------------------------------------------------- T2 -> T3 -> T4
  reg  [7:0]  cen_ring [0:31];
  reg  [4:0]  hcen3;
  reg  [7:0]  src4;
  reg  [14:0] hadd3, hsub3;
  reg  [2:0]  binit3, binit4;
  reg         out3, out4;
  wire        ring_we = adv & v2 & col2;
  wire [4:0]  hcen2   = col_of(a2, {2'b00, rmax}, c_wm1);
  wire [3*CSW-1:0] radd4, rsub4;
  wire [3*HSW-1:0] kcs4;

  always @(posedge clk) begin
    if (!rst_n) begin
      v3 <= 1'b0;
      v4 <= 1'b0;
    end else if (adv) begin
      v3 <= v2;
      v4 <= v3;
    end
    if (adv && v2) begin
      hcen3 <= hcen2;
      out3  <= out2;
    end
    if (adv && v3) begin
      binit4 <= binit3;
      out4   <= out3;
    end
    if (ring_we) cen_ring[a2[4:0]] <= cen2;
    if (adv) src4 <= cen_ring[hcen3];
  end

  generate
    for (gw = 0; gw < 3; gw = gw + 1) begin : g_win
      wire [4:0] kk = c_k[gw*5 +: 5];
      wire [3:0] dd = c_d[gw*4 +: 4];
      // T2: new column sum
      wire [CSW-1:0] cso = cs2[gw*CSW +: CSW];
      assign csn[gw*CSW +: CSW] = init2 ? kp2[gw*CSW +: CSW]
                                        : cso + {{(CSW-9){dif2[gw*9+8]}}, dif2[gw*9 +: 9]};
      // cs(0) of the current step (T2 -> T3) and k*cs(0) (T3 -> T4), for the b <= 0 init
      reg [CSW-1:0] cs0_3;
      reg [HSW-1:0] kc4;
      wire [HSW-1:0] kc3 = kmul_c(kk, cs0_3);
      // ring of this row's column sums, two sync read ports
      reg [CSW-1:0] ring [0:31];
      reg [CSW-1:0] qa, qs;
      wire [4:0] hadd2 = col_of(a2, {2'b00, dd}, c_wm1);
      wire [4:0] hsub2 = col_of(a2, c_soff[gw*6 +: 6], c_wm1);
      always @(posedge clk) begin
        if (ring_we) ring[a2[4:0]] <= csn[gw*CSW +: CSW];
        if (adv) begin
          qa <= ring[hadd3[gw*5 +: 5]];
          qs <= ring[hsub3[gw*5 +: 5]];
        end
        if (adv && v2 && col2 && (a2 == 16'd0)) cs0_3 <= csn[gw*CSW +: CSW];
        if (adv) kc4 <= kc3;
        if (adv && v2) begin
          hadd3[gw*5 +: 5] <= hadd2;
          hsub3[gw*5 +: 5] <= hsub2;
          binit3[gw]       <= (a2 <= {12'd0, dd});
        end
      end
      assign radd4[gw*CSW +: CSW] = qa;
      assign rsub4[gw*CSW +: CSW] = qs;
      assign kcs4[gw*HSW +: HSW]  = kc4;
    end
  endgenerate

  // ---------------------------------------------------------------- T4 -> T5 -> T6
  reg  [3*HSW-1:0] s5;             // running box sums (= T5 operand)
  reg  [7:0]       src5, src6;
  reg              out5, out6;
  reg  [3*PW-1:0]  prod6;

  always @(posedge clk) begin
    if (!rst_n) begin
      v5 <= 1'b0;
      v6 <= 1'b0;
    end else if (adv) begin
      v5 <= v4;
      v6 <= v5;
    end
    if (adv && v4) begin
      src5 <= src4;
      out5 <= out4;
    end
    if (adv && v5) begin
      src6 <= src5;
      out6 <= out5;
    end
  end

  wire [2:0] bits6;
  wire signed [10:0] thr = $signed({3'b000, src6}) + $signed({{2{c_id[8]}}, c_id});
  generate
    for (gw = 0; gw < 3; gw = gw + 1) begin : g_mean
      wire [CSW-1:0]      ra  = radd4[gw*CSW +: CSW];
      wire [CSW-1:0]      rs  = rsub4[gw*CSW +: CSW];
      wire [HSW-1:0]      sc  = s5[gw*HSW +: HSW];
      wire [HSW-1:0]      sn  = binit4[gw] ? kcs4[gw*HSW +: HSW]
                                           : sc + {{(HSW-CSW){1'b0}}, ra}
                                                - {{(HSW-CSW){1'b0}}, rs};
      wire [MG_ADDW-1:0]  madd = c_mg[gw*MGW + MG_MULW + MG_SHW +: MG_ADDW];
      wire [MG_MULW-1:0]  mmul = c_mg[gw*MGW + MG_SHW +: MG_MULW];
      wire [MG_SHW-1:0]   msh  = c_mg[gw*MGW +: MG_SHW];
      wire [HSW-1:0]      sa   = sc + {{(HSW-MG_ADDW){1'b0}}, madd};
      // Only product bits [MG_SHMAX+7 : MG_SHMIN] can reach the 8-bit mean (mean <= 255 for
      // every reachable S, exhaustive check in scripts/gen_athresh_magic.py); the product is
      // computed mod 2^PRW and the bits below MG_SHMIN are dropped.
      /* verilator lint_off UNUSEDSIGNAL */
      wire [PRW-1:0]      prod = {{(PRW-HSW){1'b0}}, sa} * {{(PRW-MG_MULW){1'b0}}, mmul};
      /* verilator lint_on UNUSEDSIGNAL */
      wire [PW-1:0]       pr6  = prod6[gw*PW +: PW];
      // mean = pr6 >> msh (msh = sh - MG_SHMIN <= 12), logarithmic, 8 result bits only
      wire [22:0]         m0   = {{(23-PW){1'b0}}, pr6};
      wire [14:0]         m1   = msh[3] ? m0[22:8] : m0[14:0];
      wire [10:0]         m2   = msh[2] ? m1[14:4] : m1[10:0];
      wire [8:0]          m3   = msh[1] ? m2[10:2] : m2[8:0];
      wire [7:0]          mean = msh[0] ? m3[8:1]  : m3[7:0];
      always @(posedge clk) begin
        if (adv && v4) s5[gw*HSW +: HSW] <= sn;
        if (adv && v5) prod6[gw*PW +: PW] <= prod[PRW-1:MG_SHMIN];
      end
      // bit = src - mean <= -idelta  <=>  src + idelta <= mean
      assign bits6[gw] = thr[10] | ({2'b00, mean} >= thr[9:0]);
    end
  endgenerate

  // ---------------------------------------------------------------- output (skid buffer)
  reg  [15:0] ox, oy;
  wire o_in_v = v6 & out6;
  wire o_take = adv & o_in_v;
  wire [34:0] o_in_d = {bits6, ox, oy};
  wire o_sof = (ox == 16'd0) & (oy == 16'd0);
  wire o_eof = (ox == c_wm1) & (oy == c_hm1);

  reg         mv, skv;
  reg  [36:0] md, skd;
  assign adv = ~skv;

  always @(posedge clk) begin
    if (!rst_n) begin
      mv  <= 1'b0;
      skv <= 1'b0;
      ox  <= 16'd0;
      oy  <= 16'd0;
    end else begin
      if (!mv || m_ready) begin
        if (skv) begin
          mv  <= 1'b1;
          md  <= skd;
          skv <= 1'b0;
        end else begin
          mv <= o_in_v;
          if (o_in_v) md <= {o_in_d, o_sof, o_eof};
        end
      end else if (o_take) begin
        skv <= 1'b1;
        skd <= {o_in_d, o_sof, o_eof};
      end
      if (o_take) begin
        if (ox == c_wm1) begin
          ox <= 16'd0;
          oy <= (oy == c_hm1) ? 16'd0 : oy + 16'd1;
        end else begin
          ox <= ox + 16'd1;
        end
      end
    end
  end

  assign m_valid = mv;
  assign m_bits  = md[36:34];
  assign m_x     = md[33:18];
  assign m_y     = md[17:2];
  assign m_sof   = md[1];
  assign m_eof   = md[0];

endmodule

`default_nettype wire
