// orb_syn_wrap -- out-of-context timing wrapper for fbe_orb_desc (synthesis / P&R only).
// Every input and output passes through a register (nextpnr then times all paths
// register-to-register); the configuration is loaded through a serial chain and the
// 256-bit descriptor / counters are XOR-folded so that the I/O fits the CABGA381 package.
// Not functionally equivalent; never simulate this as a DUT.
`default_nettype none
module orb_syn_wrap #(parameter integer MAX_W = 1280) (
  input  wire        clk,
  input  wire        rst_n,
  input  wire        cfg_sin,       // serial config: {cfg_w, cfg_h, cfg_max_kp, cfg_limit}
  input  wire        clr, adv, frame_end, rec_ready,
  input  wire [7:0]  pix,
  input  wire [10:0] px, py,
  input  wire        kp_valid,
  input  wire [10:0] kp_x, kp_y,
  input  wire [7:0]  kp_score,
  output reg         stall_req, rec_valid, rec_dv, done, busy,
  output reg  [10:0] rec_x, rec_y,
  output reg  [7:0]  rec_score,
  output reg  [4:0]  rec_bin,
  output reg  [15:0] desc_fold,
  output reg  [23:0] cnt_fold
);
  reg [53:0] cfg;
  reg        rst_r, clr_r, adv_r, fe_r, rdy_r, kv_r;
  reg [7:0]  pix_r, ks_r;
  reg [10:0] px_r, py_r, kx_r, ky_r;
  always @(posedge clk) begin
    cfg   <= {cfg[52:0], cfg_sin};
    rst_r <= rst_n; clr_r <= clr; adv_r <= adv; fe_r <= frame_end; rdy_r <= rec_ready;
    pix_r <= pix; px_r <= px; py_r <= py;
    kv_r  <= kp_valid; kx_r <= kp_x; ky_r <= kp_y; ks_r <= kp_score;
  end
  wire        w_stall, w_rv, w_dv, w_done, w_busy;
  wire [10:0] w_x, w_y;
  wire [7:0]  w_s;
  wire [4:0]  w_bin;
  wire [255:0] w_desc;
  wire [23:0] c0, c1, c2, c3;
  fbe_orb_desc #(.MAX_W(MAX_W)) u_dut (
    .clk(clk), .rst_n(rst_r), .clr(clr_r), .adv(adv_r), .pix(pix_r), .px(px_r), .py(py_r),
    .cfg_w(cfg[53:43]), .cfg_h(cfg[42:32]), .cfg_max_kp(cfg[31:11]), .cfg_limit(cfg[10:0]),
    .kp_valid(kv_r), .kp_x(kx_r), .kp_y(ky_r), .kp_score(ks_r),
    .stall_req(w_stall), .rec_valid(w_rv), .rec_ready(rdy_r),
    .rec_x(w_x), .rec_y(w_y), .rec_score(w_s), .rec_dv(w_dv), .rec_bin(w_bin), .rec_desc(w_desc),
    .frame_end(fe_r), .done(w_done),
    .cnt_detected(c0), .cnt_emitted(c1), .cnt_drop_maxkp(c2), .cnt_drop_fifo(c3), .busy(w_busy)
  );
  integer i;
  reg [15:0] f;
  always @(*) begin
    f = 16'd0;
    for (i = 0; i < 16; i = i + 1) f = f ^ w_desc[16*i +: 16];
  end
  always @(posedge clk) begin
    stall_req <= w_stall; rec_valid <= w_rv; rec_dv <= w_dv; done <= w_done; busy <= w_busy;
    rec_x <= w_x; rec_y <= w_y; rec_score <= w_s; rec_bin <= w_bin;
    desc_fold <= f;
    cnt_fold  <= c0 ^ c1 ^ c2 ^ c3;
  end
endmodule
`default_nettype wire
