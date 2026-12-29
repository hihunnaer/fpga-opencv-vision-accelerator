// fbe_v2_level -- one v2 pyramid level back end (docs/spec_v2.md sections 1, 3):
//   fbe_fast_nms (FAST-9/16 + NMS, LAT 7) + fbe_orb_desc (admission, kp FIFO, orientation,
//   steered BRIEF-256) on the same level pin bus.
//
// adv: the level's pin-bus advance is `go && adv_ok` (adv_ok = fbe_orb_desc's registered
// permission); two separate fbe_v2_advbuf copies drive the FAST and the orb enables.  The top
// builds further copies for the pyramid / skid from the same go and adv_ok.
//
// Counter snapshot (abort support): fbe_orb_desc clears its counters on clr.  The pre-clear
// values are captured in the clr cycle (sn_*): an aborted frame's footer uses the snapshot,
// a normally finished frame uses the live counters (stable after done).  The level's adv is
// never 1 together with its clr, so the counters cannot change in the clr cycle.
`default_nettype none
module fbe_v2_level #(
  parameter integer MAX_W         = 1280,
  parameter integer KP_FIFO_DEPTH = 1024
) (
  input  wire         clk,
  input  wire         rst_n,
  input  wire         clr,
  input  wire         go,
  output wire         adv_ok,
  input  wire [7:0]   pix_f,     // pin bus copy for the FAST (same value as pix/px/py)
  input  wire [10:0]  px_f,
  input  wire [10:0]  py_f,
  input  wire [7:0]   pix,       // pin bus copy for the orb back end
  input  wire [10:0]  px,
  input  wire [10:0]  py,
  input  wire [10:0]  cfg_w,
  input  wire [10:0]  cfg_h,
  input  wire [7:0]   cfg_t,
  input  wire         cfg_nms,
  input  wire [20:0]  cfg_max_kp,
  input  wire [10:0]  cfg_limit,
  input  wire         frame_end,
  output wire         stall_req,
  output wire         rec_valid,
  input  wire         rec_ready,
  output wire [10:0]  rec_x,
  output wire [10:0]  rec_y,
  output wire [7:0]   rec_score,
  output wire         rec_dv,
  output wire [4:0]   rec_bin,
  output wire [255:0] rec_desc,
  output wire         done,
  output wire [23:0]  cnt_detected,
  output wire [23:0]  cnt_drop_maxkp,
  output wire [23:0]  cnt_drop_fifo,
  output reg  [23:0]  sn_detected,
  output reg  [23:0]  sn_drop_maxkp,
  output reg  [23:0]  sn_drop_fifo,
  output wire         busy
);
  wire        adv_f, adv;
  fbe_v2_advbuf u_ab_f (.go(go), .ok(adv_ok), .y(adv_f));
  fbe_v2_advbuf u_ab_o (.go(go), .ok(adv_ok), .y(adv));

  wire        kv;
  wire [10:0] kx, ky;
  wire [7:0]  ks;

  // keep_hierarchy on both instances: Yosys must not merge their identical read-ahead address
  // logic (px_nxt), which would make one central copy drive line-buffer RAMs of both blocks
  (* keep_hierarchy *)
  fbe_fast_nms #(.MAX_W(MAX_W)) u_fast (
    .clk(clk), .rst_n(rst_n), .clr(clr), .adv(adv_f), .pix(pix_f), .px(px_f), .py(py_f),
    .cfg_w(cfg_w), .cfg_h(cfg_h), .cfg_t(cfg_t), .cfg_nms(cfg_nms),
    .kp_valid(kv), .kp_x(kx), .kp_y(ky), .kp_score(ks)
  );

  /* verilator lint_off PINCONNECTEMPTY */
  (* keep_hierarchy *)
  fbe_orb_desc #(.MAX_W(MAX_W), .KP_FIFO_DEPTH(KP_FIFO_DEPTH)) u_orb (
    .clk(clk), .rst_n(rst_n), .clr(clr), .adv(adv), .pix(pix), .px(px), .py(py),
    .cfg_w(cfg_w), .cfg_h(cfg_h), .cfg_max_kp(cfg_max_kp), .cfg_limit(cfg_limit),
    .kp_valid(kv), .kp_x(kx), .kp_y(ky), .kp_score(ks),
    .stall_req(stall_req), .adv_ok(adv_ok), .rec_valid(rec_valid), .rec_ready(rec_ready),
    .rec_x(rec_x), .rec_y(rec_y), .rec_score(rec_score), .rec_dv(rec_dv), .rec_bin(rec_bin),
    .rec_desc(rec_desc), .frame_end(frame_end), .done(done),
    .cnt_detected(cnt_detected), .cnt_emitted(), .cnt_drop_maxkp(cnt_drop_maxkp),
    .cnt_drop_fifo(cnt_drop_fifo), .busy(busy)
  );
  /* verilator lint_on PINCONNECTEMPTY */

  always @(posedge clk) begin
    if (!rst_n) begin
      sn_detected   <= 24'd0;
      sn_drop_maxkp <= 24'd0;
      sn_drop_fifo  <= 24'd0;
    end else if (clr) begin
      sn_detected   <= cnt_detected;
      sn_drop_maxkp <= cnt_drop_maxkp;
      sn_drop_fifo  <= cnt_drop_fifo;
    end
  end

`ifndef SYNTHESIS
  initial begin
    if (u_fast.LAT != u_orb.LAT)
      $fatal(1, "fbe_v2_level: FAST LAT %0d != orb L %0d", u_fast.LAT, u_orb.LAT);
  end
`endif
endmodule
`default_nettype wire
