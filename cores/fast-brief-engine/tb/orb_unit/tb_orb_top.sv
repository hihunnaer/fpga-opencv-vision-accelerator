// Simulation wrapper for the fbe_orb_desc unit test: one pyramid level =
// fbe_fast_nms (LAT 7) + fbe_orb_desc on the same pin bus.
`default_nettype none
module tb_orb_top #(parameter MAX_W = 640, parameter KP_FIFO_DEPTH = 1024) (
  input  wire         clk, rst_n, clr, adv,
  input  wire [7:0]   pix,
  input  wire [10:0]  px, py, cfg_w, cfg_h,
  input  wire [7:0]   cfg_t,
  input  wire         cfg_nms,
  input  wire [20:0]  cfg_max_kp,
  input  wire [10:0]  cfg_limit,
  input  wire         frame_end,
  input  wire         rec_ready,
  output wire         stall_req,
  output wire         rec_valid,
  output wire [10:0]  rec_x, rec_y,
  output wire [7:0]   rec_score,
  output wire         rec_dv,
  output wire [4:0]   rec_bin,
  output wire [255:0] rec_desc,
  output wire         done,
  output wire [23:0]  cnt_detected, cnt_emitted, cnt_drop_maxkp, cnt_drop_fifo,
  output wire         busy
);
  wire        kv;
  wire [10:0] kx, ky;
  wire [7:0]  ks;
  fbe_fast_nms #(.MAX_W(MAX_W)) u_fast (
    .clk(clk), .rst_n(rst_n), .clr(clr), .adv(adv), .pix(pix), .px(px), .py(py),
    .cfg_w(cfg_w), .cfg_h(cfg_h), .cfg_t(cfg_t), .cfg_nms(cfg_nms),
    .kp_valid(kv), .kp_x(kx), .kp_y(ky), .kp_score(ks)
  );
  fbe_orb_desc #(.MAX_W(MAX_W), .KP_FIFO_DEPTH(KP_FIFO_DEPTH)) u_dut (
    .clk(clk), .rst_n(rst_n), .clr(clr), .adv(adv), .pix(pix), .px(px), .py(py),
    .cfg_w(cfg_w), .cfg_h(cfg_h), .cfg_max_kp(cfg_max_kp), .cfg_limit(cfg_limit),
    .kp_valid(kv), .kp_x(kx), .kp_y(ky), .kp_score(ks),
    .stall_req(stall_req), .rec_valid(rec_valid), .rec_ready(rec_ready),
    .rec_x(rec_x), .rec_y(rec_y), .rec_score(rec_score), .rec_dv(rec_dv), .rec_bin(rec_bin),
    .rec_desc(rec_desc), .frame_end(frame_end), .done(done),
    .cnt_detected(cnt_detected), .cnt_emitted(cnt_emitted), .cnt_drop_maxkp(cnt_drop_maxkp),
    .cnt_drop_fifo(cnt_drop_fifo), .busy(busy)
  );
`ifndef SYNTHESIS
  initial begin
    if (u_fast.LAT != u_dut.LAT) $fatal(1, "tb_orb_top: FAST LAT %0d != orb L %0d", u_fast.LAT, u_dut.LAT);
  end
`endif
endmodule
`default_nettype wire
