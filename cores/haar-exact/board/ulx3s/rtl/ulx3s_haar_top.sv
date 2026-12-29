// ULX3S (LFE5U-85F, CABGA381) DVI demo top: PLL, reset, haar_demo, ODDRX1F TMDS outputs.
// The GPDI lanes are pseudo-differential LVCMOS33D outputs: only the _dp ports exist here,
// the toolchain drives the complementary _dn pad of each pair (see ulx3s_haar.lpf).
// Bitstream built, NOT tested on hardware.
// SPDX-License-Identifier: MIT
module ulx3s_haar_top #(
  parameter integer W = 320,
  parameter integer H = 240,
  parameter integer NSCALES = 25,
  parameter integer NWRITES = 5697,
  parameter integer NSEG = 4,
  parameter         IMG_HEX  = "board/ulx3s/gen/img_320x240.hex",
  parameter         DATA_HEX = "board/ulx3s/gen/cfg_320x240_data.hex",
  parameter         SEG_HEX  = "board/ulx3s/gen/cfg_320x240_seg.hex",
  parameter         SCL_HEX  = "board/ulx3s/gen/scl_320x240.hex",
  parameter         ROM_FILE = "rtl/gen/cascade_rom.hex"
) (
  input  logic       clk_25mhz,
  output logic [3:0] gpdi_dp,      // {clock, red, green, blue}
  output logic [7:0] led,
  output logic       wifi_gpio0    // keep the ESP32 from taking over (ULX3S convention)
);
  logic clk125, clk25, clk50, locked;
  ecp5_pll u_pll (.clkin(clk_25mhz), .clk125(clk125), .clk25(clk25), .clk50(clk50), .locked(locked));

  logic [3:0] d0, d1;
  /* verilator lint_off PINCONNECTEMPTY */
  haar_demo #(.W(W), .H(H), .NSCALES(NSCALES), .NWRITES(NWRITES), .NSEG(NSEG),
              .IMG_HEX(IMG_HEX), .DATA_HEX(DATA_HEX), .SEG_HEX(SEG_HEX), .SCL_HEX(SCL_HEX),
              .ROM_FILE(ROM_FILE), .NENG(2), .NCOPY(2), .MAX_W(320), .MAX_H(240), .COEF_AW(13)) u_demo (
    .clk25(clk25), .clk50(clk50), .clk125(clk125), .arst(!locked),
    .tmds_d0(d0), .tmds_d1(d1), .led(led),
    .dbg_wr(), .dbg_wr_addr(), .dbg_wr_data(), .dbg_rec(), .dbg_rec_data(),
    .dbg_cfg_done(), .dbg_frames(), .dbg_disp_bank());
  /* verilator lint_on PINCONNECTEMPTY */

  genvar k;
  generate
    for (k = 0; k < 4; k = k + 1) begin : g_ddr
      ODDRX1F u_oddr (.SCLK(clk125), .RST(1'b0), .D0(d0[k]), .D1(d1[k]), .Q(gpdi_dp[k]));
    end
  endgenerate

  assign wifi_gpio0 = 1'b1;
endmodule
