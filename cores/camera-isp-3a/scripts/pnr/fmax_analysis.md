### What limits Fmax (hand-written analysis, included verbatim by `ppa.py`)

**Current limiters (v2.6): the AWB statistics tap and the DPC output.** The table above has the end
points. In seeds 2 and 3 the path is the pixel x parity register -> the statistics-window position
adder and compare (`st_gx` / `st_xin` in `rtl/isp_top.sv`) -> the synchronous reset of `hit1` in
`rtl/awb_stats.sv`, mostly routing. Seed 1 runs from the shadow configuration to the DPC output
register. All seeds meet 74.25 MHz. Registering the window compare one stage earlier would be the next
step if more were needed.

*The two paragraphs below describe older builds (v1.3 and before); their numbers are not from this run.*

**v1.3 (AE histogram added): DPC stage 1 and the histogram read-modify-write.** Seeds 1 and 2 (78.60 / 85.58 MHz) are limited by the DPC comparator tree
described below; seed 3 (80.19 MHz) by the AE histogram RAM read port (DP16KD clock-to-out, the EBR
output register is not used by Yosys 0.33) -> the forwarding mux and +1 incrementer of
`rtl/ae_hist.sv` -> the write-data register (7.4 ns logic, 5.1 ns routing). All seeds meet
74.25 MHz. The fixes would be: DPC tree over two stages; for the histogram a registered read with
forwarding across two writes, which needs the luma tap one stage earlier because the histogram must
finish before the frame's last pixel enters the output buffer (CSC latency 4).

**Before v1.3: DPC stage 1.** In every seed the worst path was the win5 #1
window register -> the two-level min/max comparator network of `dpc.sv` (`lo1/hi1`, `mid_b`,
`mx8`) -> `s1_mx`: about 12.0-12.3 ns, of which 4.6-5.0 ns is carry-chain comparator logic and
7.0-7.7 ns is routing. Splitting that comparator tree over two stages is the next step if more
than ~82 MHz is ever needed; it is not needed for 74.25 MHz. It is *not* the global `ce` fan-out
(`ce` is a flop: `skid_buffer.in_ready`), the CCM adder tree (products and partial sums are
registered) or the win5 reflect muxes (between registers).

**History - a real timing bug found by P&R (docs/bug_log.md).** The first P&R run met 50 MHz but
missed 74.25 MHz on all three seeds (64.97 / 62.79 / 66.46 MHz). The worst path was gamma
block-RAM read -> bypass mux (`out_rgb = byp_r ? shr_r : lut_q`) -> CSC stage-1 `MULT18X18D`
(combinational) -> fabric flop: DP16KD clock-to-out 5.8 ns (Yosys 0.33 enables neither the EBR
output register nor the MULT18X18D registers) + 0.4 ns mux + 3.9 ns multiplier + ~5 ns routing =
15.4 ns, vs 13.47 ns needed. Fix applied to `rtl/gamma.sv` (patch kept in
`scripts/pnr/exp_gamma_outreg.patch`): one more ce-gated register stage after the bypass mux
(gamma latency 1 -> 2 cycles; no arithmetic change). The full bit-exact / error-injection /
OpenCV / coverage regression was re-run on the fixed RTL and passed.

| seed | Fmax before (MHz) | Fmax after gamma output register (MHz) |
|---|---|---|
| 1 | 64.97 | 83.08 |
| 2 | 62.79 | 81.65 |
| 3 | 66.46 | 81.55 |

Cost: +29 TRELLIS_FF, +69 LUT4 (3,568 vs 3,499; ABC noise included), no RAM/DSP change.
148.5 MHz (1080p60) is far out of reach on ECP5-85 speed 6 with this 1 px/clk architecture; it is
only a target for the (NOT RUN) Vivado xc7z020 script.
