# PPA — flash-array mode (stretch 4, added after the freeze)

What is gated (summary FL4): the P = 1, 2, 4 builds that `make all` produces place and route on the LFE5U-85F, and DP16KD = 3 x P. Fmax is NOT gated (reported only). The P = 8 and 16 rows come from `make pnr_flash_max` (not part of `make all`; the table shows the date the log was committed, which can be later than the run; the functional RTL has not changed since these runs) and are informational (FL5).

Top: `rtl/pnr_flash_wrapper.sv` (one LFSR event source per lane -> `dtof_flash_top` -> folded outputs), every lane the default engine (LOG2B_P = 10, COATES_P = 1). yosys 0.33 `synth_ecp5` + nextpnr-ecp5, 75 MHz constraint, seed 1, `--timing-allow-fail`, so a build that misses 75 MHz still routes and its Fmax is reported.

## ECP5 (measured)

| FLASH_P | DP16KD | MULT18X18D | LUT4 (yosys) | 85F COMB | 85F Fmax (MHz) | 75 MHz | 85F result | 25F result | 25F Fmax (MHz) | px period (clk) | pixel rate @85F Fmax (Mpx/s) |
|---:|---:|---:|---:|---:|---:|---|---|---|---:|---:|---:|
| 1 | 3 | 7 | 2,100 | 3484 | 91.21 | met | routed | routed | 95.16 | 1031.5 | 0.088 |
| 2 | 6 | 14 | 4,320 | 7006 | 90.76 | met | routed | routed | 89.9 | 518.0 | 0.175 |
| 4 | 12 | 28 | 8,546 | 14076 | 82.23 | met | routed | routed | 73.99 | 261.3 | 0.315 |
| 8 | 24 | 56 | 15,739 | 26797 | 61.06 | MISSED | routed (pnr_flash_max, log committed 2026-12-07) | exceeds (yosys counts) | - | 133.0 | 0.459 |
| 16 | 48 | 112 | 29,158 | 51272 | - | - | not completed (see below) (pnr_flash_max, log committed 2026-12-07) | exceeds (yosys counts) | - | - | - |

Pixel period = cycles / pixels of the seed-0 bulk runs of `make verilator_flash` (32 x 24 images, B = 1024, ~300 beats / pixel), i.e. the P-lane engine's clocks per image pixel; pixel rate = Fmax / period. Per lane the period stays the single-pixel one (scan-bound, B + 3 clk), so the clocks per image pixel fall as 1/P. The pixel rate does NOT scale linearly, because Fmax falls with P: rate gain vs P = 1 (unrounded) P = 2: 1.98x; P = 4: 3.56x; P = 8: 5.19x. P = 4 and P = 8 miss the 75 MHz constraint (they route only because of `--timing-allow-fail`).

Per-lane yosys counts are exactly P x (P = 1): DP16KD 3, MULT18X18D 7. Count-only capacity (no routing claim): LFE5U-25F P <= 4, LFE5U-85F P <= 22 (EBR alone would allow 18 / 69: the multipliers, 7 per lane, run out first). Routing may limit P well before that: P = 16 did not finish routing (below), and no P between 8 and 22 was routed. Largest P placed and routed on the 85F here: 8. P = 8 and 16 are run by `make pnr_flash_max` (not part of `make all`: P = 8 takes ~25 min of nextpnr, P = 16 more than 70 min); P = 22 (the count limit) was not attempted.

FLASH_P = 16 on the LFE5U-85F: routing NOT completed: the run was stopped (container restart) with 3556 overused wires after 4260 s of router1 (placement completed, 51272 COMB). It is therefore NOT claimed to route; the largest measured fit is P = 8.

## Memories of one lane (yosys `memory -nomap` of dtof_top) and the BRAM18 mapping

| memory | source | depth x width | bits | mapped to | RAMB18 / DP16KD |
|---|---|---|---:|---|---:|
| hist_unit.mem0 | hist_unit.sv | 1024 x 16 | 16,384 | block RAM | 1 |
| hist_unit.mem1 | hist_unit.sv | 1024 x 16 | 16,384 | block RAM | 1 |
| coates_ln_rom.rom | coates_ln_rom.sv | 256 x 25 | 6,400 | block RAM | 1 |
| coates_ln_rom.9289 | coates_ln_rom.sv | 16 x 20 | 320 | LUTRAM / FF (< 4 Kbit) | 0 |
| dtof_fifo.mem | dtof_fifo.sv | 8 x 34 | 272 | LUTRAM / FF (< 4 Kbit) | 0 |
| dtof_fifo.mem | dtof_fifo.sv | 2 x 17 | 34 | LUTRAM / FF (< 4 Kbit) | 0 |

n18(D x W) = min over (d, w) in {16K x 1, 8K x 2, 4K x 4, 2K x 9, 1K x 18, 512 x 36} of ceil(D / d) * ceil(W / w); per lane **3 x 18 Kbit blocks**. DP16KD has the same aspect ratios, so the same formula predicts the ECP5 count: 3 x P, matches the measured DP16KD for every P above.

## xc7z020 (ESTIMATED, NOT RUN — Vivado is not available; formula above)

| FLASH_P | RAMB18 | RAMB36 sites = ceil(RAMB18 / 2) | of 140 RAMB36 |
|---:|---:|---:|---:|
| 1 | 3 | 2 | 1.4 % |
| 2 | 6 | 3 | 2.1 % |
| 4 | 12 | 6 | 4.3 % |
| 8 | 24 | 12 | 8.6 % |
| 16 | 48 | 24 | 17.1 % |

BRAM-limited P on xc7z020: floor(280 / 3) = **93** (140 RAMB36 = 280 RAMB18). DSPs (estimate, not a bound): a lane uses 7 MULT18X18D on ECP5, where yosys splits wider products into several 18 x 18 blocks; a DSP48E1 is 25 x 18, so the same products need at most 7 and possibly fewer DSP48E1 per lane. The DSP-limited P is therefore at least floor(220 / 7) = 31, and higher if Vivado needs fewer slices; the DSPs run out before the BRAM unless a lane needs fewer than 220 / 93 = 2.4 DSP48E1. LUTs are not estimated (ECP5 LUT4 counts do not convert to LUT6 reliably), and the routed limit may be lower still, as on ECP5. Assumptions: the 256 x 25 Coates ln ROM goes to block RAM as on ECP5 (if Vivado puts it in LUTs, 2 RAMB18 per lane); the two 1024 x 16 histogram banks (ping-pong) are one RAMB18 each in 1K x 18 mode; Vivado packs RAMB18 pairs into RAMB36 sites. `vivado/build_flash_xc7z020.tcl` is provided, NOT RUN.

Figure: `docs/img/flash_ebr_budget.png` (18-Kbit blocks vs P against the device capacities).
