# Design decisions (with the measured numbers behind them)

Every number here is reproduced by `make all`. Sources: `reports/summary.json`,
`reports/tflite_selfcheck.json`, `reports/rounding_ablation.md`, `reports/quant_stats.md`,
`reports/utilization.md`, `reports/synth_util.txt`, `reports/ppa.md`, `reports/ab_table.md`.

## 1. The oracle is TFLite's BUILTIN_REF interpreter, not my own Python

Most 8x8 INT8 array projects check the RTL only against their author's Python. When the
RTL and that model share a misunderstanding of the quantization contract, both are wrong
together and nothing notices. Here the chain is:

```
.tflite --(TF 2.22 BUILTIN_REF reference kernels)--> logits_ref
   |--(golden/int_ref.py, NumPy int64)------------> logits_int   == logits_ref (0 / 38,000 logits, all intermediates on 50 imgs/program)
   |--(compiler -> tiled NumPy executor)----------> logits_tiled == logits_int (all 4,000 images)
   '--(compiler -> RTL in Verilator)---------------> logits_rtl   == logits_ref (compared directly in scripts/summary.py)
```

The last comparison does not go through int_ref, so the headline claim stands even if int_ref
had a bug. Why BUILTIN_REF and not the default resolver: the default (XNNPACK) path disagrees with
the reference kernels on **579 of 20,000** Net-M logits (and 77 of 18,000 Net-W logits), and even
BUILTIN_WITHOUT_DEFAULT_DELEGATES (optimized kernels, no XNNPACK) differs on **13** / **3**.
All differences are 1 LSB and change no argmax. "Bit-exact with TFLite" is only a precise
claim once you say which TFLite.

## 2. Why TFLite mixes double and single rounding

The integer contract (docs/spec.md §1) uses two requantization formulas:

* CONV_2D per-channel: `RDPOT(SRDHM(x, M), rs)`, which rounds twice (gemmlowp style: a rounding
  doubling high multiply, then a rounding right shift).
* FULLY_CONNECTED per-channel: `(x*M + 2^(30+rs)) >> (31+rs)`, which rounds once on the 64-bit product.

I treated the choice as something to measure rather than assume (`golden/rounding_ablation.py`, all test images):

| variant | Net-M logits wrong | Net-W logits wrong |
|---|---|---|
| contract (CONV double, FC single) | **0** / 20,000 | **0** / 18,000 |
| CONV single rounding | 578 | 77 |
| FC double rounding | 11 | 1 |
| both swapped | 582 | 76 |
| float32 instead of float64 effective scale | 0 | 0 |

The two rounding rules give different results only when the discarded bits sit exactly at a .5
boundary after the first rounding. That is rare per element, but it happens hundreds of times over
2,000 images. The reference CONV kernel goes through the classic `MultiplyByQuantizedMultiplier`
(two roundings). The per-channel FC reference path in this TF version rounds once. An observation
I did not chase further: XNNPACK's 579 disagreements are very close to the 578 of "CONV single
rounding", which is consistent with XNNPACK using single rounding for convolutions. The float32
vs float64 effective-scale ablation shows no difference on these two models, so that detail is not
yet exercised. The compiler still follows the reference code (float64).

## 3. Datapath widths and the accumulator bound

* Every CONV/FC input has zero point -128, so `q - zp = q + 128 = a` is a **uint8**. The array
  multiplies u8 x s8 with no input-offset correction term (no `sum(w)*zp` precompute), and
  SAME padding is simply `a = 0`.
* Product bound: `|a*w| <= 255*127 = 32,385` (s16).
* Column partial sum per K-tile (8 rows): `8*32,385 = 259,080 < 2^19`, so **s20** in the array.
  This is the timing fix: the MULT18X18D output is registered and feeds only a 20-bit adder tree,
  never a 32-bit carry chain. An earlier 8x8 probe that fed the multiplier straight into a 32-bit
  accumulator capped at 62.8 MHz.
* ACC is s32. The contract bound is `K*255*127 <= 25.4 M` for the largest K (784, Net-W FC), which
  needs 26 bits. The largest value observed is **688,483** (Net-W FC, `reports/quant_stats.md`).
  s32 is kept because it is the TFLite contract (int32 accumulator + int32 bias) and it costs only
  ACC width, not multipliers.
* PPU: `x = acc + bias` (33-bit), `x*M` with M a u31 in [2^30, 2^31) gives a 64-bit product,
  pipelined over 8 stages, about 4 MULT18X18D per lane. All observed shifts are in rs ∈ {7..13}
  (sh <= 0 always), so only right shifts are needed. The compiler refuses sh > 0.

## 4. SRAM sizing

| memory | size | Net-M use | Net-W use | why this size |
|---|---|---|---|---|
| ASRAM A/B | 2 x 2048 x 64 b | max 784 words (28x28x8) | 784 | ping-pong HWC8. 2048 leaves room for 32x32x16 or 45x45x8 |
| WSRAM | 4096 x 64 b | 1,368 words | 1,784 words | holds the wider stretch Net-M (16-32-32, ~2,450 words) |
| PSRAM | 128 x 68 b | 72 entries | 40 | NT*8 entries per layer (pad channels included) |
| ACC | 1024 x 256 b (8 x s32) | 784 rows (conv1) | 784 | an M-chunk of <= 1024 output pixels. Larger layers are chunked (tested by the 9 large one-shot tests) |
| DESC | 16 x 128 b | 7 | 5 | frozen op set, 16 layers |

All of them are simple-dual-port RAMs through `rtl/sdp_ram.sv`. Yosys maps them to **49 DP16KD**
(the 1024x256 ACC is 15 of them) plus 32 small LUTRAMs. A true-dual-port RAM with two write ports
would not infer DP16KD (a 4096x12 test became 264,923 LUT4), so every memory has one write port and one read port.
AXI writes and the datapath share the write port through a mux, which is legal because
memory-window access is only allowed while BUSY = 0.

## 5. Loop order, fused drain and the PPU lane count

The loop nest is N-tile (8 output channels) → M-chunk (≤ 1024 output pixels) → K-tile (ky, kx, cg)
→ m. One activation word (8 input lanes) is issued per cycle, and each cycle produces one 8-channel
partial-sum vector.

* **Fused drain.** On the last K-tile the ACC read-modify-write result goes straight into the
  PPU instead of being written back and read again. The drain therefore costs no cycles of its own.
  It overlaps the last K-tile, plus a 17-cycle write latency per block (29 for Variant B).
* **PPU lanes = 8.** The fused drain delivers one 8-channel vector per cycle, so the PPU must
  accept 8 requantizations per cycle or the array stalls. A 1-lane PPU would turn the M-cycle
  drain into 8M cycles: about +80% on conv1 (KT = 9) and +90% on the FC layers. Eight lanes cost
  32 of the 97 MULT18X18D, which is cheaper than losing that throughput.
* **KT_MIN = 8.** A weight tile is 8 WSRAM words and loads into the shadow bank while the
  current tile computes, so every K-tile lasts at least 8 cycles. The same minimum also removes the
  ACC read-modify-write hazard for small M. FC layers have M = 1, so they are weight-load-bound:
  Net-M FC is 640 cycles for 2,880 MACs (7% utilization), and Net-W FC is 1,632 cycles (Variant B). Reusing
  each weight tile across a batch would fix this. That is an obvious extension, but it is not built
  here because the stream is batch-1.
* **Cycle model.** `compiler/cycle_model.py` mirrors the sequencer state machine state by
  state: fetch (4), prologue (8), max(Mc, 8) per K-tile, Mc for the last K-tile, then a
  WRITE_LAT tail = D_ISSUE + ARRAY_LAT + ACC_LAT + PPU_LAT = 3 + 4 + 2 + 8 = 17 cycles (Variant B:
  3 + 16 + 2 + 8 = 29). MAXPOOL is fetch (4) + 4 reads per output word + POOL_LAT (4).
  Per layer: `4 + NT * chunks * (8 + sum_{kt<KT-1} max(Mc, 8) + Mc + WRITE_LAT)`.
  Timing closure added one issue register between the sequencer and the RAMs (D_ISSUE 2 -> 3,
  POOL_LAT 2 -> 4 with the extra pool read-data register, WRITE_LAT 16 / 28 -> 17 / 29); P_PRO and KT_MIN did not change, because
  weight loads, swaps, PSRAM loads and activations all pass through that same register.
  It is not a closed-form estimate, and it matches PERF_LAYER exactly for every layer of both
  programs and all 249 one-shot layers (289 with the 40 packed conv1 layers), FC included. The ±1% FC fallback that the plan allowed
  for was not needed.

## 6. conv1's 1/8 utilization (and the fix)

conv1 has Cin = 1, so only lane 0 of each 8-lane activation word is real. It runs at **12.4%**
MAC utilization and takes **7,097 of 16,367** Net-M cycles (43%, delivered Variant B). conv2 and conv3 run at 96–98%
(`reports/utilization.md`). The fix is Stretch 1, *tap packing*, now implemented: the image loader writes the 9
taps of each output pixel into 2 words (8 + 1), so conv1 becomes a 1x1 layer with Cin = 9 (CGi = 2, KT = 2)
and no padding logic in the sequencer.

* **Descriptor.** Bit 10 (`packed_taps`) on descriptor 0, set by the compiler for a first CONV layer with
  Cin = 1, input bank A, W <= 64 and 2*Ho*Wo <= 2048 (otherwise unpacked, as before). H, W and pad stay
  the image's; Cin = 9. Weights are repacked as an FC-style tile pair (tap t = ky*3+kx -> input lane t).
* **Loader.** Two 64 x 8 b line buffers (rows y-2, y-1; yosys maps them to 8 + 8 TRELLIS_DPR16X4) and a
  3x3 window. At pixel (y, x) it emits outputs (y-2+pad+sr, x-2+pad+sc), sr/sc = 1 only for SAME at the
  last row/column, so up to 4 outputs at the last pixel. Each output is 2 write cycles with TREADY low;
  the next pixel is accepted in the last write cycle (never after the frame's last pixel, so DONE and the
  next frame's SOF cannot collide). Out-of-image taps are masked by position, so stale line-buffer data
  after a resync never leaks. Framing rules unchanged.
* **Sequencer.** `is_pk`: K-tile loop ends after CGi tiles (like FC), im2col window = 1x1 over Ho x Wo
  without padding. No new states, so the cycle model only changes KT.
* **Measured** (Variant B, PERF_LAYER == model, 0 mismatches vs int_ref and TFLite REF): conv1
  7,097 → **1,609** cycles (model prediction 2 x 784 + 8 + 8 + 29 + 4 = 1,609). Net-M 16,367 → **10,879**
  (+50% throughput), Net-W 13,527 → **8,039**. The loader costs about 2 cycles per conv1 output pixel of
  image load (outside PERF_*), instead of 1 per pixel.

Area (synth_ecp5, Variant B): LUT4 7,772 → 8,280 (+508), FF 14,492 → 14,610 (+118), TRELLIS_DPR16X4 32 → 48.
The wider Net-M stretch (38,822 cycles before packing, 27,846 after, 98.90%) shows the other direction of the same
trade-off on the same RTL.

## 6b. Functional safety: weight-SRAM bit flips

`scripts/fault_inject.py` loads a corrupted weight image over AXI and runs 200 test images on the RTL.
It flips 32 random weight bytes per trial, either the sign bit or the LSB, over 100 trials:

* Sign-bit flips cost 0.71 points on average and 22 points in the worst trial. 49 of 100 trials lost accuracy.
* LSB flips never changed a prediction.

A single sign flip moves a weight by 128, about the whole int8 range. Per-word parity on the 64-bit WSRAM
word would detect it. SEC-DED at 8 bits per 64 would correct it, at the cost of 12.5% more WSRAM width.

## 7. Broadcast (Variant A) vs weight-stationary systolic (Variant B)

Both arrays sit behind one port contract and are verified by the same regression. The measured table is in `reports/ab_table.md`:

| | A broadcast | B systolic (delivered) |
|---|---|---|
| psum latency (array in → 8 psums out) | 4 cycles | 16 cycles (skew 7 + 8 rows + de-skew) |
| Net-M / Net-W cycles | 16,259 / 13,467 | 16,367 / 13,527 (+0.7% / +0.4%) |
| FF | ~11.3k (v1) | 14.5k (skew, east regs, de-skew, diagonal control chain) |
| MULT18X18D / DP16KD | 97 / 49 | 97 / 49 |
| fan-out per activation byte | 8 columns (broadcast wire) | 1 neighbour |
| ECP5 critical path | sequencer / RAM address (not the array) | same |

**Why ship B anyway?** At 8×8 on ECP5 the array is not the bottleneck, so B's short local wires buy no Fmax.
B costs 12 cycles per output block, which is the skew/de-skew latency, plus about 2.5k FF. B was shipped because the plan's
rule was "ship B if the unchanged regression is green", and because the systolic structure is the one that
scales. At 16×16 or 32×32 the broadcast fan-out and the 5-level adder tree grow while B's wires stay local.
The interesting part of B is the weight swap. The swap pulse and the shadow-row writes travel on a
diagonal control chain, so PE(r,c) changes tiles exactly r+c cycles after the array input. That is the same delay as its
activations, which is why the sequencer and the KT_MIN = 8 schedule are unchanged. A mutant that swaps
every PE at once fails the cocotb array and GEMM tests.

## 7b. COLS sweep: what more output-channel lanes buy (stretch)

`COLS` = output-channel lanes of the array = PPU lanes = N-tile width (`-DNPU_COLS=4|8|16`, env
`NPU_COLS` for the compiler / tiled executor / cycle model). ROWS stays 8, so the HWC8 activation
layout, the 8-row weight tiles, KT_MIN = 8 and P_PRO = 8 are unchanged. Measured (Variant B,
`reports/cols_sweep.md`, every number from PERF counters, synth_ecp5 or nextpnr):

| COLS | Net-M cycles | Net-W cycles | LUT4 | FF | MULT18X18D | DP16KD |
|---|---|---|---|---|---|---|
| 4 | 20,012 | 14,024 | 6,510 | 8,933 | 49 | 34 |
| 8 (delivered) | 10,879 | 8,039 | 8,153 | 14,797 | 97 | 49 |
| 16 | 6,962 | 5,448 | 23,081 | 28,238 | 129 | 79 |

(LUT4 etc. from `synth_ecp5` of `pnr_wrapper`.)

**Drain/compute balance holds for every COLS.** The PPU has COLS lanes and consumes one psum vector per
cycle (fused drain), so the last K-tile never stalls. Output writes do not stall either: with
COLS = 4 a vector is half an HWC8 word and goes in with byte enables (the ASRAM bank becomes 8
byte-lane 2048 x 8 RAMs, same DP16KD count); with COLS = 16 a vector is two words, and the bank
is split into even/odd-word sub-banks (2 x 1024 x 64) so the word pair is written in one cycle.
The only cycle cost of a wider array is Variant B's latency: ARRAY_LAT = 8 + COLS (de-skew spans
COLS columns), +8 cycles per output block from 8 to 16. Conv1 (Cout = 8) therefore gets slightly
*slower* at COLS = 16 (1,609 → 1,617): half the columns idle.

**Where the 16-wide speed-up stops.** Net-M is 1.56x faster at COLS 16 than at 8, not 2x: conv1 and
the pools (2,953 of 10,879 cycles at COLS 8) do not scale. CONV2/CONV3 halve exactly (3,606 → 1,813,
3,680 → 1,858). Every CONV issue reads one 8-byte ASRAM word and does 8 x COLS MACs, so the roofline
ridge sits exactly at the layers' arithmetic intensity (AI = COLS MAC/byte for full tiles): the array
and the 8 B/cycle activation port are balanced for every COLS, and the CONV layers reach 95-98% of
the peak (`docs/img/cols_sweep.png`).

**FC is weight-load bound.** With M = 1 each K-tile takes KT_MIN = 8 cycles to load 8 weight rows
for one issue; FC throughput is set by WSRAM row bandwidth (COLS bytes/cycle), not by MACs. FC
runs at 4.5 MAC/cycle at COLS 8 (peak 64). COLS doubles the row width (and halves the N-tiles), so FC time falls
(946 → 640 → 330 cycles), but FC stays 9x under its roof. The fix for FC is weight reuse
across a batch, not more columns.

**LUT/DSP scaling.** The PPU needs 4 MULT18X18D per lane and the array 1 per PE, so DSPs grow as
8·COLS + 4·COLS + 1 = 49 / 97 / 193. **193 does not fit the LFE5U-85F (156 MULT18X18D).** COLS = 16
therefore multiplies array columns 8..15 in LUTs (`DSP_COLS = 8`, a shift-add tree; COLS ≤ 8
is unchanged): 129 DSPs, and LUT4 goes from 12,516 (all-DSP netlist, 193 MULT18X18D, unplaceable; `reports/cols_sweep/synth_pnr_wrapper_c16_alldsp.log`) to 23,081.
FF scales roughly linearly (skew/east/de-skew registers, ACC and PPU pipelines). DP16KD grows by
the COLS-wide WSRAM (4096 x 8·COLS bits) and ACC (1024 x 32·COLS bits): 34 / 49 / 79. The WSRAM
depth is kept at 4,096 words, so its byte capacity scales with COLS (16 / 32 / 64 KB).

**Fmax.** Per-seed nextpnr results are in `reports/cols_sweep.md` (50 MHz gate, three seeds per COLS).
COLS 4 and 8 keep their critical paths outside the array (COLS 4: image loader, as in v1.2). At
COLS 16 seed 1's critical path is the global clock enable: `ce = !(res_tvalid && !res_tready)` is
derived combinationally from `m_axis_res_tready` and fans out to every datapath register (28k FF at
COLS 16, twice COLS 8). This is the documented spec choice from review round 2; a wider array makes
it the first thing to fix (a registered skid buffer on the result stream would decouple it).

## 7c. v1.4: depthwise, 1x1 and residual ADD on the same array

**Depthwise on a systolic array: reuse.** DEPTHWISE_CONV_2D (3x3, depth_multiplier 1) runs on
the unchanged 8x8 array with **diagonal weight tiles**: tile `(nt, ky*3+kx)` holds `w[nt*8+c][ky][kx]`
at row `r = c` and zeros elsewhere, so column `c` of the array only sees input lane `c` of the
input channel group `cg = nt`. The sequencer change is small: "DW: the input group follows the
N-tile, KT = 9" (`cg_last` forced, K-tile address steps `+CGi` / `+W*CGi - 2*CGi`, source base
`+nt`). Requantization, ACC, PPU, drain and the cycle model are the CONV ones.
The cost is utilization: only the 8 diagonal PEs of 64 do useful work.

| Net-DS DW layer (14x14x16, SAME) | value |
|---|---|
| useful MACs `Ho*Wo*C*9` | 28,224 |
| measured PERF_LAYER (= model) | **3,606** cycles (2 N-tiles x (8 + 9 x 196 + 29) + 4) |
| ideal at 64 MAC/cycle | 441 cycles |
| measured utilization | **12.2%** (theoretical bound 1/8 = 12.5%; the rest is prologue / tail) |

*Dedicated 8-lane depthwise datapath (estimate, not built).* 8 channel lanes x 9 taps = 72 int8
MACs per cycle, a 3x3 window per lane fed from two line buffers (2 x W x CG words, 1-2 DP16KD),
8 adder trees of 9 products, reusing the PPU. It reads every input word once: about
`H*W*CG + 2*W*CG + PPU tail` = 392 + ~60 ≈ **450 cycles** instead of 3,606 (8x), Net-DS
12,111 → ~8,960 cycles (-26%). Cost: 72 multipliers; yosys 0.33 maps every multiply to a
MULT18X18D (no 9x9 packing), so 72 DSPs (only 43 are left on the 85F after v1.4) or ~3k LUT4 as LUT
multipliers, plus ~1.3k LUT4 of adder trees, ~700 FF of window registers and a second sequencer
walker. At this network size DW is 30% of Net-DS's cycles; a dedicated unit pays off only for
MobileNet-like nets where DW dominates. Reuse costs 0 DSP and ~50 LUT4 of sequencer logic.

**1x1 CONV** reuses the conv1 tap-packing path ("1x1 over the Ho x Wo grid, KT = CGi"),
selected by descriptor bit 10 on a non-first CONV descriptor with pad = 1. No new RTL.
Net-DS PW (14x14, 16 → 16): 862 cycles, 90.9% MAC utilization.

**ADD quantization and left_shift = 20.** TFLite rescales both int8 inputs to a common scale
`2*max(s1, s2)` and does the addition in int32. `v = q - zp` has at most 9 bits + sign, and
`v << 20` keeps it below 2^28, so the two scaled inputs (each `|s| <= 2^27` because their real
multipliers are <= 0.5) and their sum fit int32 with headroom while keeping 20 fractional bits:
the rounding error of the input rescale is ~2^-20 of an LSB and never reaches the output. The output
multiplier absorbs the 2^-20 (`rso` = 16..20 in practice). Because `v << 20` has 20 zero LSBs,
`SRDHM(v << 20, M) = (v*M + 2^10) >>> 11` exactly (both signs; derivation in `rtl/add_unit.sv`),
so the input stage needs a **10x31 multiply** (2 MULT18X18D) instead of 32x31 (4). The rounding
variant was measured, not assumed (`golden/add_rounding.py`): double rounding (the
`MultiplyByQuantizedMultiplierSmallerThanOneExp` = SRDHM + RDPOT form) gives 0 mismatches on all
65,536 int8 pairs of 12 random ADD models; single rounding gives 1. ADD output and DW were also
checked on Net-DS's intermediate tensors (DW with single rounding: 127 wrong elements on 50 images).

**ADD datapath.** The two operands of an output word are read in consecutive cycles from the
same ASRAM read port (2 cycles per word), so the add unit is one 8-lane pipeline shared by both
operands (parameters selected by an operand tag): U1 `v = a + c`, U2/U3 product (registered twice),
U4 `>>> 11`, U5 RDPOT, U6 hold / sum. The sum enters the existing PPU (bias 0, Mo, rso, zp, clamp)
through a 2:1 mux in front of its input, so the output rescale, clamp, write path and dst
addressing are shared with CONV. Cost: 8 x 2 = 16 MULT18X18D (97 → 113), ~1.9k LUT4, ~1.7k FF
(npu_top synth). Measured: Net-DS ADD (14x14x16 = 392 words) **821 cycles** = 4 + 16 + 2 x 392 + 17.

**Residual buffering: offsets, not a third bank.** With two ping-pong ASRAM banks the residual
(pool output) would be overwritten by the branch. Instead of a third 2048x64 bank (8 more DP16KD and a
third read/write mux on every ASRAM port) the descriptor got base-address offsets (`src_off`, `dst_off`, ADD
`src2_off` + `src2_bank`, previously reserved bits) and the compiler plans tensor placement
(bank, offset) with liveness: Net-DS keeps the residual at A@0 and writes the branch's PW output to
A@392. Costs: one 11-bit adder on the K-tile offset register (folded into `koff_base`, computed in
the prologue), the dst pointer init, and none on the issue path. Same-bank read/write at disjoint
offsets is legal (simple-dual-port RAM). The limit is capacity: residual + branch tensors must fit
2 x 2048 words.

## 7d. v2.0: a tiny Vision Transformer on the same bitstream

**Model.** Net-ViT (`models/train_vit.py`): 7x7 patches → 16 tokens, dim 48, 2 encoder blocks, 2 heads, MLP
ratio 2, GELU, global average pooling. LayerNorm is written by hand with `d*d` (MUL) because Keras
`LayerNormalization` emits SQUARE, which the int8 converter leaves in float (`reports/vit_probe.md`). The
converted graph has 84 ops: FULLY_CONNECTED 13, MUL 13, ADD 11, MEAN 11, RESHAPE 9, TRANSPOSE 8, SUB 5,
RSQRT 5, BATCH_MATMUL 4, SOFTMAX 2, GELU 2, CONV_2D 1.

**Golden model: implement the integer arithmetic, read the float-defined tables out of TFLite.**
* SOFTMAX, MEAN, MUL, SUB, ADD, BATCH_MATMUL and FULLY_CONNECTED are integer kernels in TF 2.22's reference
  path, so `golden/int_ref.py` implements them: gemmlowp fixed point for SOFTMAX (exp_on_negative_values,
  one_over_one_plus_x Newton-Raphson, GetReciprocal), `QuantizedMeanOrSum` with the 1/n factor folded
  into the output multiplier, `MultiplyByQuantizedMultiplier` per op class. Rounding was **measured**, op by op
  (`golden/vit_rounding.py`): every op is fed REF's own input tensors (op-local, so errors cannot
  propagate) and every op is also cut out as a one-op model and driven with random int8 inputs. Result:
  FULLY_CONNECTED uses single rounding (2,805 wrong elements with double rounding), and every other class
  uses double rounding (BATCH_MATMUL 837, MEAN 2,207 and MUL 10,568 wrong elements with single rounding).
* GELU and RSQRT are defined in TFLite by float math evaluated in C++ (`std::erf`, `1/std::sqrt`, float →
  int8 rounding) while preparing a 256-entry table. Reimplementing that in Python would agree "almost
  always". `math.erf` vs `std::erf` and float32/float64 order of operations can differ in the last ulp, and
  one ulp at a rounding boundary flips an int8 output. So the table is **read out of the interpreter**:
  `golden/tflite_oneop.py` copies the real model with the flatbuffer object API (`ModelT`), keeps only
  that operator and its tensors (exact scales and zero points), packs it with `flatbuffers.Builder`, and
  invokes BUILTIN_REF on all 256 int8 inputs. The table equals TFLite by construction for this TF version.
  ADD/MUL with a scalar constant (`+eps`, `*1/sqrt(d_k)`) are also single-input tables. Their entries are
  computed with int_ref arithmetic **and** read out of the interpreter, and the compiler refuses the model
  if the two disagree.
* Gate: all 2,000 test logits and 4,200 intermediate tensors (2,476,500 elements, 50 images) equal
  BUILTIN_REF (`golden/tflite_selfcheck.py`).

**Layout instead of data movement.** Activations stay in HWC8 storage tensors (rows = tokens). Each
TFLite tensor carries an *index map* into its storage tensor. RESHAPE and TRANSPOSE only rewrite the
index map, so they emit no descriptor. Every consumer checks that its operand's index map has an addressing
pattern the hardware supports (row-strided, word-aligned head blocks, contiguous softmax segments) and derives
offset and stride from it. For an elementwise broadcast, the check computes, for every output element, the
address each hardware mode would read (same element / word = row, lane 0 / word = channel group), and
requires the operand's broadcast index map to equal one of them exactly. Anything else gets a CompileError.
The first v2.0 version checked only shapes and sizes, and accepted two graphs it computed wrongly (bug V7). Q, K and V of head h are channel blocks 24h..24h+23 = three words at word
offset 3h, row stride 6.

**FULLY_CONNECTED per token** = the existing 1x1 layer with a row stride. Its input zero point is folded into
the bias: the array computes Σ(q+128)·w, so `bias' = bias − (128 + zp_in)·Σ_k w`, which is exact.

**BATCH_MATMUL on the weight-stationary array.** One operand must become the weight operand. A new
descriptor op **WCOPY** copies it from ASRAM into WSRAM tiles. K for Q·Kᵀ is stored token-major, so its
tiles are 8x8 transposes. V for A·V is copied word for word. Zero points are corrected exactly:
Σ(a−128−za)(qw−zw) = Σ a·(qw−zw) − (128+za)·Σ_k(qw−zw).
* The first term is computed on the array: WCOPY appends KT **constant tiles of −zw**, and the MAC layer's
  activation K-tile index wraps modulo KT (`act_kt_mod`). The array therefore computes the row-sum term
  Σ a·(−zw) itself, with no new datapath. Cost: twice the K-tiles.
* The second term depends only on the output column. WCOPY sums each column while copying and writes
  `bias_j = (128+za)·(K·zw − Σ_k qw[j,k])` into PSRAM. For A·V, za = −128, so this term vanishes.
* Limit: zw = −128 cannot be corrected with int8 tiles, and the compiler refuses it.
* Why not 9-bit weights? It would touch every PE of the array and the CNN timing. The correction tiles
  cost only cycles in two small layers.

**Softmax, LayerNorm and GELU run on a vector unit (VPU) next to the array, not on the array.**
* These ops have no reduction over a weight matrix, so on the array they would use 1 of 64 MACs.
* The VPU processes one HWC8 word (8 lanes) per cycle:
  - LUT: 16 tables × 256 × 8 bit, 8 lane copies.
  - BIN: the v1.4 ADD input stage extended with SUB and MUL; operand 2 may be broadcast per row (lane 0)
    or per channel (one constant row).
  - MEAN: over the channels of a row (masked lane sum) or over rows (per-lane sums). The PPU does the
    rescale.
  - SOFTMAX: max pass, exp-sum pass (EXP RAM of int32 exp values indexed by max − q, 0 below diff_min,
    so the reference's diff_min test is implicit), a Newton–Raphson reciprocal with a 4-stage pipelined SRDHM, and an
    output pass at one lane per cycle (one 32x32 multiplier instead of eight).
* Its integer arithmetic is the int_ref arithmetic. The cocotb tests drive it with the real Net-ViT
  parameter sets.

**Why one lane per cycle in the softmax output pass.** It is the cheapest exact choice. The output is
`RDPOT(SRDHM(recip, e), nbo+23)`, a full 32x32 high multiply with exact rounding. Eight lanes would cost
eight 32x32 multipliers (~32 MULT18X18D, more than the 156-DSP 85F has left). Measured cost: softmax is the
largest single VPU item (see `reports/vit_perf.md`). The next step would be overlapping segment s's
reciprocal with segment s+1's max/exp passes.

**Descriptors and memories.** v2.0 descriptors are 256 bits. The high half is honoured only if low-half
bit 15 is set, a bit that is reserved (0) in every v1.4 descriptor, so CNN programs never depend on the
high-half RAM contents. DESC grows from 16 to 128 entries, WSRAM from 4,096 to 8,192 words and PSRAM from
128 to 2,048 entries. Per-layer cycle counts go to a 128-entry RAM, which stays readable while the core
runs. The 16 PERF_LAYER registers are unchanged.

## 7e. v2.1: MobileNetV2 with DRAM, DMA, tiling and double buffering

The model is MobileNetV2-0.35 at 96x96 RGB with 4 classes: 64 TFLite ops (CONV_2D 35, DEPTHWISE_CONV_2D 17,
ADD 10, MEAN 1, FULLY_CONNECTED 1). It does not fit on chip.
* The largest activation tensor (48x48x48) is 13,824 HWC8 words; one ASRAM bank holds 2,048.
* The weights and parameters are about 415k parameters.

So v2.1 adds a DRAM (64-bit AXI4, modelled in the Verilator harness) and an RTL DMA engine. Numbers below
are for DRAM latency 20 cycles and 8 B/cycle. They come from `reports/mbv2_perf.md`, and every cycle number
equals the RTL PERF_LAYER counters.

**Every activation tensor lives in DRAM.**
* The simplest correct schedule writes every layer's output to DRAM and reads it back for the next layer.
* It also makes every intermediate tensor checkable after each inference: a hash of all 64 tensors per image
  and a byte read-back on 50 images.
* Cost: 1.40 MB read + 0.54 MB written per inference. Weights and parameters are 0.67 MB of the reads
  (PSRAM entries take 16 B each); activations are 1.27 MB in and out.
* Keeping the small late-stage tensors on chip (6x6 and 3x3 maps fit easily) is the obvious next
  optimization. It was not done, so the measured numbers stay a clean baseline.

**Tiling (compiler, `compiler/mbv2_compile.py`).** A layer runs as *steps*. A step is one compute descriptor
plus the DMA commands that feed it.
* *Row bands.* The band height is the largest number of output rows whose input rows (plus the 3x3 halo,
  times the stride) fit an A slot while the output rows fit a B slot.
  * Per-band `pad_t` / `pad_b` flags make a band bit-identical to the same rows of the whole layer.
    These flags are only set on the first / last band, and SAME stride-2 pads 0 top / 1 bottom on an even
    input, 1 / 1 on an odd one (both checked on RTL in the v2.1 review).
  * The 48x48 stem output is split into 12 bands at 1,024-word slots.
* *Weight chunks.* When a layer's weights exceed half of WSRAM (4,096 words) or half of PSRAM, the layer is
  cut into groups of N-tiles that write into one output slot. The head 1x1 (112→1,280) is cut into 5 chunks.
  A descriptor field `dst_stride8` keeps the HWC8 stride of the whole layer.
* *Refusal.* If one output row or one N-tile does not fit, the compiler raises CompileError.

**Double buffering.**
* A, B, WSRAM and PSRAM are each split in two halves.
* While step *i* computes, the DMA engine fetches step *i+1*'s input band and the next weight unit, and
  writes step *i−1*'s output band back.
* DMA writes only A / WSRAM / PSRAM and reads only B, and compute reads A and writes B. So the two never
  compete for an SRAM port, and no arbitration logic was needed.
* Dependencies are expressed with a counter, not a scoreboard. A compute descriptor carries
  `wait_en` / `wait_n` ("start when at most `wait_n` DMA commands are outstanding"). The compiler sets
  `wait_n` so that every command the step reads (RAW) or whose source region it overwrites (WAR) has
  completed. The hardware cost is a 3-bit outstanding counter and one comparator.
* The tiled executor checks the waits by running each DMA as **late** as the waits allow ("lazy"), and it
  must still equal int_ref.

| same program, same DRAM | cycles / inference |
|---|---|
| no prefetch (every compute waits for all DMA, whole banks as one slot) | 668,879 |
| **double buffering** | **584,508 (1.14x faster)** |

The gain is modest, for three reasons:
1. Halving the slots makes bands smaller, so more halo rows are re-fetched and there are more descriptors
   (405 → 598).
2. The single DMA engine is in order with one burst outstanding, so a write-back and the next prefetch
   serialize.
3. Many late layers are too small to hide 20 cycles of latency per burst.

27.5% of all cycles are still spent waiting for DMA.

**DRAM bandwidth and latency.** The same compiled program, re-timed by the cycle model (exact for any fixed L ≥ 1 and
latency L and beat interval P; RTL-checked at L=20/P=1, L=20 without prefetch and L=100/P=2):

| B/cycle | L=20, DB | L=20, no DB | L=100, DB | L=100, no DB |
|---|---|---|---|---|
| 8 | 584,508 | 668,879 | 663,917 | 764,159 |
| 4 | 775,471 | 901,646 | 868,499 | 996,926 |
| 2 | 1,209,359 | 1,367,180 | 1,312,541 | 1,462,460 |

* Halving the bandwidth from 8 to 4 B/cycle costs 33%.
* Raising the latency from 20 to 100 cycles costs 14%.
* So at this size the accelerator is bandwidth-bound in the 1x1 layers and compute-bound in depthwise.
  The roofline (`docs/img/mbv2_roofline.png`) shows this: the PW points have an arithmetic intensity of 5–15
  MAC/B, below the ridge point of 64 / 8 = 8 MAC/B or near it.

**Where the time goes.**

| kind | layers | cycles | share | MAC utilization |
|---|---|---|---|---|
| depthwise 3x3 | 17 | 271,730 | 46.5% | 9.1% |
| 1x1 | 34 | 239,577 | 41.0% | 52.7% |
| stem 3x3/2 | 1 | 42,747 | 7.3% | 36.4% |
| ADD / MEAN / FC | 12 | 30,454 | 5.2% | — |

* Depthwise is the bottleneck. It reuses the systolic array with diagonal weight tiles (§7c), so at most 8
  of 64 PEs are busy.
* The dedicated 8-lane depthwise datapath estimated in §7c would cut those 271,730 cycles by about 8x.
  Whole-model cycles would then drop by roughly 40%, to about 350k, before DRAM limits take over.
* It was not built: it costs 72 multipliers, and only 25 MULT18X18D are free on the 85F.

**Random DRAM.**
* With random latency and random beat gaps, the per-layer cycle counts are no longer a fixed function of
  the program, so the cycle model cannot predict them.
* G2 therefore checks data only: every logit and every tensor hash, on 5 seeds.
* The cycle model is exact for any fixed (L ≥ 1, P ≥ 1); L = 0 is refused, because the harness DRAM answers one
  cycle after a handshake at the earliest; this is checked on RTL for three configurations.

## 7f. v2.2: MobileNetV3-Small on the same bitstream

The model is `keras.applications.MobileNetV3Small`, alpha 0.75, 96x96 RGB, 4 classes, trained from scratch
on the synthetic shapes set. The int8 graph has 108 TFLite ops: CONV_2D 43, HARD_SWISH 19,
DEPTHWISE_CONV_2D 11 (8 of them 5x5), MUL 18, MEAN 10, ADD 6, RESHAPE 1. Each squeeze-and-excite block
converts to MEAN → CONV_2D (ReLU) → CONV_2D (+3 folded into the bias, ReLU6 fused) → MUL by a scalar 1/6 →
broadcast MUL.

**Why train instead of setting BN statistics by hand.**
* A MobileNetV3 quantized from random weights is degenerate: logit scale ~1e-8, the same output for every
  input. Bit-exactness on it proves nothing.
* Training for 12 epochs on CPU, with the BN momentum lowered to 0.9 (bug log N1), gives float 98.9% and
  int8 REF 98.9%, with healthy ranges everywhere.
* Gate G1 checks this on 100 test images:
  * 100 / 100 distinct logit vectors;
  * at least 88 distinct int8 values in every one of the 108 operator outputs;
  * logit scale 0.217.

**HARD_SWISH by table, not by arithmetic.**
* TFLite's int8 hard-swish is a fixed-point recipe: two multipliers, a reluish scale, and saturating shifts.
* Instead of reimplementing it, the compiler cuts each HARD_SWISH out of the real flatbuffer as a one-op model
  and reads its 256 outputs from BUILTIN_REF. The hardware is a table lookup, so it equals TFLite by
  construction, for any quantization.
* The same mechanism covers LOGISTIC and TANH (v2.0 used it for GELU / RSQRT) and the hard-sigmoid's scalar
  1/6 MUL. That scalar table is also computed with int_ref arithmetic, and the two must agree.
* Cost: a table needs a slot. 19 + 9 distinct tables needed 32 slots (16 DP16KD more).
* G2 checks the table method on 1,000 random quantizations, extreme scales and zero points included:
  318,904 elements, 0 mismatches. 64 further draws were refused by TFLite's own Prepare
  (`output_multiplier_exponent <= 0`).

**Squeeze-and-excite as a separate scale step.**
* The SE vector (1x1xC) is computed by ordinary layers: MEAN → two 1x1 layers on a 1x1 map → scalar-MUL table.
* It is then applied by the v2.0 vector unit: BIN multiply with `src2_mode` = 2, one C-vector DMA'd next to the
  band in the A slot, broadcast over every pixel of the band.
* MEAN must see the whole map before the multiply can start, so the map is read twice from DRAM, once for
  MEAN and once for the scale. The SE output is written once.
* Measured: the 9 SE blocks cost **136,037 cycles (19.9%)** and **461,808 B (18.5%) of the DRAM traffic**
  per inference. Most of that is the extra read of the map and the write of the scaled map.
* Fusing the scale into the following 1x1 layer would remove that round trip. Per-input-channel scaling cannot
  be folded into int8 weights exactly, so it would need a multiply on the array's input path. Not built.

**HARD_SWISH as its own layer** costs **45,643 cycles (6.7%) and 257,216 B (10.3%)** of DRAM traffic: each
one is a full DRAM round trip. A table on the PPU output (a fused activation) would remove both. It is the
cheapest next step: the PPU already writes one word per cycle, and a 256-byte table per lane per layer fits
the existing LUT RAMs.

**5x5 depthwise.**
* The sequencer's kernel walk is parameterized by k = 3 or 5. Padding is now 0..2 per side, and a band's
  halo is k − 1 rows.
* Late 432-channel layers do not fit WSRAM as 25 diagonal tiles per N-tile, so depthwise layers are split into
  channel chunks (`src_stride8`).
* 5x5 depthwise has the same 1/8 PE efficiency as 3x3. It is 21.3% of the cycles at 9.4% MAC utilization.

**Out-of-bounds taps carry the zero point.**
* Up to v2.1 every padded layer's input followed a ReLU, so zp = −128 and the pad byte a = 0 was right.
* After HARD_SWISH, zp = −122. TFLite pads with the zero point, so the array now feeds `pad_val` = zp + 128
  (one descriptor byte, 8 lanes).

**MobileNetV3 vs MobileNetV2 on this NPU** (`docs/img/mbv3_vs_mbv2.png`):

| | MobileNetV2-0.35 | MobileNetV3-Small-0.75 |
|---|---|---|
| MACs / inference | 10.66 M | 8.38 M |
| cycles / inference (measured = model) | 584,508 | 684,990 |
| MAC utilization | 28.5% | 19.1% |
| DRAM traffic / inference | 1.94 MB | 2.50 MB |
| cycles waiting for DMA | 27.5% | 34.5% |
| double buffering off → on | 1.14x | 1.14x |

MobileNetV3 does fewer MACs but takes 17% more cycles. All of that and more is the non-MAC work: SE,
HARD_SWISH as separate layers, and 1x1 layers on 1x1 maps (SE) that are pure weight-load. On accelerators
of this style "efficient" architectures need fused activations and an SE path to pay off. That is the measured
argument for the two next steps above.

## 8. Verification layering

| layer | checks | oracle |
|---|---|---|
| arithmetic | 131,072 PPU vectors (32,709 exact ties, both saturation sides) on Icarus/cocotb | `golden/int_ref.ppu` |
| array | 44 extreme patterns ({0,255} x {-127,127}) + 245 random with ce stalls | int_ref |
| GEMM | 20 shapes, M,N,K ∈ [1,96], 43,813 outputs | int_ref |
| single layers through the real sequencer | 240 random + 9 large (> 1024 px chunks) one-shot tests, data and PERF_LAYER | int_ref + tiled executor |
| full programs | 2 x 2,000 images streamed back to back, random TVALID gaps / TREADY stalls, no reset between images or programs | int_ref and TFLite REF |
| intermediate tensors | 50 images x every CONV/POOL layer, read back over AXI | int_ref (== TFLite REF tensors) |
| sensitivity | PPU tie mutant → 77 failures; KT_MIN 8→7 mutant → 41 data / 62 perf failures, 100/100 Net-M images wrong | — |
