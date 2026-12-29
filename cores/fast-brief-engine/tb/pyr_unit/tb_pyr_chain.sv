// Test wrapper: level-0 pin bus -> fbe_pyrdown -> fbe_lvl_raster (level 1)
//               -> fbe_pyrdown -> fbe_lvl_raster (level 2).
// stall_dn1 = rnd_stall1 | stall_up2 delayed by LAG cycles (producer reacting late);
// stall_dn2 = rnd_stall2.  The level-0 generator (C++) applies its own LAG to stall_up1.
`default_nettype none
/* verilator lint_off PINCONNECTEMPTY */
module tb_pyr_chain #(
  parameter FIFO_DEPTH = 32,
  parameter AF_MARGIN  = 4,
  parameter LAG        = 0
) (
  input  wire        clk,
  input  wire        rst_n,
  // level 0 pin bus
  input  wire        clr0,
  input  wire        adv0,
  input  wire [7:0]  pix0,
  input  wire [10:0] px0,
  input  wire [10:0] py0,
  input  wire [10:0] cfg_w0,
  input  wire [10:0] cfg_h0,
  output wire        stall_up1,
  // random back-end stalls
  input  wire        rnd_stall1,
  input  wire        rnd_stall2,
  output wire        stall_dn1,
  // level 1 bus
  output wire        adv1,
  output wire [7:0]  pix1,
  output wire [10:0] px1,
  output wire [10:0] py1,
  output wire        clr1,
  output wire [10:0] cfg_w1,
  output wire [10:0] cfg_h1,
  output wire        done1,
  // level 2 bus
  output wire        adv2,
  output wire [7:0]  pix2,
  output wire [10:0] px2,
  output wire [10:0] py2,
  output wire        clr2,
  output wire [10:0] cfg_w2,
  output wire [10:0] cfg_h2,
  output wire        done2,
  output wire        stall_up2
);
  wire        pv0, pv1;
  wire [7:0]  pp0, pp1;
  wire [10:0] pxo0, pyo0, pxo1, pyo1;

  fbe_pyrdown #(.MAX_W(1280)) u_pd0 (
    .clk(clk), .rst_n(rst_n), .clr(clr0), .adv(adv0), .pix(pix0), .px(px0), .py(py0),
    .cfg_w(cfg_w0), .cfg_h(cfg_h0),
    .po_valid(pv0), .po_pix(pp0), .po_x(pxo0), .po_y(pyo0));

  fbe_lvl_raster #(.MAX_W(640), .FIFO_DEPTH(FIFO_DEPTH), .AF_MARGIN(AF_MARGIN)) u_r1 (
    .clk(clk), .rst_n(rst_n), .clr(clr0), .cfg_w(cfg_w0), .cfg_h(cfg_h0),
    .in_valid(adv0 && pv0), .in_pix(pp0), .in_x(pxo0), .in_y(pyo0), .stall_up(stall_up1),
    .stall_dn(stall_dn1), .cfg_w_o(cfg_w1), .cfg_h_o(cfg_h1),
    .adv_o(adv1), .go(), .pix_o(pix1), .px_o(px1), .py_o(py1), .clr_o(clr1), .frame_done(done1));

  fbe_pyrdown #(.MAX_W(640)) u_pd1 (
    .clk(clk), .rst_n(rst_n), .clr(clr1), .adv(adv1), .pix(pix1), .px(px1), .py(py1),
    .cfg_w(cfg_w1), .cfg_h(cfg_h1),
    .po_valid(pv1), .po_pix(pp1), .po_x(pxo1), .po_y(pyo1));

  fbe_lvl_raster #(.MAX_W(320), .FIFO_DEPTH(FIFO_DEPTH), .AF_MARGIN(AF_MARGIN)) u_r2 (
    .clk(clk), .rst_n(rst_n), .clr(clr1), .cfg_w(cfg_w1), .cfg_h(cfg_h1),
    .in_valid(adv1 && pv1), .in_pix(pp1), .in_x(pxo1), .in_y(pyo1), .stall_up(stall_up2),
    .stall_dn(rnd_stall2), .cfg_w_o(cfg_w2), .cfg_h_o(cfg_h2),
    .adv_o(adv2), .go(), .pix_o(pix2), .px_o(px2), .py_o(py2), .clr_o(clr2), .frame_done(done2));

  // stall_up2 seen by level 1 LAG cycles late
  reg [3:0] sh;
  always @(posedge clk) sh <= {sh[2:0], stall_up2};
  wire [4:0] su2_hist = {sh, stall_up2};    // [k] = stall_up2 k cycles ago
  assign stall_dn1 = rnd_stall1 || su2_hist[LAG];
endmodule
`default_nettype wire
