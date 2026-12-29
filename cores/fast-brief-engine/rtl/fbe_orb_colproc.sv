// fbe_orb_colproc -- per-keypoint column processor of fbe_orb_desc (pass 1).
//
// Consumes the 35 raw patch columns of one keypoint, one per cycle on CONSECUTIVE cycles, in order
// c = 0..34 (column x-17+c; byte k of a column = raw pixel at row y+17-k), and produces
//   * the ORB intensity-centroid moments over the radius-15 ORB disk (umax table), unsmoothed:
//       m10 = sum u*I(x+u, y+v),  m01 = sum v*I(x+u, y+v),  |v| <= VMAX[|u|]
//   * the 31 columns of the 5x5-binomial smoothed patch (exact brief_golden rounding,
//     s = (sum k_i k_j I + 128) >> 8), written to the patch store:
//       pwa = dx+15, pwd byte (dy+15) = s(x+dx, y+dy)
//
// Smoothing uses (1,1)^4 = (1,4,6,4,1) cascades of 2-input adders (they map to ECP5 carry chains;
// a direct 5-operand sum becomes a LUT carry-save tree, ~2x the logic):
//   horizontal: 4 pipelined stages along the column stream, x_i(t) = x_{i-1}(t-1) + x_{i-1}(t-2)
//               (free running; only the tags carry validity), centre column = stream column - 2
//   vertical  : 4 cascaded stages across the 35 rows of one column (register after stage 2),
//               then + 128 >> 8.
// Moments: per column S0(u) = sum_v I, S1(u) = sum_v v*I (bit-plane sums of I(v) - I(-v)), as
// registered trees of 2-input adders; accumulators T = sum S0, Z = sum_{j<30} T_j, M01 = sum S1 and
//   m10 = sum_{j=0..30} (j-15) S0_j = 15*T - Z     (no multiplier)
//
// Latency: column c presented at cycle t (cvalid) -> patch column c-4 in pwe/pwa/pwd at t+7;
// mdone = 2 cycles after the last patch write (column 30); m10/m01 stay valid until the next start.
`default_nettype none
module fbe_orb_colproc (
  input  wire                clk,
  input  wire                rst_n,
  input  wire                clr,
  input  wire                start,     // pulse: new keypoint (clears accumulators), before column 0
  input  wire                cvalid,    // column valid (RAM output register holds column cidx)
  input  wire [5:0]          cidx,      // 0..34
  input  wire [279:0]        col,       // raw column (RAM output register)
  output reg                 pwe,
  output reg  [4:0]          pwa,
  output reg  [247:0]        pwd,
  output reg                 mdone,     // m10/m01 valid (pulse)
  output reg  signed [23:0]  m10,
  output reg  signed [23:0]  m01
);
  /* verilator lint_off UNUSEDPARAM */
`include "orb_steer_rom.svh"
  /* verilator lint_on UNUSEDPARAM */

  wire clr_any = !rst_n || clr;

  // ------------------------------------------------------------ stage B (t+1)
  reg          vb;
  reg  [5:0]   cb;
  reg  [279:0] colb;
  wire [5:0]   ua = (cidx >= 6'd17) ? cidx - 6'd17 : 6'd17 - cidx;   // |u| of column cidx
  reg  [15:0]  mk;       // disk row mask: mk[v] = (v <= VMAX[|u|])
  reg          momb;     // column is inside the disk (|u| <= 15)
  wire [3:0]   vmx = ORB_VMAX[{ua[3:0], 2'b00} +: 4];
  integer m;
  reg  [15:0]  mk_n;
  always @(*) begin
    for (m = 0; m < 16; m = m + 1) mk_n[m] = (m[3:0] <= vmx);
  end
  always @(posedge clk) begin
    if (clr_any) vb <= 1'b0;
    else         vb <= cvalid;
    cb   <= cidx;
    colb <= col;
    momb <= (ua <= 6'd15);
    mk   <= mk_n;
  end

  // ------------------------------------------------------------ smoothing tags
  // stream column cb in colb at cycle T -> horizontal sum centred at cb-2 in x4 at T+4,
  // y2 register at T+5, smoothed column (patch column cb-4) in pwd/pwa/pwe at T+6.
  reg [4:0]  tv_s;       // valid pipeline (patch column exists: cb >= 4)
  reg [24:0] tc_s;       // patch column index pipeline (5 x 5 bits)
  always @(posedge clk) begin
    if (clr_any) tv_s <= 5'd0;
    else         tv_s <= {tv_s[3:0], vb && (cb >= 6'd4)};
    tc_s <= {tc_s[19:0], cb[4:0] - 5'd4};
  end

  // ------------------------------------------------------------ horizontal cascade (35 rows)
  reg  [35*8-1:0]  c1;            // colb delayed 1
  reg  [35*9-1:0]  x1, x1p;
  reg  [35*10-1:0] x2, x2p;
  reg  [35*11-1:0] x3, x3p;
  reg  [35*12-1:0] x4;            // row k at [12k +: 12]
  integer k;
  always @(posedge clk) begin
    c1  <= colb;
    x1p <= x1;
    x2p <= x2;
    x3p <= x3;
    for (k = 0; k < 35; k = k + 1) begin
      // + 1 here = + 8 per x4 row = + 128 after the vertical cascade (rounding bias, carry-in)
      x1[9*k +: 9]   <= {1'b0, colb[8*k +: 8]} + {1'b0, c1[8*k +: 8]} + 9'd1;
      x2[10*k +: 10] <= {1'b0, x1[9*k +: 9]}   + {1'b0, x1p[9*k +: 9]};
      x3[11*k +: 11] <= {1'b0, x2[10*k +: 10]} + {1'b0, x2p[10*k +: 10]};
      x4[12*k +: 12] <= {1'b0, x3[11*k +: 11]} + {1'b0, x3p[11*k +: 11]};
    end
  end

  // ------------------------------------------------------------ vertical cascade
  reg  [34*13-1:0] y1;
  reg  [33*14-1:0] y2_n, y2;
  reg  [32*15-1:0] y3;
  reg  [31*16-1:0] y4;
  reg  [247:0]     sm_n;
  always @(*) begin
    for (k = 0; k < 34; k = k + 1)
      y1[13*k +: 13] = {1'b0, x4[12*k +: 12]} + {1'b0, x4[12*(k+1) +: 12]};
    for (k = 0; k < 33; k = k + 1)
      y2_n[14*k +: 14] = {1'b0, y1[13*k +: 13]} + {1'b0, y1[13*(k+1) +: 13]};
  end
  always @(posedge clk) y2 <= y2_n;
  always @(*) begin
    for (k = 0; k < 32; k = k + 1)
      y3[15*k +: 15] = {1'b0, y2[14*k +: 14]} + {1'b0, y2[14*(k+1) +: 14]};
    for (k = 0; k < 31; k = k + 1)
      y4[16*k +: 16] = {1'b0, y3[15*k +: 15]} + {1'b0, y3[15*(k+1) +: 15]};
    // y4[k] = vertical sum centred at column byte k+2 (+128 bias from x1); patch row p <-> byte
    // 32-p -> k = 30-p.  s = y4 >> 8  (y4 <= 16*8*511 = 65408 < 2^16)
    for (k = 0; k < 31; k = k + 1)
      sm_n[8*k +: 8] = y4[16*(30-k) + 8 +: 8];
  end

  always @(posedge clk) begin
    if (clr_any) pwe <= 1'b0;
    else         pwe <= tv_s[4];
    pwa <= tc_s[24:20];
    pwd <= sm_n;
  end

  // ------------------------------------------------------------ moments
  // Per column u (stage B mask mk[v] = (v <= VMAX[|u|]) for |u| <= 15, else 0):
  //   S0(u) = I(0) + sum_{v=1..15} mk[v]*(I(v) + I(-v))
  //   S1(u) = sum_{v=1..15} mk[v]*v*(I(v) - I(-v)) = sum_b 2^b * P_b,  P_b = sum_{v: bit b of v} d_v
  // Every adder level is registered (2-input adders -> carry chains; no carry-save LUT trees).
  // Stages: C (T+1) pair sums / differences, D, E, F trees, G, H combine; accumulate at the end of H.
  reg [5:0]  mv;         // tag valid pipeline C..H
  reg [35:0] mj;         // tag j = cb - 2 pipeline (6 bits per stage)
  always @(posedge clk) begin
    if (clr_any) mv <= 6'd0;
    else         mv <= {mv[4:0], vb && momb};
    mj <= {mj[29:0], cb - 6'd2};
  end

  // stage C: masked pair sums a_v (9 bit) and differences d_v (9 bit two's complement)
  reg [16*9-1:0] ca;     // v = 0..15
  reg [16*9-1:0] cd;     // v = 1..15 (entry 0 = 0)
  integer v, q, b;
  always @(posedge clk) begin
    ca[8:0] <= {1'b0, colb[8*17 +: 8]};
    cd[8:0] <= 9'd0;
    for (v = 1; v < 16; v = v + 1) begin
      ca[9*v +: 9] <= mk[v] ? ({1'b0, colb[8*(17-v) +: 8]} + {1'b0, colb[8*(17+v) +: 8]}) : 9'd0;
      cd[9*v +: 9] <= mk[v] ? ({1'b0, colb[8*(17-v) +: 8]} - {1'b0, colb[8*(17+v) +: 8]}) : 9'd0;
    end
  end

  // plane members: plane b = the 8 values v in 1..15 with bit b set (ascending), entry (b, i)
  // at [4*(8b+i) +: 4]
  localparam [127:0] PMV = {4'd15, 4'd14, 4'd13, 4'd12, 4'd11, 4'd10, 4'd9, 4'd8,     // b = 3
                            4'd15, 4'd14, 4'd13, 4'd12, 4'd7,  4'd6,  4'd5, 4'd4,     // b = 2
                            4'd15, 4'd14, 4'd11, 4'd10, 4'd7,  4'd6,  4'd3, 4'd2,     // b = 1
                            4'd15, 4'd13, 4'd11, 4'd9,  4'd7,  4'd5,  4'd3, 4'd1};    // b = 0

  // stage D: S0 16 -> 8 (10 bit); S1 per plane 8 -> 4 (13 bit signed)
  reg [8*10-1:0]  d0;
  reg [16*13-1:0] d1;    // plane b, pair q at [13*(4b+q) +: 13]
  always @(posedge clk) begin
    for (q = 0; q < 8; q = q + 1)
      d0[10*q +: 10] <= {1'b0, ca[9*(2*q) +: 9]} + {1'b0, ca[9*(2*q+1) +: 9]};
    for (b = 0; b < 4; b = b + 1)
      for (q = 0; q < 4; q = q + 1)
        d1[13*(4*b+q) +: 13] <= {{4{cd[9*PMV[4*(8*b+2*q) +: 4] + 8]}},   cd[9*PMV[4*(8*b+2*q) +: 4] +: 9]}
                              + {{4{cd[9*PMV[4*(8*b+2*q+1) +: 4] + 8]}}, cd[9*PMV[4*(8*b+2*q+1) +: 4] +: 9]};
  end

  // stage E: S0 8 -> 4 (11 bit); S1 per plane 4 -> 2
  reg [4*11-1:0] e0;
  reg [8*13-1:0] e1;
  always @(posedge clk) begin
    for (q = 0; q < 4; q = q + 1)
      e0[11*q +: 11] <= {1'b0, d0[10*(2*q) +: 10]} + {1'b0, d0[10*(2*q+1) +: 10]};
    for (b = 0; b < 4; b = b + 1)
      for (q = 0; q < 2; q = q + 1)
        e1[13*(2*b+q) +: 13] <= d1[13*(4*b+2*q) +: 13] + d1[13*(4*b+2*q+1) +: 13];
  end

  // stage F: S0 4 -> 2 (12 bit); S1 per plane 2 -> 1 (P_b)
  reg [2*12-1:0] f0;
  reg [4*13-1:0] f1;
  always @(posedge clk) begin
    for (q = 0; q < 2; q = q + 1)
      f0[12*q +: 12] <= {1'b0, e0[11*(2*q) +: 11]} + {1'b0, e0[11*(2*q+1) +: 11]};
    for (b = 0; b < 4; b = b + 1)
      f1[13*b +: 13] <= e1[13*(2*b) +: 13] + e1[13*(2*b+1) +: 13];
  end

  // stage G: S0 2 -> 1 (13 bit); S1: g_a = P0 + 2 P1, g_b = P2 + 2 P3  (17 bit signed)
  reg [12:0] g0;
  reg [16:0] ga;
  /* verilator lint_off UNUSEDSIGNAL */
  reg [16:0] gb;         // |gb| < 2^14: [16:15] are sign copies, dropped by the << 2
  /* verilator lint_on UNUSEDSIGNAL */
  always @(posedge clk) begin
    g0 <= {1'b0, f0[11:0]} + {1'b0, f0[23:12]};
    ga <= {{4{f1[12]}}, f1[12:0]}  + {{3{f1[25]}}, f1[25:13], 1'b0};
    gb <= {{4{f1[38]}}, f1[38:26]} + {{3{f1[51]}}, f1[51:39], 1'b0};
  end

  // stage H: S1 = g_a + 4 g_b
  reg [12:0] s0h;
  reg [16:0] s1h;
  always @(posedge clk) begin
    s0h <= g0;
    s1h <= ga + {gb[14:0], 2'b00};
  end
  wire       vd_m = mv[5];
  wire [5:0] jd   = mj[35:30];

  // ------------------------------------------------------------ accumulators
  reg  [17:0] acc_t;     // sum S0 (<= 749*255)
  reg  [22:0] acc_z;     // sum_{j<30} T_j
  reg  signed [23:0] acc_m01;
  wire [17:0] t_new = acc_t + {5'd0, s0h};
  always @(posedge clk) begin
    if (start) begin
      acc_t   <= 18'd0;
      acc_z   <= 23'd0;
      acc_m01 <= 24'sd0;
    end else if (vd_m) begin
      acc_t   <= t_new;
      if (jd <= 6'd29) acc_z <= acc_z + {5'd0, t_new};
      acc_m01 <= acc_m01 + {{7{s1h[16]}}, s1h};
    end
  end

  // ------------------------------------------------------------ final
  // m10 = 15*T - Z; mdone two cycles after the last patch column (all moments long done)
  reg last_w;
  always @(posedge clk) begin
    if (clr_any) begin
      last_w <= 1'b0;
      mdone  <= 1'b0;
    end else begin
      last_w <= tv_s[4] && (tc_s[24:20] == 5'd30);
      mdone  <= last_w;
    end
    m10 <= $signed({2'b00, acc_t, 4'b0000}) - $signed({6'd0, acc_t}) - $signed({1'b0, acc_z});
    m01 <= acc_m01;
  end
endmodule
`default_nettype wire
