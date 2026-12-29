# Design decisions and trade-offs

This document explains why the ISP is built the way it is. Every section has the same parts: the
decision, the alternatives, the measured numbers, and why we chose what we did.

**Where the numbers come from.** Every number here is copied from a file in `reports/`, and each
section names its file. Most come from `reports/tradeoffs.json`, with readable tables in
`reports/tradeoffs.md`. Both are produced by `scripts/tradeoffs.py`
(`make -f mk/tradeoffs.mk tradeoffs`, about 35 s). That script runs yosys `synth_ecp5` on the real
RTL and on generated variants, and runs experiments on the bit-exact twin `golden/isp_ref.py` with the
frames in `build/data/`. Other sources are `reports/ppa.md` (synthesis and P&R),
`reports/quality.md` (image quality, AWB) and `reports/throughput.csv`. Section labels such as
**T1** match the sections of `reports/tradeoffs.md` and the keys of `reports/tradeoffs.json`
(`T1_border` and so on).

| # | Decision | Main alternative | Key measured number |
|---|---|---|---|
| 1 | Reflect-101 window borders | Replicate (edge) | Replicate: 22,384 wrong-colour taps per 640x480 frame vs 0. Border PSNR down to -10.78 dB. Same mux width. |
| 2 | MAX_W = 2048, 4 line buffers of 2048x13 | 1024 / 4096 | 8 DP16KD per win5 (2048x9 config, 2 blocks per buffer). 4096 needs 14. |
| 3 | CCM s16 Q10 | Q6/Q8/Q12 | Q10 is at most 0.074 mean dE00 from a float CCM. Q8 without row-sum correction tints grays (0.30-0.34 dE00). |
| 4 | Gamma: 3 x 4096x8 LUT | Piecewise-linear | LUT uses 12 DP16KD. A 64-segment octave PWL uses 3 DP16KD + 3 MULT and is at most 1 code off. |
| 5 | One global `ce` | Valid/ready per stage | `ce` gates 3,375 of 4,323 FFs, but it is not the Fmax limiter. Elastic would cost 334-1,638 skid FFs. |
| 6 | Take an SOF only when the pipeline is empty | Pipeline the config per stage | Overhead is 4W+30 cycles = 0.372 % at 1080p, which fits in the 45-line vertical blanking. |
| 7 | Statistics in hardware, gray world in firmware | Stream a thumbnail | 36 bytes per frame vs 24,120 bytes for a 1/16 thumbnail at 1080p. 2 divisions per frame. |
| 8 | Gray-world AWB | White patch / gray pixel | On a ColorChecker-only scene, gray world gives gray dE00 6.3-7.9. Gray pixel gives 0.22-0.55. |
| 9 | DPC on BLC output, before WB. 4-comparator middle pair | DPC after WB. 5-comparator sort | After WB, false fires go +24 % (R +86 %). The 4-comparator sum matches the sort in all test cases. |
| 10 | MHC default, bilinear selectable | Bilinear only | MHC: +1.17 dB mean PSNR, but noise gain 0.914 vs 0.598. |

---

## 1. Window borders: reflect-101 instead of replicate

**Decision.** Both 5x5 window generators (`rtl/win5.sv`) use reflect-101 at all four borders, the
same as `np.pad(mode='reflect')`. Tap `c+d` outside the frame reads `reflect(c+d)`.

**Alternatives.** Replicate (`np.pad(mode='edge')`, clamp the index), which is the default in many
quick ISP models. Zero padding is not considered: it biases every border pixel dark. The
measurement also turned up a third option, "mirror about the centre": if tap `c+d` is outside the
frame, use `c-d`.

**Measured** (`reports/tradeoffs.json` `T1_border`; 25 synthetic frames up to 640x480; output sRGB
vs ground truth; the twin's DPC and demosaic windows swapped):

* **CFA parity.** Replicate makes a Bayer kernel read a pixel of the wrong colour. Per 640x480 frame,
  over all 25 taps, that is **22,384** (pixel, tap) pairs: 6,716 in DPC's 8 same-colour taps and
  8,956 in MHC's 13 taps. Reflect-101 has **0**, because reflecting by an even distance keeps the
  parity. Mirror-about-centre also has 0.
* **Border PSNR** (pixels 0-1 from the edge). Replicate minus reflect is **-1.76 dB** on average and
  **-10.78 dB** at worst: the ramps frame drops from 29.05 to 18.27 dB, flower from 33.44 to 25.80,
  ColorChecker-only from 33.33 to 26.05. Replicate is worse on 13 of 25 frames and better on the other 12, by up to +2.24 dB.
  Those are mostly the ColorChecker frames, whose border is the gray background, and the zone plate. On a
  border that is neutral after WB, a wrong-colour tap happens to hold the right value, so parity
  errors cost nothing there. Pixels 2-3 from the edge change by only +0.11 dB on average. Pixels 4 or
  more from the edge are bit-identical in all variants.
* **RTL cost.** Mux inputs per tap, counted from the source-position rule in `win5`: reflect needs
  {3, 2, 2, 3} inputs for taps {-2, -1, +1, +2}, and replicate needs the same {3, 2, 2, 3}. **Both
  have the same mux width.** The difference is only *which* register each mux reads. Reflect-101 is
  therefore not more expensive in hardware; the choice is purely about correctness.

**A limitation the measurement found (both standard modes have it).** At distance 1 from the
border, tap -2 points to index -1. Reflect-101 maps -1 to index 1, which is the centre pixel itself.
So DPC's neighbour set contains the pixel being tested, and `c > max8 + T` can never be true.
**Reflect-101 corrected 0 of the 19 injected defects at distance 1** (and 7/16 at distance 0).
Replicate has the same self-read one pixel further out: it corrected 0/16 at distance 0 (and 14/19
at distance 1). Mirror-about-centre has no self-reads and no parity violations. It corrects
**7/16 + 14/19** defects, and its muxes shrink to 2:1 for N >= 5 (3:1 is needed only for frames
narrower than 5 pixels). Its border PSNR is neutral (-0.02 dB mean, between -1.81 and +4.75 dB per
frame), but it has more false fires in the border ring (645 vs 347). That is a candidate change to
the spec for DPC. It is **not** implemented, because it changes the bit-exact contract that the RTL,
the twin and every test share.

**Why.** Wrong-colour taps are a real colour error wherever the border is not neutral, and they
cost nothing to avoid. Reflect-101 also matches `np.pad(mode='reflect')` / OpenCV
`BORDER_REFLECT_101`, so the twin and the oracles (`reports/oracle_checks.md` section (d): 0
disagreements, 0 parity violations) stay simple.

## 2. Line buffers: MAX_W = 2048, block RAM per buffer

**Decision.** Each `win5` has 4 line buffers of MAX_W x 13 bits (12-bit pixel + 1 sideband bit
for the drop flag). Each buffer is simple-dual-port (one write, one synchronous read) and is mapped
to DP16KD. MAX_W = 2048.

**Alternatives.** MAX_W = 512, 1024 or 4096. LUT-RAM. Fewer line buffers (a 3x3 window would
need only 2).

**Measured** (`T2_linebuf`: `win5` alone, `chparam -set MAXW`, yosys 0.33 `synth_ecp5`):

| MAXW | DP16KD per win5 | per buffer | LUT4 | FF |
|---|---|---|---|---|
| 512 | 4 | 1 block, x18 port | 826 | 879 |
| 1024 | 4 | 1 block, x18 port | 841 | 881 |
| 2048 | **8** | **2 blocks, x9 ports** | 840 | 883 |
| 4096 | 14 | 4 blocks x4 (lb0, lb1), 3 blocks x4 (lb2, lb3) | 840 | 882 |

A DP16KD holds 18 Kbit and can be shaped as 1024x18, 2048x9 or 4096x4 (also 512x36, and
8192x2 / 16384x1). A 2048x13 buffer is 26.6 Kbit, so it needs at least 2 blocks by capacity alone.
The 2048x9 shape gives 2 blocks side by side, one holding 9 bits and one holding the other 4. The
same 2 blocks could carry up to 18 bits, so **5 more sideband bits per buffer would be free**.
At 4096 the only depth-4096 shape is 4096x4, so 13 bits need 4 blocks and 12 bits need 3. lb2 and
lb3 have 12-bit ports because yosys removes the sideband bit that nothing downstream reads. That
gives the 14. Logic stays flat at 826-841 LUT4 (only the address counter grows). In the full design
the two win5s use 16 of the 28 DP16KD (`reports/ppa.md`: 28 = 2 x 4 x 2 + 3 x 4 for gamma; 28/208
on the LFE5U-85F).

**Why.** 2048 is the smallest power of two that holds a 1920-wide line (1080p). 1024 would limit
us to 1024-wide frames for no LUT saving. 4096 costs 6 more blocks per generator (12 more in total),
and it also needs a 13-bit WIDTH register (the current register is 12 bits, maximum 4095; noted in
`T2_linebuf.note`). LUT-RAM for 4 x 26.6 Kbit per generator would be thousands of LUTs. Four
buffers are the minimum for a 5x5 window: MHC needs ±2 taps.

## 3. CCM precision: s16 Q10

**Decision.** `out = clamp((Σ c_ij · in_j + 512) >>> 10, 0, 4095)`. The coefficients are s16 Q10,
so the range is ±32 with a step of 1/1024. That is one MULT18X18D per coefficient (9 in total,
`reports/ppa.md`).

**Alternatives.** Q6 (range ±512), Q8 (±128), Q12 (±8), all in the same s16 field. Also: whether
quantization keeps each row summing to 1.0. If it does, white stays white.

**Measured** (`T3_ccm`). Each matrix is used as the "true" sensor CCM of a noise-free ColorChecker
scene (360x240, RAW12, D65). The twin's other stages are unchanged and only the CCM stage is
quantized. dE00 is the mean over the 24 patches.

| matrix | Q6 plain | Q6 row-sum | Q8 plain | Q8 row-sum | **Q10 plain / row-sum** | Q12 | float CCM |
|---|---|---|---|---|---|---|---|
| synthetic sensor CCM (exact in Q10 by construction) | 0.373 | 0.209 | 0.238 | 0.106 | **0.087 / 0.087** | 0.087 | 0.087 |
| off-grid matrix (sensor + U(±0.02), seed 3) | 0.602 | 0.183 | 0.211 | 0.028 | **0.081 / 0.039** | 0.057 | 0.051 |
| Infinite-ISP Indoor1 (float, from its configs.yml) | 0.12 | 0.12 | 0.07 | 0.07 | **0.07 / 0.07** | 0.07 | 0.07 |

* Max |coefficient error| at Q10 is 0.00037 (off-grid, plain rounding). The worst-case output
  error bound is 4.0 u12 LSB. At Q8 it is 0.00171 / 16.0 LSB, at Q6 0.00719 / 63.98 LSB.
* **Rounding each coefficient on its own breaks the row sums, and that shows up as a gray
  tint.** The gray-patch dE00 is 0.30-0.34 for Q8 plain and 0.47-0.93 for Q6 plain, but **0.0** whenever
  the row sums are kept. Q8 with row sums kept (0.028-0.106) beats Q10 without them on the off-grid
  matrix (0.081). The project converts float CCMs this way, adjusting the diagonal
  (`scripts/data_common.py::yml_ccm_q10`).
* The Infinite-ISP matrix (max |c| = 2.2031) happens to lie on a 1/256 grid, which is why Q8 is
  already exact for it.

**Why Q10.** It is at most 0.074 mean dE00 (max 0.59) from a float CCM. That is far below one 8-bit output code,
which is about 1 dE00 on a dark patch (`reports/quality.md`). The ±32 range covers aggressive
saturation matrices; real CCMs measured here reach |c| = 2.2, so Q12's ±8 would also fit them, but
with less headroom. A 12-bit pixel times a 16-bit coefficient fits one MULT18X18D whatever the
fraction size, so going from Q10 to Q12 saves no hardware. The precision is not the limit; the row
sums matter more than the number of bits.

## 4. Gamma: full LUT instead of a piecewise-linear curve

**Decision.** Three 4096x8 LUTs (R, G, B). Firmware writes them over AXI and can read them back.
Today they hold the sRGB OETF.

**Alternatives.** A piecewise-linear (PWL) curve: a small table per channel of {start value Y in
u8.8, slope in u0.16} plus one multiply-add, computing `(Y<<8 + slope·dx + 2^15) >> 16`. Two ways to
split the input range were tried: *uniform* segments (index = the top bits of x) and *octave*
segments (`[0,32)` plus the 7 octaves `[2^e, 2^(e+1))`, each split into 2^k parts; the index is a
leading-one detector plus k bits).

**Measured** (`T4_gamma`). The PWL error is measured against the LUT in 8-bit codes. Each PWL was
synthesized as a programmable 3-channel module and checked against the Python model in Icarus
(0 mismatches over 4096 x 3 inputs for every variant).

| | max err (codes) | codes ≠ LUT | monotonic | DP16KD | MULT18X18D | LUT4 | LUT-RAM (DPR16X4) |
|---|---|---|---|---|---|---|---|
| **LUT (`rtl/gamma.sv`)** | 0 | 0 | yes | **12** | 0 | 148 | 0 |
| uniform 16 | 9 | 12.6 % | **no** | 0 | 3 | 123 | 24 |
| uniform 64 | 3 | 2.61 % | **no** | 3 | 3 | 166 | 0 |
| octave 16 | 1 | 20.83 % | yes | 0 | 3 | 165 | 24 |
| octave 32 | 1 | 5.35 % | yes | 0 | 3 | 291 | 48 |
| octave 64 | 1 | 1.34 % | yes | 3 | 3 | 375 | 0 |

By capacity alone a 4096x8 table needs 2 DP16KD (2048x9 or 4096x4 shape; `T4_gamma.lut.configs_4096x8`).
The LUT uses **4 per table** because it has 1 write port and 2 read ports: the pipeline reads on
port A while AXI reads or writes on port B. Yosys builds that as two copies of the table. So
**half of the 12 blocks pay for AXI read-back**. Uniform segments fail where sRGB is steepest: near
black, the curve changes too much within one segment (up to 9 codes of error, and not even
monotonic). Octave segments put their knots where the curve bends and stay within 1 code.

**Why the LUT.** (a) Any curve works: sRGB, a tone curve or a contrast S-curve, and firmware can
change it between frames. A PWL fixes the shape family. (b) It is exact: the LUT is within
0.4996 codes of the float OETF (`reports/oracle_checks.md` (f)), while a PWL is off by one code on
1-21 % of inputs. (c) EBR is plentiful here: 28 of 208 DP16KD are used (13.5 %, `reports/ppa.md`).
If block RAM were scarce, the **octave-32 PWL** would be the choice: 0 DP16KD, at most 1 code of
error, monotonic, for 3 multipliers and about 300 LUT4. Dropping AXI read-back would be the
cheaper first step (12 to about 6 blocks; this is an estimate from the 2-block capacity figure,
not synthesized). The gamma block used to start the critical path: gamma EBR read, then the
bypass mux, then the CSC multiplier, 62.79-66.46 MHz, until an output register was added
(79.46-83.13 MHz, `reports/ppa.md`, `docs/bug_log.md` #3). A PWL would add a multiplier after
the table read, so it would need its own output register too.

## 5. Flow control: one global clock enable instead of an elastic pipeline

**Decision.** One `ce` advances every datapath register. `ce` is the *registered* `in_ready` of a
2-entry skid buffer at the output, so `m_axis_tready` never reaches the datapath combinationally.
Bubbles travel down the pipeline as `valid=0` beats.

**Alternatives.** Valid/ready handshakes on every stage, with skid buffers so that ready can be
registered.

**Measured** (`T5_ce`, from the synthesized `pnr_wrapper` netlist; `reports/ppa.md`):

* Of 4,323 FFs, 3,798 have an enable. **1,501** use `ce` itself as the enable, and **1,874** use
  logic derived from `ce`. So **3,375 FFs (78 %) are stalled by `ce`**. The `ce` net has 1,524 direct
  sink pins, and 22 of the 28 DP16KD have `ce` feeding their enable.
* This large fan-out **is not the Fmax limiter.** Before the fix, the critical path in every seed
  ran from a gamma EBR read into a CSC multiplier (62.79-66.46 MHz). With the gamma output register
  now in the RTL it reaches 79.46-83.13 MHz, and the limiter is the DPC comparator tree, not `ce`.
  (FF counts above are from the netlist before that +29-FF fix.) `reports/ppa.md`: "It is *not* the global `ce` fan-out ... `ce` is a flop."
* **What elastic would cost**: one 2-entry skid buffer per stage boundary, 2 x width FFs each. The
  widths are 15, 13, 326, 18, 13, 326, 40, 40, 28 bits. The 326-bit boundaries are the 300-bit
  window buses out of the window generators. Buffering every boundary costs **1,638 FFs** (38 % of
  today's FF count). Buffering only the pixel-stream boundaries, with each window generator merged
  into its consumer, costs **334 FFs**. In both cases every stage also gets a ready path.

**Why.** Every stage takes exactly one pixel and gives exactly one pixel, with a fixed latency.
Nothing changes rate and nothing has a variable latency, so the only reason to stall is
`m_axis_tready`. Elastic stages would buy nothing here. Each stage keeps a valid bit, which handles
bubbles. The single `ce` also keeps the formal and simulation models simple: one stall condition
covers everything, and the skid buffer is proven with abc pdr (`docs/notes_top.md`). If `ce`
fan-out ever did become critical, the cheap fix is to **duplicate the `ce` flop** per stage group.
That is legal because `ce` is a register, not a combinational signal. Elastic handshakes become
worth it once a stage has variable latency, for example a multi-cycle divider or an external
memory port.

## 6. Configuration: shadow registers latched only when the pipeline is empty

**Decision.** frame_guard accepts a frame's SOF beat only when nothing is in flight. That means
both window generators are idle and the in-flight counter is 0. At that moment all 303 shadowed
bits are copied (`T6_throughput.shadow_bits`, from `docs/regmap.md`). Every pixel of a frame is
therefore processed with one configuration, and AXI writes during a frame only affect the next
frame.

**Alternatives.** Pass the configuration down the pipeline with the frame: each stage latches its
own fields when the SOF reaches it. A window generator would also have to overlap the drain of
frame N with the fill of frame N+1.

**Measured** (`T6_throughput`, which re-checks `reports/throughput.csv`; back-to-back frames,
TVALID = TREADY = 1):

| frame | cycles/frame | = W·H + 4W + 40 | overhead | as lines | CEA-861 vertical blanking |
|---|---|---|---|---|---|
| 1920x1080 | 2,081,320 | match | 7,720 = **0.372 %** | 4.02 | 45 lines, hidden |
| 640x480 | 309,800 | match | 2,600 = 0.846 % | 4.05 | 45 lines, hidden |
| 64x48 | 3,368 | match | 296 = 9.635 % | 4.45 | - |

The 4W part is the two window generators draining 2W+2 outputs each. The 40 cycles are the fixed
latency of the stages after them (29 in v1.0; the LSC and statistics stretch stages added the rest). At 50 MHz a 1080p frame takes 41.626 ms (24.02 fps).

**Why.** The cost is 4 lines per frame. Any real sensor or video timing has more vertical blanking
than that (45 lines for CEA-861 1080p and 480p), so **the cost is zero in practice**. It only shows
on tiny test frames. The alternative needs a second copy of the 303-bit configuration, a per-stage
latch on SOF, and a window generator that drains and fills at the same time. Also, a tiny frame
(down to 2x2) can be shorter than the pipeline, so several frames could be in flight at once, each
needing its own configuration queue. The chosen rule gives one simple invariant ("a frame starts
only when the pipeline is empty"), and the formal proof of frame_guard is written around it
(`docs/notes_top.md`).

## 7. 3A split: hardware statistics, firmware algorithm

**Decision.** The hardware accumulates one 36-bit sum and one 22-bit count per colour (R,
G = Gr+Gb, B) over pixels with `DARK < v < SAT`. It does this after DPC and before WB, and
double-buffers the result. Firmware reads 9 registers per frame and runs gray world with two
integer divisions (`golden/awb_fw.py`).

**Alternatives.** Stream a downscaled frame to the CPU. Keep a zone grid of sums (for example
32x32 zones). Run the whole loop in hardware, which would need a divider.

**Measured** (`T7_stats`):

| frame | HW stats | 32x32 zones x 3 x 32 b | 1/16 thumbnail RGB888 | 1/8 thumbnail |
|---|---|---|---|---|
| 640x480 | **36 B** | 12,288 B | 3,600 B | 14,400 B |
| 1920x1080 | **36 B** | 12,288 B | 24,120 B | 97,200 B |

* **Bit widths at 2048x2048.** The G count reaches 2,097,152, which needs 22 bits (the register has
  22). The G sum needs 33 bits (the register has 36). The firmware numerator `(SumG·N_c) << 8` needs
  61 bits and the denominator 54 bits, so **u64 is enough** and C firmware needs no 128-bit math.
  Integer division is in firmware, so the FPGA has no divider. The update runs once per frame.
* **Thresholds matter.** With no thresholds at all (counting black-clamped and clipped pixels too),
  the gray-world gains change by **26.5 % on average** over 34 frames. The worst case is the slanted
  edge, R +79.21 %. The real Outdoor4 crops change by about ±41 %, with 31 % of their pixels outside
  the thresholds. Zeros from the BLC clamp and clipped highlights are not information about the
  illuminant.
* **Statistics after DPC.** Taking the statistics before DPC instead moves the gains by at most
  19 LSB (zone plate), because hot pixels then leak into the sums.
* **Double buffering.** The bank is swapped after the last pixel of a frame that was not aborted,
  but only if the previous results were acknowledged (W1C of `stats_ready`, also in the same cycle).
  Firmware then has a whole frame period to read 9 registers (41.6 ms at 1080p and 50 MHz, `T6`).
  While `stats_ready` = 1 the visible bank is frozen: a later frame's results are discarded and
  `stats_overrun` (sticky) is set, so a LO/HI read can never be torn (review round 1, F11). Statistics from
  aborted frames are thrown away. The loop converges in 8-9 frames (`reports/quality.md`, AWB
  section).

**Why.** The hardware does the part that runs per pixel at 1 px/clk: an accumulate, a count and
two threshold compares per pixel. The firmware does the part that is per frame and likely to change: the
algorithm, damping and clamps. Global sums are the smallest interface that supports gray world. The
cost is flexibility: any algorithm that needs spatial information (section 8) needs at least zone
statistics.

## 8. Why gray world cannot neutralize a ColorChecker-only scene

**Decision.** The firmware uses gray world. This section measures where that breaks.

**Measured** (`T8_grayworld`; same numbers as the AWB section of `reports/quality.md`):

* The linear mean of the 24 patches is **R/G = 1.2479, B/G = 0.8848** in linear sRGB. In white-balanced
  camera space (inverse sensor CCM) it is R/G = 1.1286, B/G = 0.9077. Gray world forces the
  camera-space means to be equal, so it predicts gains of ideal x **0.886 (R)** and **x 1.1017 (B)**.
  The scene is reddish on average, so gray world removes too little red and adds too much blue.
* After convergence on the 4 ColorChecker-only frames, the R gain is 0.851-0.886 of ideal and the B
  gain 1.049-1.101. The gray patches come out bluish with **mean dE00 6.30-7.91 (max 11.03)**. With
  the ideal gains they are 0.13-0.55.

Alternatives, run as firmware on the same frames (not in RTL):

| method | gain ratio R, B vs ideal | gray dE00 (mean, 4 frames) | hardware it would need |
|---|---|---|---|
| gray world (firmware fixed point) | 0.851-0.886, 1.049-1.101 | 6.30-7.91 | today's sums |
| white patch (brightest 2 % of 2x2 quads) | 1.006-1.009, 1.014-1.015 | 1.12-1.21 | top-percentile / histogram |
| gray pixel (blind: keep quads with \|log chroma\| < 0.10 under the current gains, 4 iterations) | 0.998-1.000, 1.003-1.004 | **0.22-0.55** | chroma gate per quad in the stats block |
| gray-patch mask (oracle: patches 19-23 known) | 0.993-1.002, 1.001-1.008 | 0.16-0.76 | (reference only) |

**Why it fails, and what would fix it.** Gray world assumes the scene averages to gray. A
ColorChecker has 18 colour patches and 6 neutrals, and they do not average to gray. White patch works
here because the brightest patch happens to be white. It fails on specular highlights or a clipped
sky. Gray pixel is the strongest blind method on this scene. In hardware it means a chroma test on
each 2x2 quad using the gains currently in effect: two ratio compares per quad, the hardware form of
`|log(R'/G)| < t`. The gains are already in the WB shadow registers. But the statistics would then
depend on the gains, so the "pre-WB statistics do not depend on the gains" argument of
`golden/awb_fw.py` would no longer hold, and convergence would have to be re-checked. The real ColorChecker capture shows a smaller bias (R -12 %, B within 1 %) than the
synthetic one, because the bias depends on the real sensor's response (`reports/quality.md`).

## 9. DPC before WB; middle pair from 4 comparators

**Decision.** DPC runs on the BLC output, before WB, with one threshold `T` in sensor units. The
correction `(m1 + m2 + 1) >> 1` uses the two middle values of the 4 orthogonal neighbours.

**Alternatives.** DPC after WB. A full 5-comparator sorting network for the middle pair.

**Measured** (`T9_dpc`; all noisy synthetic frames up to 640x480; T = 256):

| DPC position | hot recall | dead recall | false fires | false R / G / B |
|---|---|---|---|---|
| **before WB** | 95.7 % | 49.8 % | 18,456 (0.464 %) | 3,139 / 11,452 / 3,865 |
| after WB | 95.7 % | 57.1 % | 22,805 (0.573 %) | 5,836 / 11,452 / 5,517 |

After WB the R and B noise is multiplied by the WB gains (up to 674/256 = 2.63x for B at 2856 K;
ideal gains in `T8_grayworld`).
A fixed T then fires 86 % more often on R and 43 % more on B, while G (gain 1.0) is unchanged.
Dead-pixel recall improves for the same reason: their contrast is multiplied too.

**Why.** (a) One T means the same thing for every colour, and it does not change when the AWB loop
changes the gains from one frame to the next. After WB, the correction pattern would follow the
white balance. (b) The AWB statistics are taken after DPC and before WB, so they are defect-free
(T7: up to 19 LSB otherwise) and they do not depend on the gains they are used to compute
(`golden/awb_fw.py` docstring). (c) WB clamps at 4095, so a hot pixel after WB is clipped. A WB-aware
threshold (T scaled per colour) could get the dead-pixel recall back. It is not done here.

**4 vs 5 comparators.** The correction needs only `m1 + m2`, and that sum does not depend on which
of the two is larger. So the last comparator of the 5-comparator sort can go:
`max(min(a,b),min(c,d)) + min(max(a,b),max(c,d))` gives the same sum. The script checked this on
65,536 exhaustive 4-bit cases plus 500,000 random 12-bit cases: **0 mismatches** (`T9_dpc.comparator`).
The two pair comparators `(n,s)` and `(w,e)` are also shared with the max8/min8 tree, so the middle
pair adds only 2 comparators (`docs/notes_window.md`). This matters for timing: after the gamma
fix, the DPC comparator tree is the next Fmax limiter at about 82 MHz (`reports/ppa.md`).

## 10. Demosaic: MHC by default, bilinear selectable

**Decision.** Malvar-He-Cutler 5x5 (shift-add only, no multipliers) is the default.
`DEMOSAIC_MODE=1` selects bilinear, which is OpenCV-exact.

**Measured.** In `reports/quality.md` the mean PSNR over 30 synthetic frames is MHC **27.62 dB** vs
bilinear **26.45 dB**. MHC wins on detailed scenes (+1 to +3 dB; zone plate +3.2 dB at every
frequency band). It loses 1.24-1.40 dB on flat noisy scenes (ColorChecker-only, ramps, coffee 1080p).
`T10_noise` explains the loss. On a flat field with σ = 16 DN, the standard deviation of the
interpolated samples divided by σ is **0.914 for MHC vs 0.598 for bilinear** (G: 0.753 vs 0.500;
R/B: about 0.99 vs about 0.65). MHC's gradient-correction terms have larger kernel weights, so they
amplify noise about 1.5x. Bilinear averages 2-4 neighbours, so it lowers noise.

**Why both.** Detail usually matters more, so MHC is the default. On noisy, low-light input
bilinear is better, and since it matches OpenCV it is also a reference mode (0 mismatches on 22.8 M
samples, `reports/oracle_checks.md` (a)). Both share the window and the output mux, so the second
mode costs little: the whole demosaic is 799 LUT4 and 0 MULT18X18D on its own (`reports/ppa.md`).

## 11. AF statistics (v1.7): luma tap, [-1 2 -1] line filter, 8x6 zones

**Decision.** `rtl/af_stats.sv` taps the BT.601 luma of the gamma output: the same CSC stage-2 tap
the AE histogram uses. It filters each line with the horizontal kernel `[-1 2 -1]` (reflect-101 at
the line ends), cores the response (`v = max(|f| - CORE, 0)`) and sums `v` and `Y` over 8 x 6 zones
(`AF_WIN` = X0/Y0, `AF_ZONE` = zone width, zone height and CORE). The 96 zone values are 32-bit
sums mod 2^32. They are published, frozen and discarded through the same `stats_ready` hand-shake
as the AWB sums and the AE histogram, and read via `AF_IDX` / `AF_DATA`.

**Tap: luma after gamma/CSC vs pre-demosaic G.**

| | luma after CSC (chosen) | pre-demosaic G |
|---|---|---|
| samples per line | every pixel | every 2nd pixel of a row (Gr or Gb), so a same-colour `[-1 0 2 0 -1]`-type kernel at stride 2 sees half the band |
| independent reference | `cv2.cvtColor(RGB2YCrCb)` + `cv2.filter2D` (third OpenCV-exact stage, below) | none |
| extra hardware | none: the AE histogram already has this tap | a tap after DPC, colour-phase tracking |
| depends on AWB / CCM / gamma | yes: a gain change moves FV, so firmware must not compare FV across a large AE/AWB step (see 3A coupling) | no (linear, pre-WB) |
| noise | gamma boosts shadow noise, so coring is needed | linear noise, but Gr/Gb imbalance looks like texture |

Luma won because it is checkable against an independent oracle, shares an existing tap, and
uses every pixel. Its one weakness, dependence on the other 3A loops, is handled in firmware.

**Filter: `[-1 2 -1]` vs Sobel / Tenengrad.** A horizontal second difference needs two 8-bit
registers and no line buffer. A 3x3 Sobel needs two more line buffers (2 x MAX_W x 8 bit, 2 DP16KD at
MAX_W = 2048) and Tenengrad adds two squares per pixel (MULT18X18D or large LUT squarers).
The cost is that only horizontal frequency content counts: a scene of purely horizontal
stripes has FV ~ 0. The firmware then scans the whole range and keeps the global best (a
documented limitation, not a hang). Coring (`CORE`, default 6) removes the noise floor:
without it the out-of-focus tail of the FV curve is set by shot noise, not by the scene.

**Zones: 8 x 6, configurable window.** Firmware chooses the ROI by weights (centre-weighted
in `golden/af_fw.py`) or by moving `AF_WIN` / `AF_ZONE`. The luma sum per zone lets firmware
normalise: `FVn = (sum w FV << 16) / sum w Y`. This is first-order invariant to exposure. Over
+-1/2 stop at the in-focus position the spread of FVn is 8.8 % vs 34.1 % for raw FV
(`reports/gates/3a_full.json`).

**Implementation.** The filter response of centre `c` needs `Y(c+1)`, so it is produced when
pixel `c+1` arrives. The last pixel of a line also completes the last centre, so the block has
two accumulation lanes. Eight column accumulators (32-bit FV + 32-bit Y) cover the current zone
row. At the last centre of the zone row's last line, all eight are written in parallel into eight
small column memories (2 banks x 8 rows x 64 bit, LUT RAM), and a row flag is set. Publication is a
bank swap. Zone rows with no flag read 0, so a frame shorter than the window reads 0 for the rows
it did not reach.

**Timing (first P&R: 52.9–55.0 MHz, bug_log #32).** The first version decided zone membership per
pixel with compares on the position: 9 column boundaries x 2 lanes, a priority encode, and then the
"last line of the zone row" compare feeding the clear of 512 accumulator flip-flops. Its filter
started with a position compare (`x == 1`, for reflect-101). The fix uses no position compares at
pixel rate and adds no latency:
* the zone row depends only on `y`, so it is registered every clock from the line counter;
* the zone column and the statistics window are tracked incrementally (`zone k -> k+1` when
  `gx + 1 == bx[k+1]`), reloaded at each line start from per-frame static values;
* the filter operands that depend on earlier pixels are precomputed when those pixels arrive:
  `P = 2Y(x-1) - Y(x-2) - CORE` and `Q = -P - 2 CORE`. At the current pixel only `p = P - y` and
  `q = Q + y` remain, and `max(|f| - CORE, 0) = p > 0 ? p : max(q, 0)`.

Results unchanged (same bit-exact regression). Final 1 px/clk Fmax 85.14 / 82.99 / 85.05 MHz; 2 px/clk
75.11 / 79.76 / 75.01 MHz at 74.25 MHz (thin margin; limiter: the AE histogram RAM read-modify-write).
v2.0 (bug_log #38): 1 px/clk 86.35 / 90.01 / 86.01 MHz, 2 px/clk 84.22 / 85.30 / 80.08 MHz.

**Measured.**
* RTL AF registers == twin in every check of the bit-exact regression (`reports/gates/af_stats.json`:
  373 read-backs of all 96 values, 263 with FV != 0, 5 back-pressure profiles, random window /
  zone size / CORE). The OpenCV `filter2D` response equals the twin filter on 54.6 M pixels (1,064
  frames), and its zone sums equal the twin's (0 mismatches).
* Area: `af_stats` alone is **2,743 LUT4, 1,484 FF, 128 DPR16X4 (LUT RAM), 0 DP16KD, 0 MULT18X18D**
  (after the timing fixes below). The full 1 px/clk design went from 4,342 to 7,385 LUT4 (+70 %; AF
  plus the registered AXI read data of bug_log #35). This is the largest single block, and the
  cost is honest. Most of it is the 16 parallel 32-bit accumulators (8 columns x {FV, Y}; 640 CCU2C)
  and their write/clear muxes. **Cheaper alternative, not built:** one running segment sum per lane,
  added into a zone-row accumulator in LUT RAM by read-modify-write at each zone-column boundary.
  That needs about 2 x 32-bit adders instead of 16, but the corner cases need care: ZW = 1 means a
  boundary every pixel, and the EOL lane can cross a boundary in the same cycle as lane 1. It is the
  first thing to do if the area matters (for example 2 px/clk, which instantiates the core twice).

**3A coupling.** FVn absorbs the small steady-state AE corrections. It does not absorb the large
steps of an AE/AWB transient: at 0.25x exposure the noise contrast inflates FVn (417 vs 366 at
the true focus), and an AF that trusts those frames locks onto the start position. The AF
firmware therefore takes a frame as a measurement only when the exposure and the R/B gains moved
by at most 1/8 since the previous frame (`af_fw.stable`). Otherwise it holds the lens and measures
again. In the 3A run the loop waits 4 frames and then ends at the same lens position as a reference
run with AE/AWB frozen (`reports/gates/3a_full.json`).

## 12. CSI-2 receiver: aligner, lane merger, error handling (v2.0)

**Aligner (`rtl/csi2_aligner.sv`).** The D-PHY sync byte 0xB8 is sent LSB first as 0,0,0,1,1,1,0,1
after HS-zero. The aligner searches the 16-bit window `{din, prev}` at offsets 0..7 and locks on
the first match; `prev` is cleared in LP. No earlier offset can match: a shifted prefix of 00011101
preceded by zeros has at least four leading zeros. It is proven for every bit phase in
`formal/csi2_aligner.sby`. *Alternative:* a full 8-way correlator with a vote over several bytes,
for noisy links. Not needed here: a false lock corrupts one packet, and the ECC/CRC catch it.
One end-of-burst case was a real bug (bug_log #36c): at offset 0 the last byte is complete one clock
before it would normally be output, so a burst that ends there without HS-trail must still deliver it.

**Lane merger (`rtl/csi2_merge.sv`).** Packet bytes are distributed round robin, so the merger pops
one byte from *every* active lane at a time, never a lane on its own. That keeps the order correct
whatever the skew; a 16-byte FIFO per lane absorbs the skew. The hard part is the end of a burst:
lanes end at different byte counts (packet length mod L, different HS-trail lengths). The rule, after
three iterations found by the error campaign (bug_log #36):
* flush only when the lane the next byte must come from (the first empty active lane) has *ended*.
  A lane that is merely late is waited for, and "ended" means it was in HS during this burst and is
  back in LP;
* also flush when every lane is back in LP, so a lane that never starts cannot hang the merger.

**Contract: one packet per HS burst.** The receiver assumes every packet is its own SoT … EoT burst. That is CSI-2 v1.x behaviour: TI application note SDAA236 (DS90UB960-Q1): "Between long and short packets, and between different long packets, the CSI-2 transmitter must enter low-power state (LPS)" (https://www.ti.com.cn/document-viewer/cn/lit/html/SDAA236/GUID-154C61D8-BA7F-4105-9807-F7CF3004853F). Packets back to back without LP in between are the LRTE feature of CSI-2 v2.0+; some sensors use it (they then need an LRTE-capable receiver). It is not implemented here.

**Error-handling strategy.** One packet per burst gives a natural recovery point: the next SoT.
Everything the receiver cannot trust is dropped *before* it reaches the ISP, and counted:
uncorrectable header, wrong WC, unknown DT, foreign VC. What it cannot recall is forwarded and counted:
payload with a CRC error, the complete groups of a truncated line (ending with EOL). The ISP's
frame_guard already turns short or long lines into well-formed frames (v1.0), so the receiver does
not need its own frame repair. *Alternative:* buffer a whole line and drop it on a CRC error. That
costs a line of RAM and adds a line of latency. A real ISP usually prefers the pixels plus a flag.
The table in `docs/csi2.md` lists each case; all of them are checked against `golden/csi2.rx_reference`
in 1000 seeds.

**VCX (v2.6), wire format unverified.** The 26-bit header ECC needs two more columns, and no public source
gives them. Three options were considered: leave VCX out (v2.1-v2.5), make the columns CSR-programmable, or
infer them. The user chose the third, labelled as unverified. The inference is narrow: if D0-D23 keep
their v1.x columns and the code stays SEC-DED, only 0x3D and 0x3E fit, so the order is a guess. A wrong order
shows up as `ECC_BAD` on VC 4-11 rather than as wrong pixels (for headers without a further bit error).
Programmable columns would need a syndrome matcher per column and could be configured into a code that is
no longer SEC-DED. The mode is a CSR bit, off by default. In the default mode the ECC logic is proven to
ignore the VCX bits; the whole receiver is tested with random values in them, and a mutant that uses the
26-bit ECC by default is caught. Details: `docs/csi2.md`, "VCX".

**Embedded data (v2.1).** DT 0x12 lines are captured, not streamed: the first one after each FS
puts its first 32 bytes, WC and CRC / truncation flags into a CSR window. Firmware reads sensor
metadata (exposure, gain, frame counter) from the first bytes, and a fixed window costs 256 + 19
flip-flops per clock domain and no RAM. *Alternatives:* a FIFO of all embedded bytes, or an AXI-Stream
side channel. Either lets software see every line, but needs a RAM and a consumer that keeps up (the
sensor cannot be stalled). For metadata a frame-rate snapshot is enough, and it can never back up into
the pixel path. The window crosses clocks as one block (toggle handshake, bank written only between FS
and the capture's end), so a read never mixes two frames. Embedded lines take any WC, so they are
also the one case where the HS-trail can be read as data. The reference model therefore now includes
the trail bytes per lane (docs/csi2.md).

**YUV422 (v2.2): bypass the ISP, do not convert.** The two options were (a) send YUV straight to the
output, or (b) feed it into the ISP's YCbCr path after CSC. (b) would give AE / AF statistics on YUV
sensors. But every stage before CSC is Bayer-specific (BLC, DPC, demosaic, WB, CCM), so it would need a
second input port deep in the pipeline and a second set of frame-guard rules. A YUV sensor has already
run its own ISP, so re-processing adds nothing to the picture. (a) costs a 2:1 mux and keeps the output
format identical to the ISP's own 4:2:2 mode, and the bytes are exact by construction. The price is no
3A statistics for YUV input. That is stated in docs/csi2.md, and statistics on YUV would be the v2.x
follow-up if wanted.

**Timing closure (bug_log #37).** The first P&R reached byte_clk 52–67 MHz against the 100 MHz gate.
The fixes add pipeline stages where the protocol tolerates latency and remove work from the rest:
* the merger is split into a pop stage and a gearbox stage; the gearbox is a 4-byte slot mux, because
  the lane count divides 4;
* the payload counter decrements `rem[15:2]` straight from its register;
* the CRC runs one clock behind the payload (mux-free per-count XOR networks) and is compared two
  clocks later;
* the ECC is split into a registered syndrome and a corrector. `csi2_ecc` stays the composition, so
  the formal proof still covers what is used.

Result: 109.4–112.6 MHz on 3/3 seeds (final RTL, `make all`). v2.1 (embedded data): 100.9–102.2 MHz after
bug_log #39. v2.2 registers the unpacker's group decision (bug_log #40): 108.8–117.0 MHz; final v2.4 tree 116.0–121.6 MHz; v2.5 114.2–125.8 MHz; v2.6 114.2–116.8 MHz.

## 13. CSI-2 clock crossing and buffering without back-pressure (v2.0)

**CDC.** Three kinds of signal cross from byte_clk to the ISP clock, each with the minimal safe structure:
* pixel groups: an async FIFO with gray-coded pointers and 2-FF synchronizers (`rtl/csi2_afifo.sv`).
  `formal/csi2_afifo.sby` proves, for any interleaving of the two clocks: each gray pointer changes at
  most one bit per step, the occupancy stays within 0..2^AW, the write pointer seen by the reader is
  never ahead (empty is never wrongly deasserted), and the occupancy seen by the writer is never below
  the truth (full is never wrongly deasserted). A synchronized copy may jump several counts when the
  other clock is faster; only "never ahead" is claimed, not "one step at a time";
* event counters: kept in gray code in byte_clk, so a 2-FF synchronized sample is always a value the
  counter really had (`rtl/csi2_gcnt.sv`). This replaces 12 handshakes;
* configuration: static registers through 2-FF synchronizers, which is legal because they may change
  only while the receiver is disabled (documented in the CSR map). The frame number crosses with a
  toggle handshake: it changes once per frame.

The single-clock build (`SYNC = 1`) removes the synchronizers. It is verified in the same e2e and
error runs.

**No back-pressure.** A sensor cannot be paused, so the FIFO must absorb the difference between the
link rate during a line burst and the ISP's 1 px/clk. Per line the ISP falls behind by
`d = W − T_line / T_isp` pixels; over a frame the backlog is about `H·d` (when d > 0) and must fit in
the FIFO plus what the next blanking drains. Measured (`csi2_fifo` gate): with 640-pixel lines the
largest backlog that fits is between 1,741 px (no overflow) and 2,891 px (overflow). With 1920-pixel
lines, a line period equal to the ISP time gives no overflow, and 2,641 px of backlog overflows.
Every decisive case agrees with the model. Hence 512 groups (2048 px, 2 DP16KD): one full line of
the widest supported frame. A 1080p sensor must have a line period ≥ 1920 / 74.25 MHz = 25.9 µs, which
any 1080p30 mode does (29.6 µs at 1125 lines). 1080p60 (14.8 µs) needs the 2 px/clk core.
Overflow is never silent: groups are dropped, `FIFO_OVF` counts them, and `STATUS[0]` is sticky.

---

### Regenerating

```
make data                              # build/data (if missing)
make -f mk/tradeoffs.mk tradeoffs      # reports/tradeoffs.{md,json}, ~35 s, yosys + twin
make -f mk/tradeoffs.mk tradeoffs-nosynth   # reuse build/tradeoffs/ netlists
```
