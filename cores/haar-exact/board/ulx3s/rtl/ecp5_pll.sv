// ECP5 EHXPLLL: 25 MHz in -> 125 MHz (TMDS DDR bit clock), 25 MHz (pixel), 50 MHz (detector).
//
// Parameters in the style of prjtrellis `ecppll` (same filter attributes, same CPHASE rule).
// `ecppll -i 25 -o 125 --clkout1 25 --clkout2 50` picks VCO = 625 MHz to hit 125 MHz exactly,
// which makes the 50 MHz output 52.08 MHz (625/12).  All three outputs are exact only with a
// VCO that is a common multiple of 125, 50 and 25 MHz inside the 400..800 MHz VCO range,
// i.e. 500 MHz (or 750 MHz; 500 is chosen, the lower one):
//   CLKI_DIV = 1      -> f_PFD = 25 MHz
//   CLKOP_DIV = 4     -> 500/4  = 125 MHz, feedback from CLKOP:
//   CLKFB_DIV = 5     -> 125/5  = 25 MHz = f_PFD   (VCO = 25*5*4 = 500 MHz)
//   CLKOS_DIV = 20    -> 500/20 = 25 MHz
//   CLKOS2_DIV = 10   -> 500/10 = 50 MHz
//   CPHASE: ecppll uses (CLKOP_DIV-1)/2 = 1 for CLKOP and the same value for every 0-degree
//   secondary output (phase p adds DIV*p/360), FPHASE = 0.  So all outputs are 0-degree
//   phase-aligned; the design does not rely on it (see dvi_tx.sv for the 25->125 crossing).
// SPDX-License-Identifier: MIT
module ecp5_pll (
  input  logic clkin,     // 25 MHz
  output logic clk125,
  output logic clk25,
  output logic clk50,
  output logic locked
);
  // (not simulated: the simulation drives the three clocks directly into haar_demo)
  (* FREQUENCY_PIN_CLKI="25" *)
  (* FREQUENCY_PIN_CLKOP="125" *)
  (* FREQUENCY_PIN_CLKOS="25" *)
  (* FREQUENCY_PIN_CLKOS2="50" *)
  (* ICP_CURRENT="12" *) (* LPF_RESISTOR="8" *) (* MFG_ENABLE_FILTEROPAMP="1" *) (* MFG_GMCREF_SEL="2" *)
  EHXPLLL #(
    .PLLRST_ENA("DISABLED"),
    .INTFB_WAKE("DISABLED"),
    .STDBY_ENABLE("DISABLED"),
    .DPHASE_SOURCE("DISABLED"),
    .OUTDIVIDER_MUXA("DIVA"),
    .OUTDIVIDER_MUXB("DIVB"),
    .OUTDIVIDER_MUXC("DIVC"),
    .OUTDIVIDER_MUXD("DIVD"),
    .CLKI_DIV(1),
    .CLKOP_ENABLE("ENABLED"),
    .CLKOP_DIV(4),
    .CLKOP_CPHASE(1),
    .CLKOP_FPHASE(0),
    .CLKOS_ENABLE("ENABLED"),
    .CLKOS_DIV(20),
    .CLKOS_CPHASE(1),
    .CLKOS_FPHASE(0),
    .CLKOS2_ENABLE("ENABLED"),
    .CLKOS2_DIV(10),
    .CLKOS2_CPHASE(1),
    .CLKOS2_FPHASE(0),
    .FEEDBK_PATH("CLKOP"),
    .CLKFB_DIV(5)
  ) pll_i (
    .RST(1'b0),
    .STDBY(1'b0),
    .CLKI(clkin),
    .CLKOP(clk125),
    .CLKOS(clk25),
    .CLKOS2(clk50),
    .CLKFB(clk125),
    .CLKINTFB(),
    .PHASESEL0(1'b0),
    .PHASESEL1(1'b0),
    .PHASEDIR(1'b1),
    .PHASESTEP(1'b1),
    .PHASELOADREG(1'b1),
    .PLLWAKESYNC(1'b0),
    .ENCLKOP(1'b0),
    .LOCK(locked)
  );
endmodule
