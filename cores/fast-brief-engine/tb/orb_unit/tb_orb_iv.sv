// Icarus smoke test for fbe_orb_desc (+ fbe_fast_nms): one frame from a $readmemh image, adv held
// low while stall_req (and on a pseudo-random 1/4 of cycles), rec_ready toggling; records and
// counters are written to a text file and compared with the golden by tb/orb_unit/iv_smoke.py.
// Plusargs: +img=<hex file> +out=<file> +W=<w> +H=<h> +T=<t> +NMS=<0|1>
`timescale 1ns/1ps
`default_nettype none
module tb_orb_iv;
  reg clk = 0, rst_n = 0, clr = 0, adv = 0, frame_end = 0, rec_ready = 0;
  reg [7:0] pix = 0;
  reg [10:0] px = 0, py = 0;
  reg [10:0] cfg_w, cfg_h;
  reg [7:0] cfg_t;
  reg cfg_nms;
  wire stall_req, rec_valid, rec_dv, done, busy;
  wire [10:0] rec_x, rec_y;
  wire [7:0] rec_score;
  wire [4:0] rec_bin;
  wire [255:0] rec_desc;
  wire [23:0] c_det, c_emi, c_dmax, c_dfifo;
  tb_orb_top #(.MAX_W(640), .KP_FIFO_DEPTH(1024)) dut (
    .clk(clk), .rst_n(rst_n), .clr(clr), .adv(adv), .pix(pix), .px(px), .py(py),
    .cfg_w(cfg_w), .cfg_h(cfg_h), .cfg_t(cfg_t), .cfg_nms(cfg_nms), .cfg_max_kp(21'h1fffff),
    .cfg_limit(11'd1024), .frame_end(frame_end), .rec_ready(rec_ready), .stall_req(stall_req),
    .rec_valid(rec_valid), .rec_x(rec_x), .rec_y(rec_y), .rec_score(rec_score), .rec_dv(rec_dv),
    .rec_bin(rec_bin), .rec_desc(rec_desc), .done(done), .cnt_detected(c_det),
    .cnt_emitted(c_emi), .cnt_drop_maxkp(c_dmax), .cnt_drop_fifo(c_dfifo), .busy(busy));
  always #5 clk = ~clk;

  reg [7:0] img [0:640*480-1];
  reg [1023:0] fimg, fout;
  integer W, H, T, NMS, fo, p, npins, wp, lfsr, guard;
  initial begin
    if (!$value$plusargs("img=%s", fimg)) $fatal(1, "need +img");
    if (!$value$plusargs("out=%s", fout)) $fatal(1, "need +out");
    if (!$value$plusargs("W=%d", W)) W = 64;
    if (!$value$plusargs("H=%d", H)) H = 48;
    if (!$value$plusargs("T=%d", T)) T = 20;
    if (!$value$plusargs("NMS=%d", NMS)) NMS = 1;
    $readmemh(fimg, img);
    fo = $fopen(fout, "w");
    cfg_w = W; cfg_h = H; cfg_t = T; cfg_nms = NMS;
    lfsr = 32'h1234567;
    repeat (5) @(posedge clk);
    rst_n = 1;
    repeat (3) @(posedge clk);
    clr = 1; @(posedge clk); clr = 0;
    wp = W + 16; npins = wp * (H + 1); p = 0;
    while (p < npins) begin
      @(negedge clk);
      lfsr = {lfsr[30:0], lfsr[31] ^ lfsr[21] ^ lfsr[1] ^ lfsr[0]};
      if (stall_req || lfsr[1:0] == 2'b00) begin
        adv = 0;
      end else begin
        adv = 1; px = p % wp; py = p / wp;
        pix = ((p % wp) < W && (p / wp) < H) ? img[(p / wp) * W + (p % wp)] : 8'd0;
        p = p + 1;
      end
    end
    @(negedge clk); adv = 0; frame_end = 1;
    @(negedge clk); frame_end = 0;
    guard = 0;
    while (!done && guard < 2000000) begin @(negedge clk); guard = guard + 1; end
    $fwrite(fo, "C %0d %0d %0d %0d\n", c_det, c_emi, c_dmax, c_dfifo);
    $fclose(fo);
    $finish;
  end
  // rec_ready pattern and record capture
  always @(negedge clk) rec_ready <= lfsr[3] | lfsr[5];
  always @(posedge clk) begin
    if (rst_n && rec_valid && rec_ready)
      $fwrite(fo, "R %0d %0d %0d %0d %0d %064h\n", rec_x, rec_y, rec_score, rec_dv, rec_bin, rec_desc);
    if (rst_n && adv && stall_req) $fatal(1, "adv while stall_req");
  end
endmodule
`default_nettype wire
