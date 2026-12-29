// Simulation wrapper: fbe_brief + its LAT/PATCH exported as ports for the C++ harness.
`default_nettype none
module tb_brief_top #(parameter MAX_W = 1280, parameter PATCH = 25) (
  input  wire         clk, rst_n, clr, adv,
  input  wire [7:0]   pix,
  input  wire [10:0]  px, py, cfg_w,
  output wire [255:0] desc,
  output wire [7:0]   lat,
  output wire [7:0]   patch
);
  fbe_brief #(.MAX_W(MAX_W), .PATCH(PATCH)) u_dut (
    .clk(clk), .rst_n(rst_n), .clr(clr), .adv(adv),
    .pix(pix), .px(px), .py(py), .cfg_w(cfg_w), .desc(desc)
  );
  assign lat   = u_dut.LAT;
  assign patch = PATCH[7:0];
endmodule
`default_nettype wire
