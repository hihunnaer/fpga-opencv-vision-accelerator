// fbe_orb_desc -- v2 per-level back end: admission + keypoint FIFO + ORB orientation (32 integer
// bins) + steered BRIEF-256 (PATCH 31) for ONE pyramid level (docs/spec_v2.md section 3).
//
// ============================================================================ ports
//   clk, rst_n            single clock, active-low synchronous reset
//   clr                   1-cycle pulse at frame start / abort (never together with adv): clears
//                         the tracker, flushes the kp FIFO, aborts a keypoint in progress, clears
//                         the counters.  Records already in the output buffer are NOT flushed
//                         (they were counted as emitted before the clr).
//   adv, pix[7:0], px[10:0], py[10:0]
//                         level pin bus (padded raster Wp = cfg_w+16, Hp = cfg_h+1, spec.md s.2)
//   cfg_w, cfg_h [10:0]   level size, constant within a frame (set >= 2 cycles before the first adv)
//   cfg_max_kp [20:0]     MAX_KP; cfg_limit [10:0] kp FIFO limit, already clamped to 1..KP_FIFO_DEPTH
//   kp_valid, kp_x, kp_y [10:0], kp_score [7:0]
//                         from an fbe_fast_nms (LAT 7) instance on the SAME pin bus (sampled on adv)
//   stall_req   (out)     1 -> the level's adv MUST be 0 in this cycle.  Combinational from
//                         registers only:  rd_busy | (pop_due & (bg_busy | out_full))
//   adv_ok      (out)     REGISTERED, conservative version of !stall_req for timing closure:
//                         adv_ok = 1 guarantees stall_req = 0 in the same cycle (asserted in sim), so
//                         a top may use `adv = go && adv_ok` with no combinational path from this
//                         block's state into the (high-fanout) adv.  It is computed one cycle ahead
//                         from the next-state of rd_busy / engine / output buffer and an
//                         over-approximation of the next pop_due (capture centre after this cycle's
//                         adv, FIFO head unchanged unless popped; while the head is being refilled
//                         after a pop, or arriving after a push to an empty FIFO, it says "stall").
//                         Costs ~1-3 extra stall cycles per kp pop; results are unchanged (pin domain).
//                         0 in the cycle after clr / reset.
//   rec_valid / rec_ready record interface (valid/ready, rec_* stable while rec_valid & !rec_ready):
//     rec_x, rec_y [10:0], rec_score [7:0], rec_dv (descriptor valid), rec_bin [4:0], rec_desc [255:0]
//                         (invalid keypoints: rec_dv = 0, rec_bin = 0, rec_desc = 0)
//   frame_end   (in)      pulse after the last padded pin of the frame (no adv after it until clr)
//   done        (out)     1-cycle pulse once, after frame_end, every record of the frame has been
//                         handed out (rec_valid & rec_ready) and the counters are final
//   cnt_detected, cnt_emitted, cnt_drop_maxkp, cnt_drop_fifo [23:0]
//                         per-frame counters (NMS keypoints seen, records written to the output
//                         buffer, MAX_KP drops, FIFO-limit drops), cleared by clr, stable after done
//   busy        (out)     status: a keypoint is being described (debug / throughput measurement)
//
// ============================================================================ timing contract
//   L = 7 (= fbe_fast_nms LAT, no extra delay on either path).
//   Push (admission) of keypoint k at pin   lin_k + 4*Wp + 4 + L   (the kp_valid adv cycle)
//   Capture / FIFO pop at pin               lin_k + 17*(Wp+1) + L  = row y+17, column x+24
//   Admission is spec 5.2: MAX_KP (accepted count) first, then registered FIFO count >= limit.
//   == fbe_golden.admit(kps, W, H, max_kp, limit, True, 31).
//   At the capture adv cycle of a desc-valid keypoint (17 <= x <= W-18, 17 <= y <= H-18):
//     cycle t0      capture (adv = 1): pop, latch (x, y, score); rd_busy, bg_busy <= 1
//     t0+1..t0+35   35 raw-column reads x-17..x+17 through the (idle) line-buffer read port
//     t0+36         re-read of the stream read-ahead column (restores the RAM output register)
//     t0+37         rd_busy = 0 -> adv may resume (stall_req = 1 for 36 cycles per valid keypoint)
//     background    column pipeline (moments + smoothing -> patch store, done ~t0+44), angle
//                   bin (7 cycles), steered extraction (NSTEP + 4 <= ORB_MAX_STEP + 4 cycles),
//                   output write; record written at ~t0+112 (measured 112.2 mean, 113 max)
//   The pin stream continues during the background part; stall_req is raised again only if the
//   NEXT keypoint pop is due (pop_due) while the background engine is still busy or the output
//   buffer is full.  Pops of invalid keypoints write a record in the pop cycle (no stall unless
//   the engine is busy, which keeps the records in raster order).
//   Measured (tb/orb_unit): ~80 stall cycles per valid keypoint on natural images (t=20, NMS),
//   ~108 when keypoints are dense (NMS off); i.e. the engine is throughput-limited at ~112
//   cycles per valid keypoint when they are closer than that in pins.
//   All pin-domain state updates only on adv and the RAM contents do not change while adv = 0,
//   so stalls never change results.
//   End of frame: after frame_end, the FIFO entries that were never reached (all desc-invalid) are
//   drained in order as invalid records; then done.
//
// ============================================================================ structure
//   fbe_orb_lb      raw 35-line buffer, one RAM, 280-bit words (rows y+17..y-17 of a column)
//   fbe_fifo        keypoint FIFO {score, y, x}, KP_FIFO_DEPTH
//   fbe_orb_colproc pass 1: m10/m01 (ORB umax disk, unsmoothed) + 5x5 binomial smoothed patch
//   fbe_orb_bin     integer angle bin
//   fbe_orb_steer   pass 2: patch store, schedule ROM, K lanes, slot register file, 256 compares
//   2-entry output buffer
`default_nettype none
module fbe_orb_desc #(
  parameter integer MAX_W         = 1280,
  parameter integer KP_FIFO_DEPTH = 1024
) (
  input  wire         clk,
  input  wire         rst_n,
  input  wire         clr,
  input  wire         adv,
  input  wire [7:0]   pix,
  input  wire [10:0]  px,
  input  wire [10:0]  py,
  input  wire [10:0]  cfg_w,
  input  wire [10:0]  cfg_h,
  input  wire [20:0]  cfg_max_kp,
  input  wire [10:0]  cfg_limit,
  input  wire         kp_valid,
  input  wire [10:0]  kp_x,
  input  wire [10:0]  kp_y,
  input  wire [7:0]   kp_score,
  output wire         stall_req,
  output reg          adv_ok,
  output wire         rec_valid,
  input  wire         rec_ready,
  output wire [10:0]  rec_x,
  output wire [10:0]  rec_y,
  output wire [7:0]   rec_score,
  output wire         rec_dv,
  output wire [4:0]   rec_bin,
  output wire [255:0] rec_desc,
  input  wire         frame_end,
  output reg          done,
  output reg  [23:0]  cnt_detected,
  output reg  [23:0]  cnt_emitted,
  output reg  [23:0]  cnt_drop_maxkp,
  output reg  [23:0]  cnt_drop_fifo,
  output wire         busy
);
  /* verilator lint_off UNUSEDPARAM */
  localparam integer LAT   = 7;              // = fbe_fast_nms LAT = admission L
  /* verilator lint_on UNUSEDPARAM */
  localparam integer R2    = 17;             // orientation radius 15 + smoothing 2
  localparam integer PRE0  = R2 + LAT;       // pins of rows >= 17 before centre (0,0)
  localparam integer DEPTH = MAX_W + 16;
  localparam integer AW    = $clog2(DEPTH);
  localparam integer KCW   = $clog2(KP_FIFO_DEPTH + 1);
  localparam integer RECW  = 11 + 11 + 8 + 1 + 5 + 256;

`ifndef SYNTHESIS
  initial begin
    if (MAX_W < 7 || MAX_W + 16 > 2047)
      $fatal(1, "fbe_orb_desc: MAX_W=%0d out of range", MAX_W);
    if (KP_FIFO_DEPTH < 2 || KP_FIFO_DEPTH > 1024)
      $fatal(1, "fbe_orb_desc: KP_FIFO_DEPTH=%0d must be in 2..1024", KP_FIFO_DEPTH);
  end
`endif

  wire clr_any = !rst_n || clr;

  // ------------------------------------------------------------ per-frame constants
  reg [10:0] k_wpm1;          // Wp - 1
  reg [11:0] k_xhi, k_yhi;    // W-18, H-18 (signed 12 bit)
  always @(posedge clk) begin
    k_wpm1 <= cfg_w + 11'd15;
    k_xhi  <= {1'b0, cfg_w} - 12'd18;
    k_yhi  <= {1'b0, cfg_h} - 12'd18;
  end
  wire [10:0] px_nxt = (px == k_wpm1) ? 11'd0 : px + 11'd1;
  // pxn: private registered copy of px_nxt (the column of the pin after the current one), used as
  // the line-buffer read-ahead address so that the RAM address does not depend on the pin bus
  // through logic (timing).  The bus starts every frame at px = 0 after clr and steps through the
  // padded raster in order, so pxn == px_nxt at every adv (asserted in simulation).
  reg  [10:0] pxn;
  always @(posedge clk) begin
    if (clr_any)  pxn <= 11'd1;
    else if (adv) pxn <= (pxn == k_wpm1) ? 11'd0 : pxn + 11'd1;
  end

  // ------------------------------------------------------------ admission + kp FIFO
  wire [KCW-1:0] kq_count;
  wire           kq_valid;
  wire [29:0]    kq_data;
  wire           kq_pop;
  reg  [23:0]    c_acc;

  wire det      = adv && kp_valid;
  wire rej_max  = (c_acc >= {3'd0, cfg_max_kp});
  wire rej_fifo = ({{(24-KCW){1'b0}}, kq_count} >= {13'd0, cfg_limit});
  wire accept   = det && !rej_max && !rej_fifo;

  /* verilator lint_off PINCONNECTEMPTY */
  fbe_fifo #(.WIDTH(30), .DEPTH(KP_FIFO_DEPTH), .AF_MARGIN(1)) u_kq (
    .clk(clk), .rst_n(rst_n), .flush(clr),
    .wr_en(accept), .wr_data({kp_score, kp_y, kp_x}),
    .rd_en(kq_pop), .rd_data(kq_data), .rd_valid(kq_valid),
    .count(kq_count), .full(), .almost_full()
  );
  /* verilator lint_on PINCONNECTEMPTY */

  wire [10:0] h_x = kq_data[10:0];
  wire [10:0] h_y = kq_data[21:11];
  wire [7:0]  h_s = kq_data[29:22];
  wire h_dv = (h_x >= 11'd17) && !k_xhi[11] && ({1'b0, h_x} <= k_xhi) &&
              (h_y >= 11'd17) && !k_yhi[11] && ({1'b0, h_y} <= k_yhi);

  // ------------------------------------------------------------ capture centre tracker
  // (cx, cy) = raster position of pin p - (17*(Wp+1) + L) for the pin presented at the next adv
  reg  [5:0]  pre;
  reg  [10:0] cx, cy;
  wire        c_on = (pre == 6'd0);
  always @(posedge clk) begin
    if (clr_any) begin
      pre <= PRE0[5:0];
      cx  <= 11'd0;
      cy  <= 11'd0;
    end else if (adv) begin
      if (!c_on) begin
        if (py >= 11'd17) pre <= pre - 6'd1;
      end else if (cx == k_wpm1) begin
        cx <= 11'd0;
        cy <= cy + 11'd1;
      end else begin
        cx <= cx + 11'd1;
      end
    end
  end

  // pop due at the next adv (registers only)
  wire pop_due = c_on && kq_valid && (h_x == cx) && (h_y == cy);

  // ------------------------------------------------------------ output buffer (2 entries)
  reg  [1:0]      ocnt;
  reg  [RECW-1:0] ob0, ob1;
  wire            o_full = (ocnt == 2'd2);
  // invalid-keypoint records are written one cycle after their pop (pw), from a registered copy
  // of the FIFO head, so that adv does not reach the output-buffer enables (timing closure);
  // o_fe counts that pending write.
  reg             pw;
  reg  [29:0]     pw_d;
  wire            o_fe   = o_full || (ocnt == 2'd1 && pw);
  wire            o_pop  = rec_ready && (ocnt != 2'd0);
  wire            o_wr;
  wire [RECW-1:0] o_wd;
  always @(posedge clk) begin
    if (!rst_n) begin
      ocnt <= 2'd0;
    end else begin
      ocnt <= ocnt + {1'b0, o_wr} - {1'b0, o_pop};
    end
    // head ob0, second ob1
    if (o_pop) begin
      if (ocnt == 2'd2)      ob0 <= ob1;
      else if (o_wr)         ob0 <= o_wd;
      if (ocnt == 2'd2 && o_wr) ob1 <= o_wd;
    end else if (o_wr) begin
      if (ocnt == 2'd0) ob0 <= o_wd;
      else              ob1 <= o_wd;
    end
  end
  assign rec_valid = (ocnt != 2'd0);
  assign {rec_x, rec_y, rec_score, rec_dv, rec_bin, rec_desc} = ob0;

  // ------------------------------------------------------------ keypoint engine control
  localparam [2:0] S_IDLE = 3'd0, S_P1 = 3'd1, S_BIN = 3'd2, S_STEER = 3'd3, S_OUT = 3'd4;
  reg  [2:0]  bst;
  reg         rd_busy;
  reg  [5:0]  rc;
  reg  [10:0] ra_save;
  reg  [10:0] k_x, k_y;
  reg  [7:0]  k_s;
  reg         ending;
  wire        bg_busy = (bst != S_IDLE);

  assign stall_req = rd_busy || (pop_due && (bg_busy || o_fe));
  assign busy      = bg_busy;

  // pop at the capture pin (adv implies !stall_req, i.e. engine idle and output room)
  wire pop_pin   = adv && pop_due;
  wire cap_v     = pop_pin && h_dv;
  // capture preparation without adv (timing): while the engine is idle, the column processor's
  // accumulator clear and the capture registers are (re)loaded from the FIFO head every cycle; the real capture (cap_v, with adv) is one of these cycles, after which bg_busy holds
  // them.  Results are identical: accumulators are only used after cap_v, k_* only while busy.
  wire cap_pre   = !bg_busy;
  wire cap_i     = pop_pin && !h_dv;
  wire drain_pop = ending && !bg_busy && !clr && kq_valid && !o_full;
  assign kq_pop  = pop_pin || drain_pop;

  always @(posedge clk) begin
    if (adv) ra_save <= pxn;
  end

  // sequencer reads of the raw line buffer
  reg        s_re;
  reg [10:0] s_ra;
  reg        cv;          // column valid next cycle (RAM output)
  reg [5:0]  cvi;
  always @(*) begin
    s_re = 1'b0;
    s_ra = ra_save;
    if (rd_busy) begin
      s_re = 1'b1;
      s_ra = (rc == 6'd35) ? ra_save : (k_x - 11'd17 + {5'd0, rc});
    end
  end

  wire [279:0] lb_q;
  fbe_orb_lb #(.DEPTH(DEPTH), .AW(AW)) u_lb (
    .clk(clk), .adv(adv), .pix(pix), .waddr(px[AW-1:0]), .raddr(pxn[AW-1:0]),
    .sre(s_re), .saddr(s_ra[AW-1:0]), .rq(lb_q)
  );
  /* verilator lint_off UNUSEDSIGNAL */
  wire unused_ok = &{1'b0, px_nxt, pxn, s_ra};   // upper address bits when DEPTH <= 1024
  /* verilator lint_on UNUSEDSIGNAL */

  wire         pwe, mdone, bdone, sdone;
  wire [4:0]   pwa, bin;
  wire [247:0] pwd;
  wire signed [23:0] m10, m01;
  wire [255:0] sdesc;

  fbe_orb_colproc u_col (
    .clk(clk), .rst_n(rst_n), .clr(clr), .start(cap_pre),
    .cvalid(cv), .cidx(cvi), .col(lb_q),
    .pwe(pwe), .pwa(pwa), .pwd(pwd), .mdone(mdone), .m10(m10), .m01(m01)
  );

  fbe_orb_bin u_bin (
    .clk(clk), .rst_n(rst_n), .clr(clr), .start(mdone),
    .m10(m10), .m01(m01), .done(bdone), .bin(bin)
  );

  fbe_orb_steer u_steer (
    .clk(clk), .rst_n(rst_n), .clr(clr), .start(bdone), .bin(bin),
    .pwe(pwe), .pwa(pwa), .pwd(pwd), .done(sdone), .desc(sdesc)
  );

  always @(posedge clk) begin
    if (clr_any) begin
      bst     <= S_IDLE;
      rd_busy <= 1'b0;
      rc      <= 6'd0;
      cv      <= 1'b0;
    end else begin
      cv <= rd_busy && (rc != 6'd35);
      if (rd_busy) begin
        if (rc == 6'd35) rd_busy <= 1'b0;
        rc <= rc + 6'd1;
      end
      case (bst)
        S_IDLE:  if (cap_v) begin
                   bst     <= S_P1;
                   rd_busy <= 1'b1;
                   rc      <= 6'd0;
                 end
        S_P1:    if (mdone) bst <= S_BIN;
        S_BIN:   if (bdone) bst <= S_STEER;
        S_STEER: if (sdone) bst <= S_OUT;
        default: if (!o_full) bst <= S_IDLE;
      endcase
    end
    cvi <= rc;
    if (cap_pre) begin
      k_x <= h_x;
      k_y <= h_y;
      k_s <= h_s;
    end
  end

  wire bg_wr = (bst == S_OUT) && !o_full;
  // (pw never coincides with bg_wr: a pop with adv needs an idle engine, and a pop of an invalid
  //  keypoint does not start it; nor with drain_pop, which needs `ending`, i.e. no adv)
  assign o_wr = bg_wr || pw || drain_pop;
  assign o_wd = bg_wr ? {k_x, k_y, k_s, 1'b1, bin, sdesc}
              : pw    ? {pw_d[10:0], pw_d[21:11], pw_d[29:22], 1'b0, 5'd0, 256'd0}
                      : {h_x, h_y, h_s, 1'b0, 5'd0, 256'd0};
  always @(posedge clk) begin
    if (clr_any) pw <= 1'b0;
    else         pw <= cap_i;
    pw_d <= {h_s, h_y, h_x};          // used only in the cycle after cap_i (head of cycle cap_i)
  end

  // ------------------------------------------------------------ registered adv permission
  // stall_req(t+1) = rd_busy(t+1) | pop_due(t+1) & (bg_busy(t+1) | o_full(t+1)); every term is
  // over-approximated from the state and adv of cycle t (see header).
  wire [10:0] an_x   = (cx == k_wpm1) ? 11'd0 : cx + 11'd1;
  wire [10:0] an_y   = (cx == k_wpm1) ? cy + 11'd1 : cy;
  wire        an_mv  = adv && c_on;
  wire        an_eqc = (h_x == cx) && (h_y == cy);
  wire        an_eqn = (h_x == an_x) && (h_y == an_y);
  wire        an_con = c_on || (pre == 6'd1);
  wire        an_pd  = kq_pop   ? (kq_count > {{(KCW-1){1'b0}}, 1'b1}) :
                       kq_valid ? (an_con && (an_mv ? an_eqn : an_eqc)) :
                                  (kq_count != {KCW{1'b0}});
  wire        an_rd  = rd_busy ? (rc != 6'd35) : cap_v;
  wire        an_bg  = bg_busy || cap_v;
  wire        an_of  = (ocnt == 2'd2) || (ocnt == 2'd1 && (o_wr || cap_i)) || (o_wr && cap_i);
  always @(posedge clk) begin
    if (clr_any)
      adv_ok <= 1'b0;
    else
      adv_ok <= !(an_rd || (an_pd && (an_bg || an_of)));
  end

  // ------------------------------------------------------------ end of frame
  always @(posedge clk) begin
    if (clr_any) begin
      ending <= 1'b0;
      done   <= 1'b0;
    end else begin
      done <= 1'b0;
      if (frame_end) ending <= 1'b1;
      if (ending && !bg_busy && (kq_count == {KCW{1'b0}}) && !kq_valid && (ocnt == 2'd0) && !o_wr) begin
        ending <= 1'b0;
        done   <= 1'b1;
      end
    end
  end

  // ------------------------------------------------------------ counters
  always @(posedge clk) begin
    if (clr_any) begin
      c_acc          <= 24'd0;
      cnt_detected   <= 24'd0;
      cnt_emitted    <= 24'd0;
      cnt_drop_maxkp <= 24'd0;
      cnt_drop_fifo  <= 24'd0;
    end else begin
      if (det)                         cnt_detected   <= cnt_detected + 24'd1;
      if (accept)                      c_acc          <= c_acc + 24'd1;
      if (o_wr)                        cnt_emitted    <= cnt_emitted + 24'd1;
      if (det && rej_max)              cnt_drop_maxkp <= cnt_drop_maxkp + 24'd1;
      if (det && !rej_max && rej_fifo) cnt_drop_fifo  <= cnt_drop_fifo + 24'd1;
    end
  end

`ifndef SYNTHESIS
  always @(posedge clk) begin
    if (rst_n) begin
      assert (!(adv && stall_req)) else $error("fbe_orb_desc: adv while stall_req");
      assert (!(adv_ok && stall_req)) else $error("fbe_orb_desc: adv_ok while stall_req");
      assert (!adv || pxn == px_nxt) else $error("fbe_orb_desc: pxn %0d != px_nxt %0d", pxn, px_nxt);
      assert (!(adv && clr)) else $error("fbe_orb_desc: adv together with clr");
      assert (!(o_wr && o_full && !o_pop)) else $error("fbe_orb_desc: output buffer overflow");
      assert (!(pw && (bg_wr || drain_pop))) else $error("fbe_orb_desc: record write collision");
      assert (!(adv && ending)) else $error("fbe_orb_desc: adv after frame_end");
      // the FIFO head must be captured exactly when the centre reaches it
      if (adv && kq_valid && c_on && !clr)
        assert ((h_y > cy) || (h_y == cy && h_x >= cx))
          else $error("fbe_orb_desc: missed capture for kp (%0d,%0d) at centre (%0d,%0d)",
                      h_x, h_y, cx, cy);
    end
  end
`endif
endmodule
`default_nettype wire
