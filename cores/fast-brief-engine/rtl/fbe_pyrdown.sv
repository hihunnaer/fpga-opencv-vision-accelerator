// fbe_pyrdown -- pixel-clocked 2x pyramid downsampler, bit-exact to cv2.pyrDown
// (8U, BORDER_REFLECT_101) == model/pyr_golden.pyr_down (docs/spec_v2.md section 2).
//
//   out(xo, yo) = (sum_{i,j} k_i k_j I(refl(2xo+j-2), refl(2yo+i-2)) + 128) >> 8,
//   k = [1 4 6 4 1], output size ((W+1)/2, (H+1)/2).
//
// Input: the level-l padded raster (pin bus, docs/spec.md section 2): Wp = W+16,
// Hp = H+1, virtual pixels (x >= W or y >= H) carry 0.  Every register updates only
// on `adv`, so the output is a pure function of the pin sequence.
//
// Datapath (separable, exact: full-precision integer sums, ONE rounding at the end):
//   S1  4-line raw line buffer (fbe_brief_linebuf: one 4x8-bit-wide simple dual-port
//       RAM, read one pin ahead + re-registered -> DP16KD, outputs are FFs).
//       After the adv of pin (x, y): taps t0..t4 = column x of rows y, y-1, .., y-4.
//       Row/column mode flags of the pin are registered alongside.
//   S2  vertical reflect selection + pair sums  VA = Rm2+Rp2, VB = Rm1+Rp1, VC = R0
//   S3  V = VA + 4 VB + 6 VC  (12 bit, <= 4080); 4-deep shift register of V gives the
//       horizontal taps h0 = V(x), h1 = V(x-1), .., h4 = V(x-4)
//   S4  horizontal reflect selection + pair sums  HA, HB, HC
//   S5  po_pix = (HA + 4 HB + 6 HC + 128) >> 8   (sum <= 65408, 16 bit)
//
// When each output is produced (vertical: only ONE virtual row exists):
//   * output rows: the pass of input row y produces output row yo = (y-1)>>1 iff
//       (y even and 2 <= y <= H)   -> centre row cy = y-2 (window rows y-4 .. y)
//       or (y == H and H odd)      -> centre row cy = y-1 = H-1 (window rows H-3 .. H-1,
//                                     the rows below are reflections, already seen)
//     so the last output row is always produced during the virtual row y = H.
//   * output columns: at input column x even, 2 <= x <= W+1 (centre cx = x-2,
//     xo = x/2-1).  x = W+1 lies in the 16 virtual columns; no column trick needed.
//   * reflect: top (y == 2) / left (x == 2), bottom (y == H) / right (x == W or W+1)
//     replace the out-of-range taps (see the S2/S4 tables below); stale line-buffer
//     rows (previous frame / virtual columns) are never selected.
//   * latency: the output of input pin p (the pin with x = cx+2 in its producing row)
//     is in po_* after the adv of pin p+LAT (LAT = 4), i.e. a consumer that samples
//     po_* on adv cycles sees it at the adv of pin p+LAT+1.  The latest output of a
//     row is sampled at column W+6 <= Wp-1, so every output of a frame is presented
//     within that frame's own pins (no flush pins needed).
//   * contract for the consumer: push {po_pix, po_x, po_y} on cycles with
//     adv && po_valid.  Each output pixel is presented exactly once, raster order.
//
// Minimum size: W >= 2 and H >= 2 (W or H == 1 would need left+right reflect of the
// same tap; cv2 maps everything to index 0 there -- not supported, asserted in sim).
// Maximum: W <= MAX_W.
// cfg_w / cfg_h are registered internally every cycle: they must be stable from at
// least one cycle before the first adv of a frame (the pin-bus clr pulse guarantees it).
// clr: synchronous, clears the output-valid pipeline (stale outputs of an aborted frame
// are never presented).
`default_nettype none

module fbe_pyrdown #(
  parameter MAX_W = 1280,
  parameter PADX  = 16
) (
  input  wire        clk,
  input  wire        rst_n,
  input  wire        clr,
  input  wire        adv,
  input  wire [7:0]  pix,
  input  wire [10:0] px,
  input  wire [10:0] py,
  input  wire [10:0] cfg_w,     // level-l width  W
  input  wire [10:0] cfg_h,     // level-l height H
  output reg         po_valid,  // registered, updated on adv
  output reg  [7:0]  po_pix,
  output reg  [10:0] po_x,
  output reg  [10:0] po_y
);
  /* verilator lint_off UNUSEDPARAM */
  localparam integer LAT   = 4;            // pins from input pin to po_* update (doc/export)
  /* verilator lint_on UNUSEDPARAM */
  localparam integer DEPTH = MAX_W + PADX;
  localparam integer AW    = $clog2(DEPTH);

  // ---------------------------------------------------------------- frame constants
  reg [10:0] k_wpm1;   // Wp-1 (read-ahead wrap)
  reg [10:0] k_w;      // W
  reg [10:0] k_wp1;    // W+1
  reg [10:0] k_h;      // H
  always @(posedge clk) begin
    k_wpm1 <= cfg_w + PADX - 1;
    k_w    <= cfg_w;
    k_wp1  <= cfg_w + 11'd1;
    k_h    <= cfg_h;
  end

  // ---------------------------------------------------------------- S1: line buffer
  /* verilator lint_off UNUSEDSIGNAL */
  wire [10:0] raddr_n = (px == k_wpm1) ? 11'd0 : px + 11'd1;   // column of the next pin
  /* verilator lint_on UNUSEDSIGNAL */
  wire [39:0] taps;    // [8k +: 8] = row y-k, column x of the last adv'd pin

  fbe_brief_linebuf #(.DW(8), .N(4), .DEPTH(DEPTH), .AW(AW)) u_lb (
    .clk  (clk),
    .en   (adv),
    .addr (px[AW-1:0]),
    .raddr(raddr_n[AW-1:0]),
    .din  (pix),
    .dout (taps)
  );

  // per-pin flags (computed from the pin coordinates, registered with the taps)
  wire in_last  = (py == k_h);
  wire in_rout  = (!py[0] && (py >= 11'd2) && (py <= k_h)) || in_last;
  wire in_cout  = (!px[0] && (px >= 11'd2) && (px <= k_wp1));

  reg        s1_v, s1_out;
  reg        s1_top, s1_bot2, s1_odd;     // vertical mode
  reg        s1_left, s1_r1, s1_r2;       // horizontal mode
  reg [9:0]  s1_ox, s1_oy;

  always @(posedge clk) begin
    if (!rst_n || clr) begin
      s1_v <= 1'b0;
    end else if (adv) begin
      s1_v <= 1'b1;
    end
  end

  always @(posedge clk) begin
    if (adv) begin
      s1_out  <= in_rout && in_cout;
      s1_top  <= (py == 11'd2);
      s1_bot2 <= in_last && !k_h[0];          // y == H, H even: cy = H-2
      s1_odd  <= in_last &&  k_h[0];          // y == H, H odd : cy = H-1
      s1_left <= (px == 11'd2);
      s1_r1   <= (px == k_wp1);               // cx = W-1
      s1_r2   <= (px == k_w);                 // cx = W-2 (only an output column if W even)
      s1_ox   <= px[10:1] - 10'd1;
      s1_oy   <= py[10:1] - {9'd0, !py[0]};   // (y-1)>>1
    end
  end

  // ---------------------------------------------------------------- S2: vertical select
  // taps t_k = row y-k.  Window rows (d = -2..2 around cy):
  //   normal  (cy = y-2)          : Rm2 t4  Rm1 t3  R0 t2  Rp1 t1  Rp2 t0
  //   top     (y == 2, cy = 0)    : Rm2 t0  Rm1 t1             (rows -2,-1 -> 2,1)
  //   bot2    (y == H even)       :                   Rp2 t2   (row H -> H-2)
  //   top+bot2 (H == 2)           : Rm2 t2  Rm1 t1  R0 t2  Rp1 t1  Rp2 t2
  //   odd     (y == H odd, cy=H-1): Rm2 t3  Rm1 t2  R0 t1  Rp1 t2  Rp2 t3
  wire [7:0] t0 = taps[7:0];
  wire [7:0] t1 = taps[15:8];
  wire [7:0] t2 = taps[23:16];
  wire [7:0] t3 = taps[31:24];
  wire [7:0] t4 = taps[39:32];

  reg [7:0] rm2, rm1, r0, rp1, rp2;
  always @(*) begin
    if (s1_odd) begin
      rm2 = t3; rm1 = t2; r0 = t1; rp1 = t2; rp2 = t3;
    end else begin
      rm2 = s1_top ? (s1_bot2 ? t2 : t0) : t4;
      rm1 = s1_top ? t1 : t3;
      r0  = t2;
      rp1 = t1;
      rp2 = s1_bot2 ? t2 : t0;
    end
  end

  reg        s2_v, s2_out;
  reg        s2_left, s2_r1, s2_r2;
  reg [9:0]  s2_ox, s2_oy;
  reg [8:0]  va, vb;
  reg [7:0]  vc;

  always @(posedge clk) begin
    if (!rst_n || clr) begin
      s2_v <= 1'b0;
    end else if (adv) begin
      s2_v <= s1_v;
    end
  end

  always @(posedge clk) begin
    if (adv) begin
      va      <= {1'b0, rm2} + {1'b0, rp2};
      vb      <= {1'b0, rm1} + {1'b0, rp1};
      vc      <= r0;
      s2_out  <= s1_out;
      s2_left <= s1_left;
      s2_r1   <= s1_r1;
      s2_r2   <= s1_r2;
      s2_ox   <= s1_ox;
      s2_oy   <= s1_oy;
    end
  end

  // ---------------------------------------------------------------- S3: vertical sum
  wire [11:0] vsum = {3'd0, va} + {1'b0, vb, 2'b00} + {2'b00, vc, 2'b00} + {3'd0, vc, 1'b0};

  reg        s3_v, s3_out;
  reg        s3_left, s3_r1, s3_r2;
  reg [9:0]  s3_ox, s3_oy;
  reg [11:0] h0, h1, h2, h3, h4;     // V of columns x, x-1, .., x-4

  always @(posedge clk) begin
    if (!rst_n || clr) begin
      s3_v <= 1'b0;
    end else if (adv) begin
      s3_v <= s2_v;
    end
  end

  always @(posedge clk) begin
    if (adv) begin
      h0      <= vsum;
      h1      <= h0;
      h2      <= h1;
      h3      <= h2;
      h4      <= h3;
      s3_out  <= s2_out;
      s3_left <= s2_left;
      s3_r1   <= s2_r1;
      s3_r2   <= s2_r2;
      s3_ox   <= s2_ox;
      s3_oy   <= s2_oy;
    end
  end

  // ---------------------------------------------------------------- S4: horizontal select
  // taps h_k = column x-k, cx = x-2:
  //   normal          : Cm2 h4  Cm1 h3  C0 h2  Cp1 h1  Cp2 h0
  //   left  (x == 2)  : Cm2 h0  Cm1 h1               (cols -2,-1 -> 2,1)
  //   r2    (x == W)  :                       Cp2 h2 (col W -> W-2)
  //   left+r2 (W == 2): Cm2 h2  Cm1 h1  C0 h2  Cp1 h1  Cp2 h2
  //   r1    (x == W+1): Cm2 h4  Cm1 h3  C0 h2  Cp1 h3  Cp2 h4 (cols W, W+1 -> W-2, W-3)
  reg [11:0] cm2, cm1, cp1, cp2;
  always @(*) begin
    if (s3_r1) begin
      cm2 = h4; cm1 = h3; cp1 = h3; cp2 = h4;
    end else begin
      cm2 = s3_left ? (s3_r2 ? h2 : h0) : h4;
      cm1 = s3_left ? h1 : h3;
      cp1 = h1;
      cp2 = s3_r2 ? h2 : h0;
    end
  end

  reg        s4_v, s4_out;
  reg [9:0]  s4_ox, s4_oy;
  reg [12:0] ha, hb;
  reg [11:0] hc;

  always @(posedge clk) begin
    if (!rst_n || clr) begin
      s4_v <= 1'b0;
    end else if (adv) begin
      s4_v <= s3_v;
    end
  end

  always @(posedge clk) begin
    if (adv) begin
      ha     <= {1'b0, cm2} + {1'b0, cp2};
      hb     <= {1'b0, cm1} + {1'b0, cp1};
      hc     <= h2;
      s4_out <= s3_out;
      s4_ox  <= s3_ox;
      s4_oy  <= s3_oy;
    end
  end

  // ---------------------------------------------------------------- S5: sum + round
  /* verilator lint_off UNUSEDSIGNAL */
  wire [15:0] hsum = {3'd0, ha} + {1'b0, hb, 2'b00} + {2'b00, hc, 2'b00} + {3'd0, hc, 1'b0}
                   + 16'd128;
  /* verilator lint_on UNUSEDSIGNAL */

  always @(posedge clk) begin
    if (!rst_n || clr) begin
      po_valid <= 1'b0;
    end else if (adv) begin
      po_valid <= s4_v && s4_out;
    end
  end

  always @(posedge clk) begin
    if (adv) begin
      po_pix <= hsum[15:8];
      po_x   <= {1'b0, s4_ox};
      po_y   <= {1'b0, s4_oy};
    end
  end

`ifndef SYNTHESIS
  // elaboration / configuration checks (simulation only)
  initial begin
    if (MAX_W + PADX > 2047) $error("fbe_pyrdown: MAX_W + PADX must be <= 2047");
  end
  always @(posedge clk) begin
    if (rst_n && adv) begin
      assert (cfg_w >= 11'd2 && {21'd0, cfg_w} <= MAX_W && cfg_h >= 11'd2)
        else $error("fbe_pyrdown: unsupported size %0d x %0d (min 2x2, max W %0d)",
                    cfg_w, cfg_h, MAX_W);
    end
  end
`endif

endmodule

`default_nettype wire
