# Nano variant: streamdet on a Lattice iCE40 UP5K (stretch 4)

> Historical design notes. Earlier resource, clock and throughput measurements used a faulty signed clamp. They are invalid for this build. See [current verification](../PUBLIC_STATUS.md).

`make nano` = `gen-nano` + `test-nano` + `syn-nano`. Not part of `make all`. Results: [reports/nano.md](../PUBLIC_STATUS.md),
[reports/nano_regression.md](../reports/nano_regression.md), [reports/nano_mutation.md](../reports/nano_mutation.md),
[reports/nano_detection_quality.md](../reports/nano_detection_quality.md).

## v2.2b: the nano top moves to packet v2 (sub-cell centre offset)

Decision (v2.2 item 2, part B): the nano head gets the two offset channels (L4 16 → 14, arch `nano2`,
`golden.NANO2_LAYERS`) and the top sends packet v2 like every other top. See the [current checks](../PUBLIC_STATUS.md) for hardware verification.

RTL change: `sd_nano_peak` got `NCH` / `WH_MAX` parameters (defaults = v1 behaviour) and
`m_dx/m_dy` outputs; the offset codes (clamp(v, −4, 3) + 4, contract §3) are computed from `s_data` while the
cell is accepted and stored in the cell record (40 → 46 bit; the 3-EBR cell memory was already 48 bit wide).
The generator picks v2 for a 14-channel model, v1 for a 12-channel one (the v1 top regenerates identically).
Retraining: same recipe as before (12 epochs: 4 float, 6 QAT, 2 exact, lr 5e-3, `--common-shift` export),
2 threads, 2,637 s on a shared machine; THRESH −181 on validation. Verification: 21/21 Verilator runs 0
mismatches, pin-wrapper bench PASS, nano mutants **19/20 killed** (17 old + 3 offset-path, reports/nano_mutation.md).
The survivor `peak_wh511` (w/h clamp back to 1023) is equivalent for the committed weights: over all 106,431 head
cells of the nano stimuli the largest predicted w/h is 46 px (`build/v22/nano2/max_wh.py`), so the 511 clamp is
never reached. Killing it would need a random-weight nano top with large size outputs; not done.

The rest of this document describes the v1.3 design; everything except the head width and the packet holds.

## 1. Target and what stays the same

| resource | iCE40 UP5K | full design (ECP5, F=16) for comparison |
|---|---|---|
| logic cells (LUT4 + FF) | 5,280 | 20,074 LUT4 + 18,330 FF |
| block RAM | 30 x 4 kbit EBR (max 16 bit wide) | 14 DP16KD (18 kbit) + 937 LUT-RAM blocks |
| DSP | 8 SB_MAC16 (16x16) | 10 MULT18X18D |
| LUT-RAM | **none** | yes |
| SPRAM | 4 x 256 kbit, single port, 16 bit | – |
| IO (SG48 package) | 39 | 178 functional pins |

Unchanged (contract §2, §3, §4, §6, §7): integer arithmetic and rounding, int4 weights / uint8 activations, stride-8
head grid with 10 class logits + w + h as int16, the peak / NMS rule, the 64-bit detection packets and footer,
the input protocol checks and zero-fill, the CSR map with the busy protection, the top-level ports of
`streamdet_top`, and "no frame buffer". The same Verilator harness and the same stimulus generator check the
nano top against the same `golden.py`. Contract §10 lists the differences.

## 2. Why the full design's modules do not fit (measured)

Before writing anything new, the generator was extended to build the nano network from the existing engines
(`gen_rtl.py --nano --engine std`: `sd_conv3x3` / `sd_conv1x1` with SIMD = PE = 1, `sd_maxpool2`, `sd_peak`,
new optional parameters `BIASW`, `RQ_LOW`, `RQ_SHIFT`, `OSTYLE`, `ODEPTH`, no inter-layer FIFOs). Yosys
`synth_ice40 -dsp -abc9 -dff` + `nextpnr-ice40 --pack-only`, random weights:

| configuration | logic cells | EBR | verdict |
|---|---|---|---|
| final nano network (1-8-16-16-12), standard engines + `sd_peak` | **16,064 (304 %)** | **64 (213 %)** | does not fit |
| first tiny try (1-4-8-8 + head), standard engines, plain `-dsp` | 8,996 (170 %) | 20 | does not fit |
| `sd_peak` alone | 1,349 (25 %) | 3 | – |
| final nano network, nano engines (this document), placed and routed | **4,670 (88 %)** | **22 (73 %)** | fits, 30.8 MHz |

The reasons are structural, not tuning:

* **No LUT-RAM.** Every small FIFO, output FIFO, gather register and row buffer that costs a few LUT-RAM blocks
  on ECP5 becomes flip-flops or a whole EBR on iCE40. The head path alone held the 192-bit head vector five
  times (gather, 2-entry output FIFO, FIFO read register, `sd_peak` input register): ~970 flip-flops.
* **Wide, shallow memories waste EBR.** An iCE40 EBR is at most 16 bits wide. A 16-pixel x 16-channel pool line
  (2 kbit) needs 8 EBR; the 3 row slots of a CIN = 16 line buffer need 12.
* **Parallel taps.** Even at SIMD = PE = 1, `sd_conv_core` multiplies all 9 taps of a 3x3 window in parallel
  (9 multipliers + adder tree + 27-byte window registers + column queue per layer).
* **`sd_peak`** decides a cell in ~6 clocks with a 3x3 register window, a parallel argmax tree and a 192-bit
  input register; the nano head delivers a cell every ~5,600 clocks.

## 3. Design choices

**Two new modules, everything else reused.** `rtl/sd_nano_conv.sv` (tap-serial convolution with fused max
pooling) and `rtl/sd_nano_peak.sv` (serial peak unit) replace `sd_conv3x3` / `sd_conv1x1` / `sd_conv_core` /
`sd_maxpool2` / `sd_peak` in the nano top. Reused unchanged: `sd_in_stage`, `sd_axil_csr`, `sd_det_fmt`,
`sd_fifo` (frame-info FIFO and detection FIFO), and as building blocks inside the new engine
`sd_conv_mul4x8`, `sd_ram_sdp`, `sd_rom` and `sd_conv_requant`. `sd_conv_requant` got two optional parameters
(`LOW`: product split, `SHIFT`: constant shift); `sd_conv_core` / `sd_conv3x3` / `sd_conv1x1` got pass-through
parameters (used by `--engine std` only). All defaults keep the old behaviour: `make gen` reproduces every
committed `rtl/generated/F*` top byte for byte, and the conv / periphery unit regressions pass unchanged.

**`sd_nano_conv`: one MAC per clock.** Each output pixel is computed in COUT·CIN·K² steps (one int4 x uint8
product per clock, flat weight index = step = ROM address, one 4-bit weight per ROM word), accumulated
with the bias, requantised by the shared `sd_conv_requant` lane and written byte by byte into the output
register. The heavy folding is the whole point: F = 88 clocks per input pixel leaves 86 clocks for L1's
72 MACs, and every later layer has even more slack (table in reports/nano.md).

**Byte-wide line memories.** The 3x3 line buffer has 4 row slots, each one byte wide and addressed
`{column, channel}` (one 512x8 EBR for MAX_W·CIN ≤ 512). An input pixel vector is written one byte per clock
directly from the producer's output register (the AXI rule keeps it stable until `s_ready`), so no hold
register is needed. One counter `D = pixels written − pixels whose reads are complete` expresses all
dependencies (rule in the module header); 4 slots instead of 3 make W = 2 (16-pixel-wide frames at the
16x16 grid) work without the column queue of `sd_conv3x3`.

**Fused max pooling.** Instead of `sd_maxpool2` (a C·8-bit wide line buffer per pool), the engine keeps the
running maximum of each pooling block in a byte-wide pool line (MAX_W/P x COUT bytes, read-modify-write per
result byte) and emits the pooled pixel at the last conv pixel of each block. Max is associative, so this is
exactly `sd_maxpool2` applied once or twice (L1 has a 4x4/4 pool = two 2x2 pools, `golden.run_network`
applies them in sequence).

**`sd_nano_peak`: one comparison per clock.** 10 clocks of serial argmax read the logits straight from the
head engine's output register (no input copy), the cell record goes into a 3-row cell memory (one EBR set),
and each decision reads the centre and its 8 neighbours one per clock. Same order of decisions, same
end-of-frame flush as `sd_peak`; ~35 clocks per cell.

**Requant: constant shift, 16-bit split.** The exporter picks one shift per layer (`--common-shift`: the
smallest per-channel shift; the other channels get a smaller M0 ≥ 2^15 / 2^Δs). The RTL then uses it as a
constant (`RQ_SHIFT`, the 46-position barrel shifter disappears), and `RQ_LOW = 16` turns the low partial
product into a 16x16 unsigned multiply = one SB_MAC16. `BIASW` is the bias width the trained model actually
needs (checked by the generator), which narrows the accumulator.

**No inter-layer FIFOs.** Each engine's output register is the only buffer between layers. Measured: no
input stall in any periodic run (all widths 16…128, heights up to 512).

**Network: 1-8-16-16 + head.** Architectures were compared with the existing training pipeline (float, 4 epochs,
validation F1): 1→4 (4x4 pool) → 8 (pool) → head: 0.23; 1→8 (4x4) → 16 (pool) → head: 0.39;
**+ one 3x3 16→16 layer on the 16x16 grid: 0.76**; with 16→32 instead: 0.78 but 111 % of the logic cells. The
extra 3x3 layer at grid resolution (context of ±1 cell) is what makes classification work; pooling early
(4x4 after L1) is what keeps the per-pixel MAC count low enough for one multiplier per layer.

## 4. Deviations (documented, by design)

| item | full design | nano |
|---|---|---|
| network | 8-16-32-32 + head, pools after L1-L3 | 1→8 (4x4 pool) → 16 (pool) → 16 → head (contract §10) |
| requant shift | per channel | per layer (still stored per channel in the q-ROM; generator checks it is constant) |
| folding | F = 16 / 4, SIMD x PE per layer | F = 88, one MAC per clock per layer; FOLD_CFG = 0x01010101 |
| inter-layer FIFOs | analytic depths (docs/fifo_sizing.md) | none (output registers only); zero stall measured, not derived |
| detection output FIFO | 16 entries | 2 entries (back-pressure is lossless either way) |
| `m_axis_det` / CSR on the pins | full AXI ports | iCE40 pin wrapper only (§6); `streamdet_top` ports unchanged |

## 5. Memory (no frame buffer)

EBR use: per 3x3 layer 4 byte-wide row slots (L1 128 B, L2 256 B, L3 256 B each), a pool line for L1 (256 B)
and L2 (256 B), the weight ROMs of L2/L3 (1,152 / 2,304 nibbles), and the 3-row cell memory of the peak unit
(40 bit, 46 bit with the v2.2b offset codes; 3 EBR either way). The largest single buffer is 256 bytes; a 128x128 frame would be 16 kB. **SPRAM is not used**:
it is single-port and 16 bits wide, and every buffer above needs a read and a write in the same clock; the
EBR budget was sufficient, so the 4 SPRAM blocks were left free (they could hold larger weight ROMs of a
bigger network if the weights were loaded at start-up, since SPRAM cannot be initialised by the bitstream).

## 6. iCE40 pin wrapper

`syn/nano_ice40_top.sv` fits the core into the 39 IO of the SG48 package (29 pins used): the 64-bit
`m_axis_det` beats are sent as 8 bytes MSB first (TLAST on the last byte of a footer) straight from the
detection FIFO output register, and the AXI4-Lite CSR port is driven by a small SPI mode-0 slave (40-bit write
frames, 8-bit read command + 32 data bits, the last write's BRESP shifted out during every command byte so a
refused IMG_W/IMG_H/THRESH write is visible). `tb/nano/run_wrap.sh` (Icarus) checks SPI reads/writes/SLVERR
and that the serialized bytes equal the internal m_axis beats under random `det_tready`. The bit-exact
regression drives `streamdet_top` directly.

## 7. Verification

* `make test-nano`: `tb/verilator/run_nano.py` runs the full-system harness (`tb_top.cpp -DSD_NANO`) with the
  vector sets of the main regression (real frames, every local maximum, random/burst back-pressure, sizes
  16…128 x 16…512, protocol errors and fuzz, frame_id wrap, mid-frame reset and reset with TVALID held, CSR
  races and protection, THRESH boundary) against `golden.py` + `model/nano_int.npz`, plus the wrapper bench.
* `make mutate-nano`: one-line mutants of the nano modules, requant and generated top.
* Lint: Verilator `-Wall` clean on the nano top and wrapper.

## 8. Honest limitations

* Detection quality is far below the full model (reports/nano.md: F1 and mAP side by side). The nano model is
  trained for a few minutes on CPU; more epochs would help somewhat, the capacity limit (16 channels,
  one 3x3 layer at grid resolution) remains.
* 88 clocks per pixel: ~17 fps for 128x128 at 24 MHz. The latency in input lines is similar to the full design,
  in time it is ~5x longer.
* Fmax is nextpnr's estimate after routing with no pin constraints; no timing simulation, no board.
* No formal proofs and no unit-level cocotb benches for the two new modules; they are verified at system level
  (bit-exact against golden, every head cell compared) and by mutants.
* Zero input stall is measured (periodic runs), not derived analytically as for the full design's FIFOs.
