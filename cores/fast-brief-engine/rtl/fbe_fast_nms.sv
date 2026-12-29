// fbe_fast_nms -- streaming FAST-9/16 detector + score + 3x3 NMS (spec section 3).
//
// Pin-domain, pixel-clocked: every register updates only when adv = 1.
//
// Pipeline (in pins, item = raw input pin p at padded (px, py)):
//   p+1  stage 0 : registered pix/px/py, coordinate valid flag and the 6 line-
//                  buffer words of column px (read one pin ahead, at pin p-1)
//                  -> 7x7 window (6 shift columns + this column, all registers),
//                  window centre = (px-3, py-3)
//   p+6  score   : fbe_fast_score, 5 stages -> smap(px-3, py-3) = {corner, score}
//   p+7  kp      : score line buffers (also read one pin ahead, registered) +
//                  3x3 window, strict compares; NMS centre = (px-4, py-4)
// => keypoint (xk, yk) presented at pin yk*Wp + xk + 4*Wp + 4 + LAT, LAT = 7.
//
// Validity is purely coordinate based (stale line-buffer data from earlier frames
// never matters):
//   * window centre valid iff 3 <= cx <= W-4 and 3 <= cy <= H-4, decided from the
//     input coordinates (px in [6, W-1], py in [6, H-1]) with the frame's own cfg,
//     so every pixel of a valid window was written during this frame;
//   * NMS centre (px-4, py-4) gated by 3 <= x <= W-4, 3 <= y <= H-4: its row-1 /
//     row-2 score line-buffer entries were written during this frame.
//   * after clr / rst_n, keypoints are blocked until S+1 advs have flushed the
//     pipeline (items in flight may come from the middle of an aborted frame).
// clr (or rst_n) clears all valid flags; it has priority over adv.
`default_nettype none
module fbe_fast_nms #(
  parameter integer MAX_W = 1280
) (
  input  wire        clk,
  input  wire        rst_n,
  input  wire        clr,
  input  wire        adv,
  input  wire [7:0]  pix,
  input  wire [10:0] px,
  input  wire [10:0] py,
  input  wire [10:0] cfg_w,
  input  wire [10:0] cfg_h,
  input  wire [7:0]  cfg_t,
  input  wire        cfg_nms,
  output reg         kp_valid,
  output reg  [10:0] kp_x,
  output reg  [10:0] kp_y,
  output reg  [7:0]  kp_score
);
  localparam integer S     = 5;           // fbe_fast_score pipeline depth
  localparam integer LAT   = 7;           // = S + 2 (see header)
  localparam integer DEPTH = MAX_W + 16;  // >= Wp
  localparam integer AW    = $clog2(DEPTH);

  wire clr_any = !rst_n || clr;

  // ------------------------------------------------------------------
  // stage 0: input registers + 6 raw line buffers (row y-1 .. y-6)
  // ------------------------------------------------------------------
  reg  [7:0]  pix0;
  reg  [10:0] px0, py0;
  reg         vld0;
  wire [47:0] rd;            // RAM outputs: rd[8i +: 8] = row y-1-i at column px
  reg  [47:0] rdq;           // registered: row y-1-i at column px0

  // The line buffers are read one pin AHEAD (address = next column) so that the
  // RAM output is captured in rdq together with pix -> the window column is a
  // plain register (no RAM clock-to-out on the score tree's first stage).
  // Next column of the padded raster: px + 1, wrapping to 0 after Wp-1.
  // cfg_w is constant within a frame (shadowed at SOF, several cycles before the first adv),
  // so the last padded column is registered to keep the adder off the px_nxt path.
  reg  [10:0] wp_m1;
  always @(posedge clk) wp_m1 <= cfg_w + 11'd15;
  wire [10:0] px_nxt = (px == wp_m1) ? 11'd0 : px + 11'd1;

  always @(posedge clk) begin
    if (clr_any)  vld0 <= 1'b0;
    else if (adv) vld0 <= (px >= 11'd6) && (px < cfg_w) && (py >= 11'd6) && (py < cfg_h);
    if (adv) begin
      pix0 <= pix;
      rdq  <= rd;
      px0  <= px;
      py0  <= py;
    end
  end

  genvar i;
  generate
    for (i = 0; i < 6; i = i + 1) begin : g_rlb
      wire [7:0] wd;
      if (i == 0) begin : g_w0
        assign wd = pix;
      end else begin : g_wn
        assign wd = rd[8*(i-1) +: 8];
      end
      fbe_linebuf #(.W(8), .DEPTH(DEPTH)) u_lb (
        .clk(clk),
        // write column px (rd holds its old contents, read at the previous adv),
        // read column px+1 for the next pin
        .we(adv), .waddr(px[AW-1:0]),     .wdata(wd),
        .re(adv), .raddr(px_nxt[AW-1:0]), .rdata(rd[8*i +: 8]));
    end
  endgenerate

  // ------------------------------------------------------------------
  // 7x7 window: column c (0 = oldest/left, 6 = newest/right), row r
  // (0 = newest row y, 6 = row y-6); pixel (cx+dx, cy+dy) = col 3+dx, row 3-dy
  // ------------------------------------------------------------------
  wire [55:0] col6 = {rdq, pix0};
  reg  [55:0] col0, col1, col2, col3, col4, col5;
  always @(posedge clk) begin
    if (adv) begin
      col0 <= col1; col1 <= col2; col2 <= col3;
      col3 <= col4; col4 <= col5; col5 <= col6;
    end
  end

  // OpenCV circle order (dx,dy): (0,3),(1,3),(2,2),(3,1),(3,0),(3,-1),(2,-2),(1,-3),
  // (0,-3),(-1,-3),(-2,-2),(-3,-1),(-3,0),(-3,1),(-2,2),(-1,3)
  wire [127:0] circ = {
    col2[8*0 +: 8],   // 15 (-1, 3)
    col1[8*1 +: 8],   // 14 (-2, 2)
    col0[8*2 +: 8],   // 13 (-3, 1)
    col0[8*3 +: 8],   // 12 (-3, 0)
    col0[8*4 +: 8],   // 11 (-3,-1)
    col1[8*5 +: 8],   // 10 (-2,-2)
    col2[8*6 +: 8],   //  9 (-1,-3)
    col3[8*6 +: 8],   //  8 ( 0,-3)
    col4[8*6 +: 8],   //  7 ( 1,-3)
    col5[8*5 +: 8],   //  6 ( 2,-2)
    col6[8*4 +: 8],   //  5 ( 3,-1)
    col6[8*3 +: 8],   //  4 ( 3, 0)
    col6[8*2 +: 8],   //  3 ( 3, 1)
    col5[8*1 +: 8],   //  2 ( 2, 2)
    col4[8*0 +: 8],   //  1 ( 1, 3)
    col3[8*0 +: 8]    //  0 ( 0, 3)
  };
  wire [7:0] cen = col3[8*3 +: 8];

  // ------------------------------------------------------------------
  // score pipeline (S stages); side band = raw coordinates of the item
  // ------------------------------------------------------------------
  wire        sv;            // unused: corner already includes valid
  wire [21:0] sside;
  wire        scor;
  wire [7:0]  sscore;
  fbe_fast_score #(.PIPE(1), .SW(22)) u_score (
    .clk(clk), .rst_n(rst_n), .clr(clr), .en(adv),
    .circ(circ), .v(cen), .t(cfg_t),
    .vld_in(vld0), .side_in({py0, px0}),
    .vld_out(sv), .side_out(sside),
    .corner(scor), .score(sscore));
  wire [10:0] pxs = sside[10:0];
  wire [10:0] pys = sside[21:11];

  // read address for the score line buffers (prefetched one pin ahead, output
  // registered): column of the item that reaches the score output two advs later
  // = px0 delayed by S-2 advs
  reg [11*(S-2)-1:0] adl;    // adl[11*k +: 11] = px0 delayed k+1 advs
  always @(posedge clk) begin
    if (adv) adl <= {adl[11*(S-3)-1:0], px0};
  end
  wire [10:0] sraddr = adl[11*(S-3) +: 11];

  // ------------------------------------------------------------------
  // NMS: 2 score line buffers (row-1: {corner,score}, row-2: score) + 3x3 window
  // ------------------------------------------------------------------
  wire [8:0] sr0;            // RAM out: row y-1 {corner, smap}, next item's column
  wire [7:0] sr1;            // RAM out: row y-2 smap
  reg  [8:0] sr0q;           // registered: row y-1 at column pxs
  reg  [7:0] sr1q;           // registered: row y-2 at column pxs
  always @(posedge clk) begin
    if (adv) begin
      sr0q <= sr0;
      sr1q <= sr1;
    end
  end
  fbe_linebuf #(.W(9), .DEPTH(DEPTH)) u_slb0 (
    .clk(clk),
    .we(adv), .waddr(pxs[AW-1:0]), .wdata({scor, sscore}),
    .re(adv), .raddr(sraddr[AW-1:0]), .rdata(sr0));
  fbe_linebuf #(.W(8), .DEPTH(DEPTH)) u_slb1 (
    .clk(clk),
    .we(adv), .waddr(pxs[AW-1:0]), .wdata(sr0q[7:0]),
    .re(adv), .raddr(sraddr[AW-1:0]), .rdata(sr1));

  // window columns: A (oldest), B (centre column), C (current = {sr1q, sr0q, smap})
  reg  [7:0] a_t, a_m, a_b, b_t, b_b;
  reg  [8:0] b_m;
  always @(posedge clk) begin
    if (adv) begin
      a_t <= b_t;  a_m <= b_m[7:0];  a_b <= b_b;
      b_t <= sr1q; b_m <= sr0q;      b_b <= sscore;
    end
  end

  wire [7:0] cs = b_m[7:0];
  wire nms_ok = (cs > a_t) && (cs > a_m) && (cs > a_b) &&
                (cs > b_t) &&                (cs > b_b) &&
                (cs > sr1q) && (cs > sr0q[7:0]) && (cs > sscore);
  // NMS centre (pxs-4, pys-4) must be a candidate position of this frame
  wire pos_ok = (pxs >= 11'd7) && (pxs <= cfg_w) && (pys >= 11'd7) && (pys <= cfg_h);
  // After rst_n / clr the score-output stage and the NMS window still hold items
  // (coordinates, line-buffer reads) from before the clear, e.g. from the middle of
  // an aborted frame.  `armed` blocks keypoints until S+1 advs have pushed fresh
  // items through stage 0 and the score pipeline, so pxs/pys and every window entry
  // used below belong to the current frame.
  reg [2:0] arm_cnt;
  always @(posedge clk) begin
    if (clr_any)                      arm_cnt <= 3'd0;
    else if (adv && arm_cnt != 3'd7)  arm_cnt <= arm_cnt + 3'd1;
  end
  wire armed  = (arm_cnt >= 3'(S + 1));
  wire kp_d   = armed && b_m[8] && pos_ok && (!cfg_nms || nms_ok);

  always @(posedge clk) begin
    if (clr_any)  kp_valid <= 1'b0;
    else if (adv) kp_valid <= kp_d;
    if (adv) begin
      kp_x     <= pxs - 11'd4;
      kp_y     <= pys - 11'd4;
      kp_score <= cs;
    end
  end

`ifndef SYNTHESIS
  initial begin
    if (LAT != S + 2) $display("fbe_fast_nms: LAT inconsistent");
  end
`endif
  wire unused_ok = &{1'b0, sv, col0[55:40], col0[15:0]};  // window pixels not on the circle
endmodule
`default_nettype wire
