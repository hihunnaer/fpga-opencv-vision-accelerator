// fbe_brief -- streaming BRIEF-256 descriptor engine (pixel-clocked, pin domain).
//
// Function (== model/brief_golden.py):
//   s = (sum k_i k_j I + 128) >> 8, k = [1 4 6 4 1]   (separable, bit-exact)
//   bit k = s(c + (dx1,dy1)) < s(c + (dx2,dy2)), pairs from rtl/brief_pairs_<PATCH>.svh
//
// Structure (every register updates only on adv):
//   raw line buffer (4 lines, one DP16KD-friendly RAM, read one pin ahead and
//   re-registered, so every consumer starts from flip-flops) -> 5-pixel column
//   vertical 1-4-6-4-1 column sums, 5-deep shift          -> colsum(p-4..p)
//   horizontal 1-4-6-4-1 + round                          -> s_reg
//   smoothed line buffer (PATCH-1 lines, one RAM)        -> PATCH-pixel column
//   PATCH x PATCH window (shift registers; only pixels that the pair table
//   references, and the shift chain in front of them, survive synthesis)
//   256 comparators -> desc
//
// Timing contract (spec section 4): desc presented at pin p is the descriptor
// centred at linear position c = p - (R+2)*(Wp+1) - LAT, Wp = W + 16.
//   raw window column  presented at pin p+1 is the column of pin p
//   colsum shift       presented at pin p+2
//   s_reg              presented at pin p+3 holds s(p - 2*Wp - 2)
//     -> smoothed stream presented at pin P: s(P - 2*Wp - 5)
//   smoothed window    (after adv of pin P) col j / row r = stream(P - j - r*Wp),
//     centre (j=r=R) = s(P - (R+2)*(Wp+1) - 3)
//   desc               presented at pin P+2 -> LAT = 5
//
// Validity is purely geometric (centre in R+2 .. W-3-R, same for y); for other
// centres desc is don't-care, so no valid flags exist and clr is unused.
`default_nettype none
module fbe_brief #(
  parameter MAX_W = 1280,
  parameter PATCH = 25
) (
  input  wire         clk,
  input  wire         rst_n,
  input  wire         clr,
  input  wire         adv,
  input  wire [7:0]   pix,
  input  wire [10:0]  px,
  input  wire [10:0]  py,
  input  wire [10:0]  cfg_w,   // real frame width, constant within a frame (shadowed at SOF)
  output reg  [255:0] desc
);
  /* verilator lint_off UNUSEDPARAM */
  localparam LAT   = 5;   // pins, see timing contract
  /* verilator lint_on UNUSEDPARAM */
  localparam R     = (PATCH - 1) / 2;
  localparam DEPTH = MAX_W + 16;

`include "brief_pairs_25.svh"
`include "brief_pairs_31.svh"
  localparam [256*24-1:0] PAIRS = (PATCH == 31) ? BRIEF_PAIRS_31 : BRIEF_PAIRS_25;

`ifndef SYNTHESIS
  initial begin
    if (PATCH != 25 && PATCH != 31) begin
      $display("fbe_brief: PATCH must be 25 or 31 (got %0d)", PATCH);
      $finish;
    end
  end
`endif

  // ------------------------------------------------------------------
  // Read-ahead column for the line buffers (RAM output re-registered at no
  // extra latency, see fbe_brief_linebuf).  The last padded column Wp-1 =
  // cfg_w + 15 is registered from the frame configuration (cfg_w is shadowed
  // at SOF, >= 2 cycles before the first adv of the frame), so the prediction
  // is exact from the first pin of every frame -- including the first frame
  // after reset, after an abort and after a width change.
  // (An earlier version learned Wp from the raster; review pass 2 showed that
  // corrupted smoothed pixel s(2,2) after a width change -- docs/bug_log.md #11.)
  // ------------------------------------------------------------------
  reg  [10:0] wp_m1;
  always @(posedge clk) wp_m1 <= cfg_w + 11'd15;
  wire [10:0] px_nxt = (px == wp_m1) ? 11'd0 : px + 11'd1;

  // ------------------------------------------------------------------
  // 5x5 binomial smoothing
  // ------------------------------------------------------------------
  wire [39:0] rcol;   // [7:0] = row p (newest), [8k +: 8] = row p - k*Wp (all FFs)
  fbe_brief_linebuf #(.DW(8), .N(4), .DEPTH(DEPTH), .AW(11)) u_rawlb (
    .clk(clk), .en(adv), .addr(px), .raddr(px_nxt), .din(pix), .dout(rcol)
  );

  wire [11:0] r0 = {4'd0, rcol[ 7: 0]};
  wire [11:0] r1 = {4'd0, rcol[15: 8]};
  wire [11:0] r2 = {4'd0, rcol[23:16]};
  wire [11:0] r3 = {4'd0, rcol[31:24]};
  wire [11:0] r4 = {4'd0, rcol[39:32]};
  // 1*r4 + 4*r3 + 6*r2 + 4*r1 + 1*r0  (max 4080)
  wire [11:0] vsum = r0 + r4 + ((r1 + r3) << 2) + (r2 << 2) + (r2 << 1);

  reg [11:0] cs0, cs1, cs2, cs3, cs4;   // cs0 newest column
  always @(posedge clk) begin
    if (adv) begin
      cs0 <= vsum;
      cs1 <= cs0;
      cs2 <= cs1;
      cs3 <= cs2;
      cs4 <= cs3;
    end
  end

  wire [15:0] c0 = {4'd0, cs0};
  wire [15:0] c1 = {4'd0, cs1};
  wire [15:0] c2 = {4'd0, cs2};
  wire [15:0] c3 = {4'd0, cs3};
  wire [15:0] c4 = {4'd0, cs4};
  // max 65280 + 128 < 2^16
  wire [15:0] hsum = c0 + c4 + ((c1 + c3) << 2) + (c2 << 2) + (c2 << 1) + 16'd128;

  reg [7:0] s_reg;
  always @(posedge clk) begin
    if (!rst_n)   s_reg <= 8'd0;
    else if (adv) s_reg <= hsum[15:8];
  end

  // ------------------------------------------------------------------
  // smoothed line buffers + PATCH x PATCH window
  // ------------------------------------------------------------------
  wire [PATCH*8-1:0] scol;   // [8r +: 8] = smoothed stream(P - r*Wp)
  fbe_brief_linebuf #(.DW(8), .N(PATCH-1), .DEPTH(DEPTH), .AW(11)) u_smlb (
    .clk(clk), .en(adv), .addr(px), .raddr(px_nxt), .din(s_reg), .dout(scol)
  );

  // window element (row r, col c) at win[(r*PATCH + c)*8 +: 8]; col 0 = scol.
  // Columns 1..PATCH-1 are shift registers; unreferenced tails are pruned
  // by synthesis (no loads).
  /* verilator lint_off UNUSEDSIGNAL */
  wire [PATCH*PATCH*8-1:0]     win;
  reg  [PATCH*(PATCH-1)*8-1:0] wsr;
  /* verilator lint_on UNUSEDSIGNAL */

  genvar gr, gc;
  generate
    for (gr = 0; gr < PATCH; gr = gr + 1) begin : g_row
      assign win[(gr*PATCH)*8 +: 8] = scol[gr*8 +: 8];
      for (gc = 1; gc < PATCH; gc = gc + 1) begin : g_col
        always @(posedge clk) begin
          if (adv) wsr[(gr*(PATCH-1) + gc-1)*8 +: 8] <= win[(gr*PATCH + gc-1)*8 +: 8];
        end
        assign win[(gr*PATCH + gc)*8 +: 8] = wsr[(gr*(PATCH-1) + gc-1)*8 +: 8];
      end
    end
  endgenerate

  // ------------------------------------------------------------------
  // 256 comparators
  // ------------------------------------------------------------------
  genvar gk;
  generate
    for (gk = 0; gk < 256; gk = gk + 1) begin : g_cmp
      localparam [23:0] E = PAIRS[24*gk +: 24];
      localparam integer DX1 = $signed({{26{E[23]}}, E[23:18]});
      localparam integer DY1 = $signed({{26{E[17]}}, E[17:12]});
      localparam integer DX2 = $signed({{26{E[11]}}, E[11:6]});
      localparam integer DY2 = $signed({{26{E[5]}}, E[5:0]});
      // centre at (row R, col R); +dx -> newer column (smaller c), +dy -> newer row
      localparam integer IA = (R - DY1) * PATCH + (R - DX1);
      localparam integer IB = (R - DY2) * PATCH + (R - DX2);
      always @(posedge clk) begin
        if (!rst_n)   desc[gk] <= 1'b0;
        else if (adv) desc[gk] <= (win[IA*8 +: 8] < win[IB*8 +: 8]);
      end
    end
  endgenerate

  /* verilator lint_off UNUSEDSIGNAL */
  wire unused_ok = &{1'b0, clr, py, hsum[7:0]};
  /* verilator lint_on UNUSEDSIGNAL */
endmodule
`default_nettype wire
