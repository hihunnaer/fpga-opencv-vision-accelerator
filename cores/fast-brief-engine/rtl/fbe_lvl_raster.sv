// fbe_lvl_raster -- rebuilds the level-(l+1) padded raster (pin bus) from the
// fbe_pyrdown output stream of level l (docs/spec_v2.md section 2).
//
// Input side (level l):
//   clr       level-l clr pulse (frame start or abort).  Aborts whatever this raster is
//             doing (FIFO flushed, position reset) and starts a new level-(l+1) frame.
//             cfg_w/cfg_h (level-l size W_l, H_l) are sampled in the clr cycle.
//             NOTE: a clr while the previous level-(l+1) frame is still being emitted
//             aborts it; the top must wait for frame_done of every level before it
//             starts the next frame (the abort clr is the only exception).
//   in_valid  push: fbe_pyrdown's po_valid qualified by the level-l adv
//             (in_valid = adv_l && po_valid).  in_x/in_y are only used by simulation
//             checks (raster order, no missing/extra pixels).
//   stall_up  registered FIFO almost-full: the level-l pin bus must not advance while
//             it is 1 (the producer may react up to 3 cycles late, see below).
//             stall_up must NOT be fed back into this raster's own stall_dn
//             (that would deadlock: the FIFO can only drain through adv_o).
//
// Output side (level l+1):
//   cfg_w_o/cfg_h_o  next-level size ((W_l+1)/2, (H_l+1)/2), registered at clr, stable
//             for the whole frame (valid from the cycle of clr_o on).
//   go        = adv_o without the stall_dn term (run && (virtual position || head valid)), a
//             REGISTER computed one cycle ahead from the next state (exact; asserted equal to the
//             combinational form in simulation); lets a top build replicated adv copies
//             (go && !stall) with no logic between registers and the adv nets (timing).
//             The FIFO is followed by a 1-entry head register (hv/hd) so that the head-valid
//             next state is known from the FIFO's registered rd_valid.
//   clr_o     1-cycle pulse the cycle after clr (state START); never coincides with adv_o;
//             always precedes the first adv_o of the frame.
//   adv_o, pix_o, px_o, py_o  padded raster Wp = W'+16, Hp = H'+1 in raster order:
//             adv_o = RUN && !stall_dn && (real position ? FIFO head valid : 1).
//             Virtual positions (x >= W' or y >= H') carry pix 0 and never wait for data.
//   frame_done 1-cycle pulse the cycle AFTER the adv_o of the last padded pin
//             (W'+15, H'); the raster is then idle until the next clr.
//
// FIFO: fbe_fifo (simple dual-port RAM + 2-entry FWFT prefetch), FIFO_DEPTH x 8 bit,
// write -> head latency 3 cycles.  almost_full(t) = [count(t-1) >= D - M]  (registered),
// D = FIFO_DEPTH, M = AF_MARGIN.
//
// Overflow proof.  Let the producer react R cycles late: a push can only happen in a
// cycle t with stall_up(t-R) == 0, i.e. count(t-R-1) <= D-M-1.  count grows by at most
// one per cycle, so count(t) <= count(t-R-1) + (R+1) <= D-M+R.  A push at t overflows
// only if count(t) == D (pops in the same cycle are not credited), which needs
// D-M+R >= D, i.e. R >= M.  With the default M = 4 the FIFO never overflows for
// R <= 3 (one or two cycles of extra registering in the top's stall combination are
// therefore safe).  With fbe_pyrdown as the producer it is even safer: it pushes at
// most every 2nd producer adv (output columns are the even input columns), so a push
// at t excludes t-1 and count(t) <= D-M-1 + ceil(R/2); overflow needs R >= 2M+1
// (M = 4: safe up to R = 8).  Checked by the assertion below and by fbe_fifo's own
// assertion; tb/pyr_unit runs M=4/R=3 with a 5-deep FIFO (0 overflows) and a negative
// build M=1/R=4 that must trip the assertion.
// Requirement: FIFO_DEPTH > AF_MARGIN.
`default_nettype none

module fbe_lvl_raster #(
  parameter MAX_W      = 640,   // max level-(l+1) width
  parameter FIFO_DEPTH = 32,
  parameter AF_MARGIN  = 4,
  parameter PADX       = 16
) (
  input  wire        clk,
  input  wire        rst_n,
  // level l
  input  wire        clr,
  input  wire [10:0] cfg_w,
  input  wire [10:0] cfg_h,
  input  wire        in_valid,
  input  wire [7:0]  in_pix,
  input  wire [10:0] in_x,       // simulation checks only
  input  wire [10:0] in_y,       // simulation checks only
  output wire        stall_up,
  // level l+1
  input  wire        stall_dn,
  output reg  [10:0] cfg_w_o,
  output reg  [10:0] cfg_h_o,
  output wire        adv_o,
  output wire        go,
  output wire [7:0]  pix_o,
  output reg  [10:0] px_o,
  output reg  [10:0] py_o,
  output wire        clr_o,
  output reg         frame_done
);

  localparam [1:0] S_IDLE  = 2'd0,
                   S_START = 2'd1,
                   S_RUN   = 2'd2;

  // ---------------------------------------------------------------- FIFO
  localparam integer CW = $clog2(FIFO_DEPTH + 1);
  wire [7:0]    f_data;
  wire          f_valid;
  /* verilator lint_off UNUSEDSIGNAL */
  wire [CW-1:0] f_count;               // (not needed: stall_up is fbe_fifo's almost_full)
  /* verilator lint_on UNUSEDSIGNAL */
  wire          f_full;
  wire          pop;
  wire          f_pop;

  fbe_fifo #(.WIDTH(8), .DEPTH(FIFO_DEPTH), .AF_MARGIN(AF_MARGIN)) u_fifo (
    .clk        (clk),
    .rst_n      (rst_n),
    .flush      (clr),
    .wr_en      (in_valid),
    .wr_data    (in_pix),
    .rd_en      (f_pop),
    .rd_data    (f_data),
    .rd_valid   (f_valid),
    .count      (f_count),
    .full       (f_full),
    .almost_full(stall_up)
  );

  // ---------------------------------------------------------------- raster walk
  reg [1:0]  state;
  reg [10:0] k_wm1, k_wpm2, k_hm1;     // W'-1, Wp'-2, H'-1 (from START on)
  reg        rx, ry, xl, yl;           // x < W', y < H', x == Wp'-1, y == Hp'-1

  wire real_pos = rx && ry;
  wire run      = (state == S_RUN);

  // head register behind the FIFO
  reg        hv;
  reg [7:0]  hd;
  reg        go_r;
  assign go    = go_r;
  assign adv_o = go_r && !stall_dn;
  assign pop   = adv_o && real_pos;                 // consume the head
  assign f_pop = f_valid && (!hv || pop);           // refill the head
  assign pix_o = real_pos ? hd : 8'd0;

  wire hv_n  = (hv && !pop) || f_valid;
  wire run_n = (state == S_START) || (run && !(adv_o && xl && yl));
  wire rx_n  = (state == S_START) ? 1'b1 : adv_o ? (xl ? 1'b1 : (rx && (px_o != k_wm1))) : rx;
  wire ry_n  = (state == S_START) ? 1'b1 : (adv_o && xl) ? (ry && (py_o != k_hm1)) : ry;
  always @(posedge clk) begin
    if (!rst_n || clr) begin
      hv   <= 1'b0;
      go_r <= 1'b0;
    end else begin
      hv   <= hv_n;
      go_r <= run_n && (!(rx_n && ry_n) || hv_n);
    end
    if (f_pop) hd <= f_data;
  end
  assign clr_o = (state == S_START);

  wire [10:0] w_next = {1'b0, cfg_w[10:1]} + {10'd0, cfg_w[0]};   // (W+1)/2
  wire [10:0] h_next = {1'b0, cfg_h[10:1]} + {10'd0, cfg_h[0]};

  always @(posedge clk) begin
    if (!rst_n) begin
      state      <= S_IDLE;
      frame_done <= 1'b0;
      px_o <= 11'd0; py_o <= 11'd0;
      rx <= 1'b1; ry <= 1'b1; xl <= 1'b0; yl <= 1'b0;
    end else begin
      frame_done <= 1'b0;
      if (clr) begin
        state <= S_START;
      end else if (state == S_START) begin
        state <= S_RUN;
        px_o <= 11'd0;
        py_o <= 11'd0;
        rx <= 1'b1;            // W' >= 1
        ry <= 1'b1;            // H' >= 1
        xl <= 1'b0;            // Wp' >= 17
        yl <= 1'b0;            // Hp' >= 2
      end else if (adv_o) begin
        if (xl) begin
          px_o <= 11'd0;
          py_o <= py_o + 11'd1;
          rx   <= 1'b1;
          xl   <= 1'b0;
          ry   <= ry && (py_o != k_hm1);
          yl   <= (py_o == k_hm1);         // next row is H' = Hp'-1
          if (yl) begin
            state      <= S_IDLE;
            frame_done <= 1'b1;
          end
        end else begin
          px_o <= px_o + 11'd1;
          rx   <= rx && (px_o != k_wm1);
          xl   <= (px_o == k_wpm2);
        end
      end
    end
  end

  // next-level size (sampled at clr), per-frame constants (START)
  always @(posedge clk) begin
    if (clr) begin
      cfg_w_o <= w_next;
      cfg_h_o <= h_next;
    end
    if (state == S_START) begin
      k_wm1  <= cfg_w_o - 11'd1;
      k_wpm2 <= cfg_w_o + PADX - 2;
      k_hm1  <= cfg_h_o - 11'd1;
    end
  end

`ifndef SYNTHESIS
  // ---------------------------------------------------------------- simulation checks
  reg        chk_en;
  reg [10:0] ex, ey;      // expected coordinates of the next pushed pixel
  initial begin
    if (FIFO_DEPTH <= AF_MARGIN) $error("fbe_lvl_raster: FIFO_DEPTH must be > AF_MARGIN");
  end
  always @(posedge clk) begin
    if (!rst_n) begin
      chk_en <= 1'b0;
    end else if (clr) begin
      chk_en <= 1'b1;
      ex <= 11'd0;
      ey <= 11'd0;
    end else if (in_valid && chk_en) begin
      if (ex == cfg_w_o - 11'd1) begin
        ex <= 11'd0;
        ey <= ey + 11'd1;
      end else begin
        ex <= ex + 11'd1;
      end
    end
  end
  always @(posedge clk) begin
    if (rst_n && !clr) begin
      assert (!(in_valid && f_full)) else $error("fbe_lvl_raster: FIFO overflow");
      if (in_valid && chk_en) begin
        assert (in_x == ex && in_y == ey)
          else $error("fbe_lvl_raster: pushed (%0d,%0d), expected (%0d,%0d)",
                      in_x, in_y, ex, ey);
        assert (ey < cfg_h_o) else $error("fbe_lvl_raster: extra pixel pushed");
      end
      if (state == S_START)
        assert (cfg_w_o >= 11'd1 && {21'd0, cfg_w_o} <= MAX_W && cfg_h_o >= 11'd1)
          else $error("fbe_lvl_raster: level size %0d x %0d out of range", cfg_w_o, cfg_h_o);
      assert (!(adv_o && stall_dn)) else $error("fbe_lvl_raster: adv while stalled");
      assert (go_r == (run && (!real_pos || hv))) else $error("fbe_lvl_raster: go_r mismatch");
    end
  end
`endif

endmodule

`default_nettype wire
