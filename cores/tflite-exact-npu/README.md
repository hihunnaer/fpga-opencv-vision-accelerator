# tflite-exact-npu

**A descriptor-programmed INT8 CNN accelerator (SystemVerilog, 8×8 weight-stationary systolic array)
with a Python compiler that ingests full-integer `.tflite` files. On handwritten digits and a synthetic
wafer-defect classifier, every RTL logit equals TensorFlow Lite's `BUILTIN_REF` reference interpreter,
and every per-layer hardware cycle counter equals the compiler's cycle model. v2.0: the same bitstream
runs CNNs and a Transformer (a tiny ViT), and every logit equals the TFLite reference. v2.1: a
MobileNetV2 with weights and activations in DRAM (DMA engine, tiling, double buffering) on the same
bitstream, bit-exact, with a per-layer roofline analysis. v2.2: MobileNetV3-Small (hard-swish, squeeze-and-excite,
5x5 depthwise) as the sixth program on the same bitstream, bit-exact.**

> **Scope of the evidence.** Every result below comes from RTL simulation (Verilator, Icarus/cocotb), Yosys
> synthesis and nextpnr place-and-route reports. "Same bitstream" means the same synthesized hardware
> configuration, reprogrammed over AXI4-Lite in simulation without re-synthesis or reset. **The design has never
> been run on a physical FPGA board**, and the Vivado / Vitis HLS scripts have not been executed yet (see
> [Limitations](#honest-limitations)).

[繁體中文版 README](README.zh-TW.md)

| RTL logits == TFLite reference interpreter (tensorflow-cpu 2.22.0, `BUILTIN_REF`) | images | logits compared | mismatching logits | mismatching classes | top-1 (RTL = TFLite REF) |
|---|---|---|---|---|---|
| Net-M, MNIST test split | 2,000 | 20,000 | **0** | **0** | 98.75% |
| Net-W, synthetic wafer maps | 2,000 | 18,000 | **0** | **0** | 98.85% |
| Net-DS (v1.4): depthwise-separable + residual ADD, MNIST | 2,000 | 20,000 | **0** | **0** | 98.10% |
| **Net-ViT (v2.0): tiny Vision Transformer (attention, softmax, LayerNorm, GELU), MNIST, same bitstream** | 2,000 | 20,000 | **0** | **0** | 97.35% |
| **Net-MBV2 (v2.1): MobileNetV2-0.35, 96x96 RGB synthetic shapes, weights + activations in DRAM via DMA, same bitstream** | 1,000 | 4,000 | **0** | **0** | 96.10% |
| two random MobileNetV2 variants (v2.1, G3) | 400 | 1,600 | **0** | **0** | — |
| **Net-MBV3 (v2.2): MobileNetV3-Small-0.75 (HARD_SWISH, squeeze-and-excite, 5x5 depthwise), same bitstream** | 200 | 800 | **0** | **0** | 99.0% |
| 20 random-architecture `.tflite` models (model zoo) | 4,000 | 33,000 | **0** | **0** | — |
| Intermediate tensors read back over AXI (first 50 images, every CONV/POOL layer) | 100 | 500 tensors | **0** | | |
| Per-layer cycle counters vs compiler cycle model (both programs + 249 single-layer tests) | | | **0 cycles off** | | |

| TFLite disagrees with itself (logits vs `BUILTIN_REF`) | Net-M (20,000) | Net-W (18,000) | argmax changes |
|---|---|---|---|
| `AUTO` (default, XNNPACK) | 579 differ by 1 LSB | 77 | 0 |
| `BUILTIN_WITHOUT_DEFAULT_DELEGATES` | 13 | 3 | 0 |
| this RTL | **0** | **0** | 0 |

![PE activity of the systolic array for one K-tile of conv2](docs/img/pe_activity.gif)

*Per-cycle PE-active bitmap dumped by the Verilator harness: the diagonal wavefront of the
weight-stationary systolic array filling, one anti-diagonal per clock (`r + c <= t`).*

> **How this differs from tiny-tpu, Gemmini and NPU-E2E-style projects.** Those designs are verified
> mostly against their authors' own reference model. Here:
> 1. **External oracle.** The RTL is checked against TensorFlow Lite's reference kernels, a runtime engineers already
>    trust. The headline comparison is made directly against TFLite's output, not via my golden model.
> 2. **Cycle counters equal the model.** Hardware perf counters equal the compiler's cycle model exactly for every
>    CONV, MAXPOOL and FC layer, with no tolerance band.
> 3. **Several `.tflite` programs, one bitstream.** Net-M, Net-W and Net-DS (depthwise-separable + residual ADD) run
>    on the same RTL, each loaded over AXI4-Lite after the previous one without a reset. Twenty random-architecture
>    `.tflite` files also run on it.

## Contents
[Architecture](#architecture) ·
[Integer contract](#the-tflite-int8-contract) ·
[Results](#results) ·
[Array variants](#array-variants-a-broadcast-vs-b-systolic) ·
[Implementation](#implementation-ppa) ·
[Stretch](#stretch-results) ·
[Verification](#verification) ·
[Reproduce](#reproduce) ·
[Limitations](#honest-limitations) ·
[References](#references)

## Architecture

```text
AXI4-Lite 32b slave: CTRL(run, soft_reset, irq_en, oneshot) STATUS(busy, done, error) NUM_LAYERS
   MEM_SEL / MEM_ADDR (auto-inc) / MEM_WDATA0..3 / MEM_RDATA0..3 -> WSRAM, PSRAM, DESC, ASRAM A/B (read-back)
   PERF_TOTAL PERF_MAC_ACTIVE PERF_WLOAD_STALL PERF_PPU PERF_POOL IMG_COUNT PERF_LAYER[0..15]

s_axis_img (8b pixel, TUSER=SOF, TLAST=EOL) -> img_loader -> ASRAM bank A word (y*W+x) = {56'h0, pixel}

DESC 16 x 128b -> sequencer: N-tile (8 out ch) x M-chunk (<= 1024 px) x K-tile (ky,kx,cg) x m
                  im2col address generator (zero word for padding), KT_MIN bubbles (weight load, ACC RMW)
ASRAM 2 x 2048 x 64b (HWC8 ping-pong) --8 x u8--> MAC ARRAY 8x8 (rows = input lanes, cols = output channels)
WSRAM 4096 x 64b (8x8 int8 tiles) ---weights--->  B: weight-stationary systolic (delivered) | A: broadcast + adder trees
                                                  | 8 x s20 partial sums / clk
                                    ACC SRAM 1024 x 256b (8 x s32), read-modify-write, clear on first K-tile
                                                  | last K-tile: fused drain, no extra pass
PSRAM 128 x {bias s32, M u31, rs u5} --> PPU 8 lanes, 8 stages: bias add, 33x31 multiply (4 MULT18X18D/lane),
                                         double|single rounding, + zp_out, clamp [act_min,127], + 128 -> ASRAM dst
POOL: lane-wise max of 4 words -> ASRAM dst
RESULT: argmax (lowest index on ties) -> m_axis_res 32b: class, then int8 logits sign-extended, TLAST
Single clock, synchronous reset, global clock enable ce = !(m_axis_res_tvalid && !m_axis_res_tready).
```

| descriptor field (128 b) | bits | meaning |
|---|---|---|
| op | [3:0] | 0 CONV3X3 (stride 1), 1 MAXPOOL2 (2x2/2 VALID), 2 FC |
| pad / relu | [4] / [5] | SAME (pad 1) or VALID / informational |
| src_bank / dst | [6] / [8:7] | A, B / A, B, RESULT |
| round_mode | [9] | 0 = double rounding (CONV), 1 = single rounding (FC) |
| H, W | [23:16], [31:24] | input geometry (FC: 1, 1) |
| Cin, Cout | [43:32], [55:44] | channels (FC: K, N) |
| zp_out, act_min | [63:56], [71:64] | s8 output zero point and clamp floor |
| w_base, p_base | [83:72], [90:84] | WSRAM tile base, PSRAM entry base |
| n_classes | [96:92] | RESULT layer: logits streamed (≤ 16) |

The full hardware/software contract is in [docs/spec.md](docs/spec.md).

## The TFLite INT8 contract

* Every CONV/FC input has zero point −128, so `q − zp = q + 128 = a` is a **uint8**. The datapath
  multiplies u8 activations by s8 weights with no offset term, and SAME padding inserts `a = 0`.
* Per-channel requantization `M = round(2^31 · frexp(s_in·s_w/s_out))`, `rs = −sh ≥ 0`, computed in float64.
* **CONV_2D rounds twice**: `RDPOT(SRDHM(x, M), rs)`. **FULLY_CONNECTED rounds once**: `(x·M + 2^(30+rs)) >> (31+rs)`.
  This was measured, not assumed (`reports/rounding_ablation.md`): single rounding on CONV
  breaks 578 of 20,000 Net-M logits, and double rounding on FC breaks 11.
* Weights are symmetric in [−127, 127]. MAXPOOL input and output quantization are equal, so pooling
  is a max in the uint8 domain. The compiler *refuses* anything outside these assumptions with a clear error.

## Results

| | float (Keras) | int8 TFLite REF | int8 RTL |
|---|---|---|---|
| Net-M (MNIST, 2,000 test images) | 98.75% | 98.75% | **98.75%** |
| Net-W (synthetic wafer, 2,000 test images) | 98.90% | 98.85% | **98.85%** |

Net-M = Conv3x3(1→8, SAME)+ReLU, MaxPool, Conv3x3(8→16)+ReLU, MaxPool, Conv3x3(16→32)+ReLU, MaxPool, FC(288→10).
Net-W = Conv3x3(1→8)+ReLU, MaxPool, Conv3x3(8→16)+ReLU, MaxPool, FC(784→9).

<p><img src="docs/img/confusion_m.png" width="45%"> <img src="docs/img/confusion_w.png" width="45%"></p>

*Confusion matrices computed from the RTL outputs.*

### Cycles per layer (measured = modelled)

![waterfall](docs/img/waterfall.png)

| layer (Net-M) | shape | RTL cycles = model | MAC utilization |
|---|---|---|---|
| CONV 1 (tap-packed) | 28x28x1 → 8 | 1,609 (was 7,097 unpacked) | 54.8% (was 12.4%; 9 taps in 2 words = 9 of 16 lanes) |
| POOL | 28x28x8 | 792 | — |
| CONV 2 | 14x14x8 → 16 | 3,606 | 97.8% |
| POOL | 14x14x16 | 400 | — |
| CONV 3 | 7x7x16 → 32 | 3,680 | 95.9% |
| POOL | 7x7x32 | 152 | — |
| FC | 288 → 10 | 640 | 7.0% (M = 1: weight-load bound) |
| **total** | | **10,879 cycles = 4,596 inferences/s at 50 MHz** (was 16,367) | 73.4% (was 48.8%) |

Net-W: 8,039 cycles per inference (was 13,527). conv1 tap packing (Stretch 1, [design decisions §6](docs/design-decisions.md)):
the image loader writes the 9 padded taps of each conv1 output pixel into 2 ASRAM words, so conv1 runs as a
1x1 layer with Cin = 9 (KT = 2 instead of 9). Measured PERF_LAYER = model: conv1 7,097 → 1,609 cycles. The
loader needs about 2 cycles per output pixel (image load, outside PERF_*). [reports/cycles_per_layer.csv](reports/cycles_per_layer.csv)
and [reports/utilization.md](reports/utilization.md) are regenerated by `make all` (packed).

## Array variants: A (broadcast) vs B (systolic)

Both arrays sit behind the same ports and pass the identical, unchanged regression. **Variant B
(weight-stationary systolic) is the delivered design.** Variant A is kept and regressed on every `make all`.

| variant | cycles Net-M | cycles Net-W | LUT4 | FF | MULT18X18D | DP16KD | Fmax (nextpnr, last report line) | regression |
|---|---|---|---|---|---|---|---|---|
| A: broadcast + pipelined adder trees | 10,771 (v1.1: 16,259) | 7,979 (v1.1: 13,467) | 8,477* | 11,339* | 97 | 49 | 67.6 MHz* (1 seed) | 0 mismatches |
| **B: weight-stationary systolic** | 10,879 (v1.1: 16,367) | 8,039 (v1.1: 13,527) | 8,366 (v1.1: 7,772) | 14,610 (v1.1: 14,492) | 97 | 49 | 70.3 / 53.2 / 68.1 MHz (3 seeds; v1.1: 66.9 / 73.1 / 71.5) | 0 mismatches |

\* A's area and Fmax are from the v1 RTL, before the timing-closure pipeline stage; only its regression (cycles, 0 mismatches) is re-run on every `make all`.

In B, activations flow east and partial sums flow south. Inputs are triangularly skewed and outputs
de-skewed, so each pixel's 8 partial sums emerge together after 16 cycles (A: 4). The shadow-weight swap
travels on a diagonal control chain, so each PE switches tiles exactly when the first activation of the
new tile reaches it. Every register sits on the global clock enable. B costs +12 cycles per
(N-tile, chunk) block, which is +0.7% on Net-M, and about 2.5k FF. On ECP5 the critical path is in the
sequencer for both variants, not in the array, so the systolic array's local wiring does not show up as
higher Fmax here. Details: [reports/ab_table.md](reports/ab_table.md).

## Implementation (PPA)

ECP5 LFE5U-85F-6 (CABGA381), Yosys 0.33 `synth_ecp5` + nextpnr-ecp5 0.6 on `rtl/pnr_wrapper.sv`
(inputs driven by LFSRs, registered outputs XOR-folded). Delivered Variant B, produced by `make pnr`
(`reports/ppa.md`, `reports/pnr/`).

> The two tables and the timing-closure notes in this section are the **v1.4 snapshot** (Net-M / Net-W / Net-DS
> hardware). The current v2.2 numbers from the clean-room `make all` are: P&R 50 MHz met on 3 seeds at
> **53.78 / 53.14 / 56.56 MHz**, P&R utilization TRELLIS_COMB 29,852, FF 20,320, MULT18X18D 131 / 156,
> DP16KD 137 / 208 (`reports/ppa.md`); `synth_ecp5` of `npu_top`: 18,181 LUT4, 20,157 FF, 131 MULT18X18D,
> 137 DP16KD (`reports/synth_util_b.txt`). See also the v2.0–v2.2 sections below.

| resource (npu_top, synth_ecp5) | used | LFE5U-85F |
|---|---|---|
| LUT4 | 10,324 (v1.3: 8,366; v1.4 DW/1x1/ADD: about +1.9k for the add unit and offsets) | 83,640 |
| TRELLIS_FF | 16,345 (v1.3: 14,610) | 83,640 |
| TRELLIS_DPR16X4 | 48 (loader line buffers) | — |
| MULT18X18D | 113 (64 array + 32 PPU + 16 ADD input rescale + 1 descriptor W×CG) | 156 |
| DP16KD | 49 (ACC 15) | 208 |

| nextpnr (v1.4) | seed 1 | seed 2 | seed 3 |
|---|---|---|---|
| **50 MHz gate** (no `--timing-allow-fail`) | **61.0 MHz PASS** | **53.5 MHz PASS** | **54.5 MHz PASS** |
| 75 MHz attempt (`--timing-allow-fail`) | 61.0 MHz (fail) | 53.5 MHz (fail) | 54.5 MHz (fail) |

50 MHz closes on every seed, but with only 7–22% slack in v1.4, and 75 MHz is not met (maximum 61.0 MHz,
median 54.5 MHz). History: v1.3 70.3 / 53.2 / 68.1, v1.2 71.4 / 59.7 / 71.0, v1.1 66.9 / 73.1 / 71.5 MHz. The
ADD unit, the descriptor offsets and the extra ops cost about 10 MHz on the best seed. The weak paths are the image
loader's tap-emission logic and the new offset/op-decode logic in the sequencer. Registering them is the
next timing step.
An `ecppack` bitstream is built from the first passing seed.

**Timing closure (v1 → v1.1).** In v1, seed 3 did not route: the post-placement estimate was 41 MHz and
router1 had not converged after 280k iterations. The critical path was the sequencer `cg` register → im2col
adder → bank-select mux → BRAM read address, 14.8 ns. Four changes fixed it:
1. An issue register between the sequencer and the RAMs, so each bank's ASRAM read address comes straight from flops.
2. A pool read-data register in front of the max compare.
3. The PPU rounding threshold precomputed one stage earlier.
4. A registered core reset.

The cost is +1 cycle per (N-tile, chunk) block and +2 per MAXPOOL layer: Net-M +15 cycles, Net-W +9. The
remaining critical path is the AXI memory-window readback mux (WSRAM output → depth mux → MEM_RDATA mux).
It is not part of the inference datapath.

xc7z020 estimate from yowasp-yosys `synth_xilinx` (synthesis only, not Vivado), v2.2: 14,785 LUT, 10,832 FF,
**131 DSP48E1**, 68.5 BRAM36 ([reports/xc7z020_estimate.md](reports/xc7z020_estimate.md); v1.4 was 8,816 LUT,
113 DSP48E1, 24.5 BRAM36).

## v2.2: MobileNetV3-Small on the same bitstream (Net-MBV3)

**Hard-swish, squeeze-and-excite and 5x5 depthwise, bit-exact with TFLite, as the sixth program on one bitstream.**
* **Model.** `keras.applications.MobileNetV3Small`, alpha 0.75, 96x96 RGB, 4 classes, trained from scratch on
  the synthetic shapes. 108 TFLite ops: CONV_2D 43, HARD_SWISH 19, MUL 18, DEPTHWISE_CONV_2D 11 (8 are 5x5),
  MEAN 10, ADD 6, RESHAPE 1.
* **Accuracy.** float 98.9%, int8 REF 98.9%, RTL 99.0% on the 200-image RTL run (= REF on the same images).
* **New hardware.**
  * 5x5 depthwise with pads 0..2.
  * A pad byte, because TFLite pads with the zero point: HARD_SWISH outputs have zp = −122.
  * Depthwise channel chunks.
  * 32 table slots.
  * MEAN over H × W.
* **New compiler steps.** Table layers for HARD_SWISH and scalar MUL, and a squeeze-and-excite scale step
  (vector-unit multiply with a broadcast C-vector).

| Net-MBV3 gate | result |
|---|---|
| G1 not degenerate (100 test images on BUILTIN_REF) | 100 / 100 distinct logit vectors; every one of the 108 operator outputs takes >= 88 distinct int8 values (`reports/mbv3_health.md`); logit scale 0.217 |
| G2 new ops vs BUILTIN_REF, 1,000 random quantizations each (extreme scales / zero points) | HARD_SWISH (table read out of TFLite) 318,904 elements, MEAN 32,867, broadcast MUL 4,840,669: **0 mismatches** (`reports/mbv3_ops.md`) |
| G2 whole model: golden == BUILTIN_REF | 0 / 4,000 logits (1,000 images); 0 mismatches in 5,400 intermediate tensors (50 images) |
| **G3 RTL == TFLite REF** (200 images, sixth program after Net-M / W / DS / ViT / MBV2, no reset) | **0** / 800 logits; every one of 107 tensors hash-checked on every image (21,400) and read back on 50 images (5,350): 0 mismatches; 691 descriptors' cycle counters == model |
| G3 random DRAM latency / beat gaps / stream back-pressure, 5 seeds x 20 images | identical logits and tensors |

![MobileNetV3 vs MobileNetV2 on the NPU](docs/img/mbv3_vs_mbv2.png)

| performance (Variant B, DRAM latency 20, 8 B/cycle) | MobileNetV2-0.35 | MobileNetV3-Small-0.75 |
|---|---|---|
| MACs / inference | 10.66 M | 8.38 M |
| cycles / inference (measured == model) | 584,508 | **684,990** |
| inferences/s at the slowest P&R seed (53.1 MHz) | 90.9 | **77.6** |
| MAC utilization | 28.5% | 19.1% |
| DRAM traffic / inference | 1.94 MB | 2.50 MB |
| cycles waiting for DMA | 27.5% | 34.5% |

Where MobileNetV3's cycles go:
* **1x1 layers:** 44.3%.
* **Depthwise:** 5x5 21.3% and 3x3 7.6%, both at 1/8 PE efficiency.
* **Squeeze-and-excite:** 9 blocks, **19.9% of the cycles and 18.5% of the DRAM traffic**. MEAN must finish
  before the scale, so each map is read twice.
* **HARD_SWISH as separate table layers:** **6.7% of cycles and 10.3% of traffic**.

So the architecture with fewer MACs is 17% slower on this NPU. A table fused into the PPU output, and an SE
scale fused into the next 1x1 layer's input, are the measured next steps
([design decisions §7f](docs/design-decisions.md), per-layer table [`reports/mbv3_perf.md`](reports/mbv3_perf.md)).

**Area and timing (ECP5 LFE5U-85F, Variant B).** P&R meets **50 MHz on 3 seeds without `--timing-allow-fail`: 53.8 / 53.1 / 56.6 MHz** (v2.1: 54.7 / 54.2 / 54.6). Place-and-route utilization, v2.1 → v2.2: TRELLIS_COMB 29,527 → 29,852, FF 20,290 → 20,320, DP16KD 121 → 137 (32 table slots instead of 16), MULT18X18D 131 → 131. The 5x5 depthwise walk, pad byte, channel-chunk stride and 2-D MEAN cost about 300 LUTs.

## v2.1: MobileNetV2 with DRAM, DMA and double buffering (Net-MBV2)

**A real mobile CNN architecture, with weights and activations in DRAM, is bit-exact with TFLite.**
* **Model.** MobileNetV2 with width 0.35 at 96x96 RGB, using the keras.applications block table:
  * inverted residuals, ReLU6, stride-2 depthwise and SAME padding;
  * global average pool (MEAN) and FC.
* **Data.** 4 classes of synthetic shapes generated in code (circle / square / triangle / none, with random
  colour, size, position and noise). No dataset is downloaded.
* **Graph.** 64 TFLite ops: CONV_2D 35, DEPTHWISE_CONV_2D 17, ADD 10, MEAN 1, FULLY_CONNECTED 1. The
  converter emitted no PAD, RESHAPE or SOFTMAX for this model; the network outputs logits.
* **Size.** 415k parameters. It does not fit on chip, so v2.1 adds:
  * an AXI4 DRAM port and an RTL DMA engine (in-order 4-entry command queue, 256-beat bursts);
  * row-band / weight-chunk tiling in the compiler;
  * double buffering, with the hazards encoded as "start when ≤ n DMA commands are outstanding".
* **Accuracy.** float 96.6%, int8 TFLite REF 96.1%, RTL 96.1%.
* **Same bitstream.** It runs as the **fifth program**, after Net-M, Net-W, Net-DS and Net-ViT, without a
  reset.

| Net-MBV2 gate | result |
|---|---|
| G1: golden model == BUILTIN_REF | 0 / 4,000 logits; 0 mismatches in 3,200 intermediate tensors (50 images); every op class's rounding measured (`reports/mbv2_rounding.md`) |
| G1: **RTL == TFLite REF** (1,000 images, compared directly) | **0** logit / **0** class mismatches |
| G1: every layer's output tensor (all 64, every image, 64-bit position-keyed hash; byte read-back on 50 images) | **0** mismatches (64,000 hashed + 3,200 read back tensors) |
| G1: per-layer cycle counters vs model (598 descriptors, 441 of them DMA) | **0 cycles off** |
| G2: 5 seeds of random DRAM latency (+0..40 per burst), random beat gaps and random stream back-pressure | identical logits and tensors (5 x 60 images, 19,200 tensors) |
| G3: two random MobileNetV2 variants (width 0.75 / 0.25, input 64 / 48, different depth, expansion and stride pattern), compiled automatically | RTL == TFLite REF on 200 images each, cycles == model |
| cycle model in other DRAM configurations (no prefetch; latency 100 at 4 B/cycle) | 0 cycles off on all 405 / 598 descriptors |
| Variant A (broadcast array), 50 images | bit-exact, 570,068 cycles == model |

![MobileNetV2 roofline](docs/img/mbv2_roofline.png)

| performance (Variant B, DRAM latency 20 cycles, 8 B/cycle) | value |
|---|---|
| cycles / inference (measured == model) | **584,508** |
| inferences/s at the slowest P&R seed's Fmax (54.2 MHz) | **92.8** |
| MAC utilization (10.66 M MACs) | 28.5% of 64 MAC/cycle |
| DRAM traffic / inference | 1.40 MB read (0.67 MB weights + parameters), 0.54 MB written |
| cycles waiting for DMA | 27.5% |
| **double buffering off → on** | 668,879 → **584,508 cycles (1.14x)** |
| bandwidth 8 → 4 → 2 B/cycle | 584,508 → 775,471 → 1,209,359 cycles |
| DRAM latency 20 → 100 cycles | 584,508 → 663,917 cycles |

| layer kind | layers | share of cycles | MAC utilization |
|---|---|---|---|
| depthwise 3x3 (diagonal tiles on the systolic array) | 17 | **46.5%** | 9.1% |
| 1x1 expand / project / head | 34 | 41.0% | 52.7% |
| stem 3x3 / 2 (3 input channels) | 1 | 7.3% | 36.4% |
| ADD / MEAN / FC | 12 | 5.2% | — |

**Reading the roofline.**
* Every activation goes through DRAM, so the 1x1 layers sit at 5–15 MAC per DRAM byte, around the ridge
  point (64 MAC / 8 B = 8).
* Depthwise is far below both roofs: it is limited by the array mapping (8 of 64 PEs), not by bandwidth.
* So the two optimizations worth doing next are clear: a dedicated depthwise datapath (§7c estimate:
  about −40% cycles) and keeping the small late tensors on chip.

Per-layer table: [`reports/mbv2_perf.md`](reports/mbv2_perf.md). Design trade-offs (tiling, double
buffering, DRAM bandwidth): [design decisions §7e](docs/design-decisions.md). Descriptor fields and DMA
timing: [spec §3b](docs/spec.md).

**Area and timing (ECP5 LFE5U-85F, Variant B).** P&R meets **50 MHz on 3 seeds without `--timing-allow-fail`: 54.7 / 54.2 / 54.6 MHz** (v2.0: 56.0 / 51.9 / 54.4). Place-and-route utilization, v2.0 → v2.1: TRELLIS_COMB 28,556 → 29,527, FF 19,931 → 20,290, DP16KD 112 → 121 (DESC 128 → 1,024 x 256 b, per-layer cycle RAM 1,024), MULT18X18D 131 → 131. The DMA engine alone synthesizes to 301 LUT4 + 61 CCU2C, 258 FF and 30 TRELLIS_DPR16X4 (command queue and write read-ahead queue).

## v2.0: a tiny Vision Transformer on the same bitstream (Net-ViT)

**The same bitstream runs CNNs and a Transformer, and every logit equals the TFLite reference.** Net-ViT: 7x7
patches → 16 tokens, dim 48, 2 encoder blocks, 2 heads, MLP ratio 2, GELU, global average pooling. LayerNorm is
written with `d*d`, so the int8 graph has no float ops. The graph has 84 TFLite ops: FC 13, MUL 13, ADD 11, MEAN 11,
RESHAPE 9, TRANSPOSE 8, SUB 5, RSQRT 5, BATCH_MATMUL 4, SOFTMAX 2, GELU 2, CONV_2D 1. Accuracy: float 97.40%, int8
TFLite REF 97.35%, RTL 97.35%. It runs as the **fourth program**, loaded over AXI after Net-M, Net-W and Net-DS
without a reset.

| Net-ViT gate | result |
|---|---|
| golden model (`golden/int_ref.py`) == BUILTIN_REF | **0 / 20,000** logits, **0 / 2,476,500** elements of 4,200 intermediate tensors (50 images) |
| op arithmetic measured op-locally + on one-op models with random inputs (`reports/vit_rounding.md`) | every op class exact: FC single rounding, all others double |
| tiled executor of the emitted binary images == int_ref | 0 / 20,000 logits, 0 / 2,476,000 elements (4,150 tensors) |
| **RTL == int_ref == TFLite REF** (2,000 images, compared directly with REF in `scripts/summary.py`) | **0** logit / **0** class mismatches |
| intermediate tensors read back over AXI (50 images x 66 tensors) | **0** mismatches |
| per-layer cycle counters vs model (79 layers) | **0 cycles off** |
| random one-shot tests of each new layer type (LUT, ADD, SUB, MUL, MEAN, SOFTMAX, BATCH_MATMUL, strided FC; 40 each) | 0 data / 0 cycle failures |
| cocotb: VPU ADD/SUB/MUL (342k tuples incl. every Net-ViT parameter set), 14 LUT tables, softmax reciprocal (10,461 sums) | 0 mismatches |
| Net-M / Net-W / Net-DS / wide Net-M cycles | unchanged: 10,879 / 8,039 / 12,111 / 27,846 |

How it maps ([design decisions §7d](docs/design-decisions.md), [spec §3a](docs/spec.md)):
* **Lookup tables read out of TFLite.** GELU and RSQRT are float math inside TFLite. Their 256-entry int8 tables
  are **read out of the interpreter**: each op is cut out of the real flatbuffer as a one-op model and run on all
  256 inputs, so no float math is reimplemented. Integer kernels (softmax in gemmlowp fixed point, MEAN, MUL,
  SUB, BATCH_MATMUL) are reimplemented, and their rounding was measured.
* **Layout instead of data movement.** RESHAPE and TRANSPOSE become index maps in the compiler, with no
  descriptors. FC per token is the existing 1x1 layer with a row stride; its input zero point is folded into
  the bias.
* **BATCH_MATMUL on the systolic array.** A new `WCOPY` layer copies K (8x8 transposed) or V into weight tiles.
  The zero points are corrected exactly: constant −zp tiles make the array compute the row-sum term, and WCOPY
  writes per-column biases for the column-sum term.
* **Softmax, LayerNorm, GELU and residuals** run on an 8-lane vector unit next to the array. It has LUTs, the ADD
  unit extended to SUB/MUL with broadcast, MEAN reductions through the PPU, and softmax: max pass, EXP-table sum
  pass, a pipelined Newton–Raphson reciprocal, and an output pass.

![ViT vs CNN cycles and utilization](docs/img/vit_vs_cnn.png)

| Net-ViT (Variant B) | cycles = model | share |
|---|---|---|
| FC + patch embedding on the array (13 + 1 layers) | 13,430 | 49% |
| attention: WCOPY + Q·Kᵀ / A·V on the array (8 + 8) | 3,756 | 14% |
| softmax on the VPU (2) | 3,360 | 12% |
| LayerNorm / residual / GELU / scale on the VPU (47) | 7,079 | 26% |
| **total** | **27,625** (1,810 inferences/s at 50 MHz) | |

Array utilization: per-token FC 73.6%, patch embedding 65.5%. One Q·Kᵀ head (16x24x16) uses **35.6%** of
64 x cycles: half of its K-tiles are zero-point correction tiles. Including its WCOPY layer the figure is 21%.
The softmax output pass runs one lane per cycle, because eight exact 32x32 high multiplies would not fit in the
DSPs. It is the largest single VPU item.

**Area and timing (ECP5 LFE5U-85F, Variant B).**
* Synthesis: LUT4 10,324 → 17,312, FF 16,345 → 19,748, MULT18X18D 113 → 131, DP16KD 49 → 112.
* The vector-unit core alone: 3,914 LUT4, 2,333 FF, 9 MULT18X18D, 32 DP16KD.
* The rest of the growth is the larger WSRAM, PSRAM and DESC memories, the SUB/MUL lanes and the new
  sequencer states.
* P&R meets **50 MHz on 3 seeds (56.0 / 51.9 / 54.4 MHz)**. This needed a 4-stage pipelined SRDHM in the
  softmax reciprocal; the first version reached 20.5 MHz (`docs/bug_log.md` V4).

## v1.4: depthwise-separable + residual ADD (Net-DS)

Net-DS = Conv3x3(1→16)+ReLU, MaxPool, **DepthwiseConv3x3(16)**+ReLU, **Conv1x1(16→16)**,
**ADD**(pool output, 1x1 output)+ReLU, MaxPool, FC(784→10). It is trained on MNIST like Net-M (float 97.95%,
int8 TFLite REF 98.10%, RTL 98.10%). It runs as the **third program on the same bitstream**, loaded over AXI after
Net-M and Net-W without a reset.

* int_ref == BUILTIN_REF: 0 / 20,000 logits and 0 / 1,294,100 intermediate tensor elements (50 images).
* RTL == REF: 0 / 20,000 logits, with 300 intermediate layers read back over AXI and 0 mismatches.
* 400 random single-layer tests (CONV/DW/1x1/ADD/POOL/FC with base offsets) and 102,400 cocotb ADD-unit tuples: 0 mismatches.

| Net-DS layer (Variant B) | RTL cycles = model | useful MACs | MAC utilization |
|---|---|---|---|
| CONV 3x3 1→16 (tap-packed) | 3,214 | 112,896 | 54.9% |
| MAXPOOL | 1,576 | — | — |
| **DEPTHWISE 3x3, 16 ch** | **3,606** | 28,224 | **12.2%** (bound 1/8 = 12.5%) |
| CONV 1x1 16→16 | 862 | 50,176 | 91.0% |
| ADD 14x14x16 | 821 (= 4 + 16 + 2·392 + 17) | — | — |
| MAXPOOL | 400 | — | — |
| FC 784→10 | 1,632 | 7,840 | 7.5% |
| **total** | **12,111** (4,128 inferences/s at 50 MHz) | | |

**Design choices** ([design decisions §7c](docs/design-decisions.md)):
* **Depthwise.** It reuses the systolic array with diagonal weight tiles, so 8 of 64 PEs do useful work. A dedicated
  8-lane depthwise datapath would make the layer about 8x faster (~450 cycles) for 72 more multipliers. That does not
  pay off at this network size.
* **ADD.** It follows the TFLite reference exactly: left_shift = 20, two input multipliers, one output multiplier,
  double rounding. The rounding was measured: 0 mismatches over all 65,536 int8 pairs of 12 random ADD models.
  Because `v << 20` has 20 zero LSBs, each input rescale needs only a 10x31 multiply (2 MULT18X18D per lane).
* **Residual buffering.** The residual uses descriptor base-address offsets instead of a third ASRAM bank.

## Stretch results

| stretch | result |
|---|---|
| **Third program on the same RTL**: wider Net-M (16-32-32) | int_ref == TFLite REF 0 / 20,000. **RTL == REF 0 / 20,000** logits on 2,000 images, perf == model, 60 read-backs OK. Accuracy **98.90%** vs 98.75% for Net-M, at **27,846** vs 10,879 cycles per inference with conv1 tap packing (v1.1 unpacked: 38,822 vs 16,367). WSRAM 2,448 of 4,096 words. Same bitstream, reprogrammed over AXI |
| **Formal** (SymbiYosys from the yosys-0.33 tag) | AXI4-Lite slave rules proven with `abc pdr` plus BMC depth 24 (`smtbmc z3`). `m_axis_res` stability and TLAST position proven with `abc pdr` (n_classes ≤ 5). Mutants are caught. The sequencer address-range property (source/dest/WSRAM/PSRAM/ACC/DESC addresses in range for any legal descriptor with H,W ≤ 5, Cin/Cout ≤ 12) is **bounded only**: `abc pdr` reached frame 40 (42 min) with no counterexample but did not converge (a flattened retry reached frame 27 in 15 min). The argmax rule (beat 0 = lowest index among the maximal logits) is proven with `abc pdr` for n_classes ≤ 3; the tie mutant (`>=`) is caught; the full n ≤ 16 run did not converge in 25 min ([formal/README.md](formal/README.md)) |
| **Weight-SRAM bit flips** loaded over AXI (Net-M, 100 trials x 200 images, 32 weight bytes flipped per trial) | sign bit (bit 7): mean −0.71 pts, worst −22.0 pts, 49/100 trials degraded. LSB (bit 0): 0 / 100 trials degraded. This is the argument for parity or SEC-DED on WSRAM ([reports/fault_injection.md](reports/fault_injection.md)) |
| **conv1 tap packing** | **done**. Loader packs the 9 taps per conv1 output pixel into 2 words (descriptor 0 bit 10); conv1 7,097 → **1,609** cycles (model 1,609, measured PERF_LAYER equal), Net-M 16,367 → **10,879**, Net-W 13,527 → **8,039**. 0 mismatches vs int_ref and TFLite REF. 40 packed one-shot layers + 73 streamed packed frames (H, W 1..16, W = 64, VALID/SAME, TVALID gaps, SOF/TLAST errors) |
| **COLS sweep** {4, 8, 16} output-channel lanes (Variant B) | **done**, see [Design-space sweep](#design-space-sweep-cols) below |
| **hls4ml 1.3.1** (separate venv, `make hls4ml`) | C++ emulation of the same-recipe float Net-M with ap_fixed<16,6>, io_stream: **98.50%** top-1 (Keras float 98.75%, TFLite REF int8 98.75%), **99.55%** top-1 agreement with both. Not bit-exact by design (power-of-two fixed point vs per-channel float scales); the output layer saturates at ±32. Vitis HLS project (for a Vivado host) in `scripts/vitis_hls/netm_hls4ml/` — **NOT RUN** ([reports/hls4ml_agreement.md](reports/hls4ml_agreement.md)) |

## Design-space sweep (COLS)

`COLS` (output-channel lanes of the MAC array = PPU lanes = N-tile width) is a parameter:
`-DNPU_COLS=4|8|16` for the RTL, `NPU_COLS` for the compiler, tiled executor and cycle model,
`make -f mk/rtl.mk VARIANT=B COLS=16 ...` for the simulator. ROWS stays 8, so the HWC8 layout is
unchanged; COLS = 8 is the delivered build (same behaviour and cycles). Each COLS passed the full
functional regression (280 + 9 one-shot layers, Net-M and Net-W on 2,000 images each with random
back-pressure, 50-image read-backs, RTL logits compared directly with TFLite REF: 0 mismatches,
PERF == cycle model for every layer) and ECP5 P&R at 50 MHz. `make sweep` regenerates the table and
figure from the results (`make sweep-run` re-measures).

<!-- COLS_TABLE -->

| COLS | MAC/cycle | Net-M cycles | Net-W cycles | LUT4 | FF | MULT18X18D | DP16KD | Fmax per seed (MHz) | median Fmax | Net-M inf/s @50 MHz | Net-M inf/s @median Fmax | regression |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 4 | 32 | 20,012 | 14,024 | 6,510 | 8,933 | 49 | 34 | s1: 65.83, s2: 66.17, s3: 64.84 | 65.8 | 2,499 | 3,290 | PASS |
| 8 | 64 | 10,879 | 8,039 | 8,153 | 14,797 | 97 | 49 | s1: 70.27, s2: 53.21, s3: 68.08 | 68.1 | 4,596 | 6,258 | PASS |
| 16 | 128 | 6,962 | 5,448 | 23,081 | 28,238 | 129 | 79 | s1: 61.38, s2: 56.62, s3: 54.62 | 56.6 | 7,182 | 8,133 | PASS |

![COLS sweep](docs/img/cols_sweep.png)

What the numbers say (details in [docs/design-decisions.md §7b](docs/design-decisions.md)):
* CONV layers sit on the roofline ridge for every COLS: each issue reads one 8-byte word and does
  8 x COLS MACs, so array peak and the 8 B/cycle ASRAM port are balanced. COLS 16 gives Net-M
  **1.56x** over COLS 8 (not 2x): conv1 (Cout = 8) and the pools do not scale, and Variant B's
  latency grows (ARRAY_LAT = 8 + COLS).
* FC is weight-load bound (8 cycles per K-tile for one pixel) at 3.0 / 4.5 / 8.7 MAC/cycle (COLS 4 / 8 / 16, peaks 32 / 64 / 128).
* COLS 16 needs 193 MULT18X18D with every multiplier in a DSP; the LFE5U-85F has 156. Array columns
  8..15 therefore multiply in LUTs (129 DSP), which nearly triples LUT4 against COLS 8.
* All 9 P&R runs meet 50 MHz. At the median Fmax, COLS 16 is only **1.30x** COLS 8 in Net-M inferences/s
  (8,133 vs 6,258) for 2.8x the LUT4: its Fmax drops (median 56.6 vs 68.1 MHz; seed 1's critical path is the
  combinational result-stream clock enable, which fans out to 28k FFs). COLS 4 is 0.53x for 0.80x the LUT4.

## Verification

| level | what | result |
|---|---|---|
| golden model | `golden/int_ref.py` vs TFLite `BUILTIN_REF`: all 4,000 test images and every intermediate tensor on 50 images per program | 0 / 38,000 logits, 0 / 1,269,750 tensor elements |
| compiler | tiled NumPy executor of the *emitted binary images* vs int_ref, all test images | 0 mismatches |
| PPU (cocotb, Icarus) | 131,072 random tuples incl. 32,709 exact .5 ties, saturation on both sides | 0 mismatches |
| array / GEMM (cocotb) | extremes {0,255}×{−127,127}; 20 GEMM shapes M,N,K ∈ [1,96] incl. non-multiples of 8, ce stalls | 0 mismatches |
| single layers via the real sequencer | 240 random shapes (H,W 1..16, Cin/Cout 1..32, pad 0/1, CONV/POOL/FC, rs up to 31, bias up to 2^24, garbage in pad lanes) + 9 layers > 1,024 px | 0 data, 0 cycle mismatches |
| full programs (Verilator) | 2 × 2,000 images back to back, seeded random TVALID gaps and TREADY stalls, Net-W loaded without reset | 0 mismatches, every 100th image's PERF_LAYER == model |
| model zoo | 20 random `.tflite` architectures (VALID, odd pools, C % 8 ≠ 0, FC→FC, large rs and biases), 200 images each | RTL == REF, 0 mismatches |
| sensitivity | PPU tie mutant → 77 failures; KT_MIN 8→7 → 41 data / 62 perf failures; wavefront-swap mutant → array_b/gemm_b fail | mutants caught |
| hygiene | `verilator --lint-only -Wall`, `yosys check -assert`, 0 latches, Verilator line coverage | clean, 99.33% of `rtl/` lines (Variant B, 1,186 / 1,194; `reports/coverage_b/summary.txt`) |

Bugs that the checks caught during development are listed in [docs/bug_log.md](docs/bug_log.md).

## Reproduce

```bash
make venv          # .venv with pinned tensorflow-cpu 2.22.0, keras 3.16.0, numpy 2.5.5, scikit-learn 1.9.1,
                   # matplotlib 3.11.2, cocotb 2.1.0, cocotb-test, imageio, yowasp-yosys 0.71.*
make all           # data -> golden gate -> compile -> unit -> sim (B, zoo) -> A regression -> lint/synth/coverage -> formal -> P&R -> xilinx estimate -> docs
cat reports/summary.json   # 68 gates, "all_pass": true
```

`make all` exits non-zero if any gate fails. `./run_all.sh` runs the same two commands. A quicker subset without
P&R is `make data golden compile lint-ok synth sim-oneshot` (this subset was used to check the published tree).

**Tool versions** (recorded by the clean-room run in [reports/versions.txt](reports/versions.txt); `make venv`
installs only the Python packages, the rest must be on `PATH`):

| tool | version |
|---|---|
| Python (`python3` used to create `.venv`) | 3.13.18 |
| tensorflow-cpu / keras / numpy / scikit-learn / matplotlib / cocotb | 2.22.0 / 3.16.0 / 2.5.5 / 1.9.1 / 3.11.2 / 2.1.0 (pinned in the `Makefile`) |
| Yosys (`synth_ecp5`, lint/synth gates) | 0.33 (git sha1 2584903a060) |
| yowasp-yosys (xc7z020 `synth_xilinx` estimate) | 0.71 |
| Icarus Verilog (cocotb unit tests) | 12.0 |
| Verilator (simulation, lint, coverage) | 5.020 |
| nextpnr-ecp5 + ecppack (Project Trellis) | 0.6 |
| Z3 (formal, `smtbmc`) | 4.8.12 |
| SymbiYosys | built from the `yosys-0.33` tag by `make formal`, or set `SBY=/path/to/sby` |
| g++ / npm | 13.3.0 / 10.9.9 |

**Network access.** `make venv` downloads from PyPI; `make data` fetches the npm package `mnist@1.1.0` (MIT
wrapper around MNIST; the digits are not committed); `make formal` clones SymbiYosys from GitHub only if
`SBY` does not point at an existing install. Nothing else is downloaded.

**Run time.** The v2.2 clean room took about 2.6 h of step time on a 4-CPU machine (P&R alone about 79 min,
RTL simulation about 44 min; per-step times in [reports/make_all_cleanroom_steps.txt](reports/make_all_cleanroom_steps.txt)).

The trained `.tflite` files are committed, so no step depends on retraining (`make train` re-trains Net-M,
Net-W, Net-DS and Net-ViT on CPU; the MobileNet models are trained by `models/train_mbv2.py` / `train_mbv3.py`).
`VARIANT=A make all` rebuilds the broadcast array instead.

**Not run here (no Vivado in this container).** These scripts are for a later run on a machine with
Vivado 2024.1 and have never been executed: `scripts/vivado/impl_xc7z020.tcl` (xc7z020clg400-1 OOC impl at 100/150 MHz),
`scripts/vivado/bd_zynq.tcl` and `sw/npu_driver.c`. The xc7z020 numbers in this repo come from yowasp-yosys `synth_xilinx` only.

## Honest limitations

* **No hardware run.** The design has **never been run on a physical FPGA board**. All functional and cycle
  results are from RTL simulation; Fmax and area are from Yosys / nextpnr reports (an `ecppack` bitstream is
  built but has not been loaded on a device). The Vivado / Vitis HLS scripts (`scripts/vivado/`,
  `scripts/vitis_hls/`) and `sw/npu_driver.c` are **not executed yet**.

The next five bullets describe the v1.x on-chip CNN path (Net-M / Net-W / Net-DS); the v2.0–v2.2 sections above
list what the ViT and DRAM / MobileNet paths add.

* **The contract is validated on the shapes exercised.** Two trained nets plus 20 random architectures
  run through the RTL. All MAC-layer inputs have zero point −128, i.e. every CONV/hidden FC is followed by
  ReLU; the compiler refuses other models rather than guessing. Observed shifts are rs 7–15 in real
  models; larger rs (up to 31) is covered only by the random single-layer tests against int_ref.
  The float32 vs float64 scale ablation shows no difference on these models, so that detail is untested.
* **Op set**: CONV 3x3 and 1x1 (stride 1), DEPTHWISE_CONV_2D 3x3 (depth multiplier 1, stride 1), ADD (same
  shapes, no broadcast), MAXPOOL 2x2, FC. Batch 1, ≤ 16 layers, RESULT ≤ 16 classes, and FC must not be the first layer.
  Stride 2, average pooling and broadcasting ADD are not supported. Depthwise reuses the systolic array with diagonal weight tiles,
  so it runs at ≤ 1/8 utilization (12.2% measured on Net-DS).
* **Utilization**: conv1 (Cin = 1) uses 1/8 of the lanes and FC layers are weight-load bound (M = 1). Overall MAC
  utilization is about 49% on Net-M. Tap packing and batching are the known fixes, not implemented.
* **Wafer data is synthetic** (procedural, imitating WM-811K failure classes), not real fab data. The
  pixels take only 3 values. The model zoo uses full-range random images to cover the rest.
* **Clock-enable stalls happen at result back-pressure only.** They are exercised mid-image only in the
  unit tests and at program level while results drain. `SOFT_RESET` during a result packet drops the packet.
* P&R numbers are for the ECP5 wrapper with LFSR-driven inputs, not a board design. No power numbers.
* **v2.1 (MobileNetV2).**
  * *Model and data.* The data is synthetic (generated shapes). The two G3 variants were trained for one
    short epoch: they are at chance accuracy, and only bit-exactness and automatic compilation are claimed
    for them.
  * *DRAM.* The DRAM is a simulation model in the Verilator harness: fixed or random latency, one 64-bit
    port. It is not a DDR controller. The DMA engine has one burst outstanding, and every activation tensor
    goes through DRAM.
  * *Cycle model.* It is exact only for a fixed DRAM latency and bandwidth. With random latency only the
    data is checked.
  * *Unsupported.* The MobileNetV2 path does not support SOFTMAX as a graph op (the model outputs logits),
    AVERAGE_POOL_2D (the converter emitted MEAN), or explicit PAD.

## Repository map

`golden/` int_ref, TFLite self-check, ablation, model zoo, wafer generator · `compiler/` parser, emitters,
cycle model, tiled executor · `rtl/` SystemVerilog · `tb/cocotb`, `tb/verilator` testbenches ·
`models/` training + committed `.tflite` · `reports/` every number · `docs/` spec, design decisions,
bug log, walkthrough (zh-TW), figures · `scripts/` P&R, figures, summary, Vivado (NOT RUN).

## References

* H. T. Kung, "Why systolic architectures?", IEEE Computer, 1982.
* B. Jacob et al., "Quantization and Training of Neural Networks for Efficient Integer-Arithmetic-Only Inference", CVPR 2018.
* gemmlowp (Google): `SaturatingRoundingDoublingHighMul`, `RoundingDivideByPOT`.
* TensorFlow Lite reference kernels (`tensorflow/lite/kernels/internal/reference/`), TF 2.22.0.
* NVIDIA NVDLA open-source hardware; H. Genc et al., "Gemmini", DAC 2021; Arm Ethos-U Vela compiler (per-layer cycle waterfall idea).
* Y. Umuroglu et al., "FINN", FPGA 2017; FastML hls4ml.
* Y. LeCun, C. Cortes, C. J. C. Burges, the MNIST database (here via the MIT-licensed npm package `mnist@1.1.0`).
* M.-J. Wu, J.-S. R. Jang, J.-L. Chen, "Wafer Map Failure Pattern Recognition and Similarity Ranking for Large-Scale Data Sets" (WM-811K), IEEE TSM 2015 — inspiration for the synthetic classes only.

Acknowledgements: tiny-tpu, Gemmini and NVDLA were read as prior art. No third-party RTL is included.

License: MIT (see [LICENSE](LICENSE)). Third-party files (the hls4ml-generated Vitis HLS project under
`scripts/vitis_hls/`, Apache-2.0) and external data are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
