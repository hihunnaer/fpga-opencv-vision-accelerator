// ULX3S (ECP5 LFE5U-85F) top for the DVI demo (stretch goal).
// *** Bitstream generated but NEVER TESTED ON HARDWARE ***
// clk_25mhz -> PLL: 125 MHz shift clock + 25 MHz pixel clock (same VCO, phase-aligned);
// dvi_core in the pixel domain; 10:1 TMDS serialization as 5 x 2 bits per pixel
// into ODDRX1F (250 Mb/s per lane); gpdi_dp[3] = TMDS clock (pattern 0000011111).
// gpdi_dp are pseudo-differential (IO_TYPE LVCMOS33D in ulx3s.lpf).
// CSI2 = 1: self-test build, the test pattern goes through an on-chip CSI-2 link (dvi_core
// header); led[4] = CSI-2 receiver error seen, led[5] blinks with its frame counter.
module ulx3s_top #(
    parameter CSI2 = 0
) (
    input  logic       clk_25mhz,
    output logic [3:0] gpdi_dp,
    output logic [7:0] led
);
    logic clk_shift, clk_pixel, pll_locked;
    pll_dvi u_pll (.clkin(clk_25mhz), .clk_shift(clk_shift), .clk_pixel(clk_pixel), .locked(pll_locked));

    // reset: held until the PLL is locked, then 16 more pixel clocks
    logic [4:0] rc;
    logic       rst;
    always_ff @(posedge clk_pixel or negedge pll_locked) begin
        if (!pll_locked)     rc <= '0;
        else if (!rc[4])     rc <= rc + 5'd1;
    end
    assign rst = !rc[4];

    logic [9:0] tr, tg, tb;
    logic       cfg_done, locked;
    logic [15:0] resyncs, csi_errs, csi_frames;
    dvi_core #(.CSI2(CSI2)) u_core (.clk(clk_pixel), .rst, .tmds_r(tr), .tmds_g(tg), .tmds_b(tb),
                     .cfg_done, .locked, .resyncs, .csi_errs, .csi_frames);

    // serializer (shift domain): load every 5th cycle, 2 bits per cycle (LSB first)
    logic [2:0] ph;
    logic [9:0] sr, sg, sb, sc;
    always_ff @(posedge clk_shift) begin
        if (ph == 3'd4) begin
            ph <= 3'd0;
            sr <= tr; sg <= tg; sb <= tb; sc <= 10'b0000011111;
        end else begin
            ph <= ph + 3'd1;
            sr <= {2'b00, sr[9:2]}; sg <= {2'b00, sg[9:2]}; sb <= {2'b00, sb[9:2]}; sc <= {2'b00, sc[9:2]};
        end
    end
    ODDRX1F u_ob (.D0(sb[0]), .D1(sb[1]), .SCLK(clk_shift), .RST(1'b0), .Q(gpdi_dp[0]));
    ODDRX1F u_og (.D0(sg[0]), .D1(sg[1]), .SCLK(clk_shift), .RST(1'b0), .Q(gpdi_dp[1]));
    ODDRX1F u_or (.D0(sr[0]), .D1(sr[1]), .SCLK(clk_shift), .RST(1'b0), .Q(gpdi_dp[2]));
    ODDRX1F u_oc (.D0(sc[0]), .D1(sc[1]), .SCLK(clk_shift), .RST(1'b0), .Q(gpdi_dp[3]));

    assign led = {2'd0, csi_frames[3], csi_errs != 16'd0, resyncs != 16'd0, locked, cfg_done, pll_locked};
endmodule
