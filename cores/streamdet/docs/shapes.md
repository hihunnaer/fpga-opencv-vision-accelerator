# Stretch 5: 320x240 input, geometric shapes, IoU-based mAP

Results: [reports/shapes.md](../reports/shapes.md). Commands: `make data-shapes`, `make train-shapes`,
`make export-shapes`, `make eval-shapes`, `make map-mnist`, `make gen-shapes`, `make test-shapes`,
`make syn-shapes`, `make demo-shapes` (`make shapes` = gen + test + syn + demo). None of them is part of
`make all`; the original flow, its tops (`rtl/generated/F*`) and its reports are unchanged.

## 1. What changes and what does not

| | original | stretch 5 |
|---|---|---|
| input | 128x128 (MAX_W = 128) | **320x240** (MAX_W = 320, H = 240 within the existing ≤ 512 limit) |
| classes | 10 MNIST digits | **10 geometric shapes** (§2) |
| network | 1→8→16→32→32→12, int4 weights, u8 activations | **identical topology and arithmetic**; only the weights / requant parameters differ |
| head | 10 class logits + w + h (12 int16) | identical: 10 shape classes fill the 10 class channels, so `sd_peak`, the packet and `mon_head` are unchanged |
| grid | 16x16 cells | 40x30 cells (cell_x ≤ 39, cell_y ≤ 29: fit the 6-bit fields; 320x512 → 40x64 is the maximum) |
| packet / CSR / ports / protocol | contract §4, §6, §7 | unchanged (CSR reset size is still 128x128; software writes 320/240 while idle) |
| RTL | `rtl/generated/F4` | `rtl/generated/F4_320` = `gen_rtl.py --model model/shapes_int.npz --F 4 --max-w 320` — the same modules, wider line buffers |

Keeping 10 classes was a deliberate choice: the class field has room for 16, but a different class count would
change the head width (12 int16 channels), `sd_peak`'s argmax tree, `mon_head` and the verification
harness; with 10 shape classes the stretch exercises only what it is about (width, data, metric).

## 2. Data: procedural shape scenes (`python/streamdet/shapes.py`)

No downloads. Classes: 0 disk, 1 ring, 2 square, 3 frame (hollow square), 4 triangle, 5 plus, 6 xcross,
7 diamond, 8 star (5-point), 9 ellipse. Each shape is a polygon / ellipse mask drawn on a 4x super-sampled
canvas and area-downsampled (anti-aliased alpha). Radius r ~ U[7, 20] px → boxes ~12–41 px (L4's receptive
field is 38 px). Orientation: square / frame / plus ±15°, xcross / diamond 45° ± 15° (so square vs diamond and
plus vs xcross differ by ≥ 15°), triangle / star / ellipse any angle; ring / frame wall 25–50 % of r, diamond
aspect 0.65–1, ellipse aspect 1.8–2.8, cross bar width 36–56 % of r.

Shapes are brighter than their surroundings (additive contrast U[60,180] with a ±25 % intensity ramp across
the object) — the same polarity choice as the MNIST scenes. Background: `data.background` (smooth noise,
gradients, line / arc / stroke clutter) plus clutter and soft Gaussian blobs (both polarities, not a class)
in proportion to the area, then blur σ U[0,1] and noise σ U[2,8]. GT box = tight bbox of alpha ≥ 0.5;
bboxes (grown by 2 px) never overlap and centres are ≥ 24 px apart, so no two objects fall into
3x3-neighbouring cells (the class-agnostic NMS of contract §3 cannot merge two GT objects).

| set | scenes | size | objects / scene | use |
|---|---|---|---|---|
| `shapes_train` | 12,000 | **160x120** | 1–4 | training |
| `shapes_val` | 500 | 320x240 | 3–12 | THRESH selection only |
| `shapes_test` | 1,000 | 320x240 | 3–12 | all quality numbers |
| `shapes_hw` | 48 (= first test scenes) | 320x240 | | RTL regression / demo |

**Training at 160x120, testing at 320x240.** The network is fully convolutional, so the same weights run
at any size; training on quarter-size scenes with the same object scale and density makes each SGD step
~4x cheaper, which is what kept CPU training inside the time budget (§3). The only train/test difference
is that a 320x240 image has relatively fewer border cells; the quality numbers are measured at 320x240.

## 3. Model and training

`train.py --data-prefix shapes_` (grid size follows the image size), same QAT recipe as the MNIST model
(docs/ml_notes.md §2): float → fake-quant weights + activations → frozen scales with integer biases; int4
weights, uint8 activations, round-half-up everywhere. Schedule: 12,000 scenes, 16 epochs (3 float, 10 QAT,
3 exact), batch 32, AdamW lr 2e-3 with warm-up and cosine decay; CPU only (4 vCPU): **447 s** of training
(22–30 s per epoch). Two earlier runs are kept only as logs in build/shapes/: a 9,000 x 8-epoch run stopped
after its first epoch (332 s per epoch while a concurrent clean-room `make all` ran two nextpnr jobs on the same
4 vCPUs, which would have broken the ~30 min budget) and a 7,000 x 6-epoch run (283 s, test VOC mAP@0.5 0.830 /
COCO mAP 0.325, superseded by the 16-epoch model: 0.902 / 0.375). Export: `export.py --data-prefix shapes_` (THRESH = middle of the F1
plateau on `shapes_val`, never the test set).

**v2.2 (committed model):** the same recipe with the 14-channel head (10 logits + w + h + centre offset dx, dy;
offset L1 loss weight 1.0), `make train-shapes export-shapes` with 2 torch threads: 1,714 s on a shared machine,
THRESH −148 (val F1 0.988). Test: centre F1 0.9880 (12-channel model 0.9875), VOC mAP@0.5 0.980 (0.902),
COCO mAP@[.5:.95] 0.706 (0.375) at THRESH; reports/shapes.md §3.

## 4. Metric: IoU-based mAP (`metrics.map_iou`, `python -m streamdet.eval_map`)

Detections are decoded exactly as the packet reports them: box = decoded centre ± (w/2, h/2), centre =
`golden.det_centre` = (8c + dx, 8r + dy) with the v2.2 offset head (the committed shapes model), the cell
centre (8c+4, 8r+4) for a 12-channel model (v1.4–v2.1); GT = continuous object box (x0, y0, x1+1, y1+1).

* **VOC mAP@0.5**: all-point interpolated AP per class, VOC matching (detections by score; a detection whose
  best-IoU GT is already taken is a FP), mean over the 10 classes (this is the pre-existing `metrics.map50`,
  so the number for the MNIST model reproduces reports/detection_quality.md exactly).
* **COCO AP50, AP75, mAP@[.5:.95]**: pycocotools semantics — per image and class at most 100 detections by
  score; each takes the *unmatched* GT with the highest IoU ≥ t; per class all detections sorted by score
  (stable), precision envelope sampled at 101 recall points; mean over classes and over
  t = 0.50, 0.55, …, 0.95. No area ranges, no crowd boxes. pycocotools is not installed, so `eval_map`
  checks `map_iou` at start-up against an independent loop-by-loop re-implementation of pycocotools'
  `evaluateImg` / `accumulate` on random data with score ties (must agree exactly, else it aborts).
* Two operating points: **score > THRESH** (what the hardware emits) and **all local maxima** (the usual
  way AP is reported: no threshold, the full precision/recall curve).
* **Oracle bound.** `eval_map` reports, per IoU threshold, the fraction of GT boxes a *perfect* detector
  (correct class, exact w/h) could still match when its centre is restricted to what the packet can express:
  packet v1 / 12-channel head = the GT's cell centre (up to ±4 px per axis away; a 4 px shift of a 14 px box
  alone gives IoU ≈ 0.4; mean over IoU 0.5:0.95 = 0.490 on the shapes test set), packet v2 = cell + 3-bit
  offset code (1-px resolution; mean 0.944). It is an upper bound on recall and AP of the format; it is why
  the 12-channel models had mAP@[.5:.95] far below AP50, and why the v2.2 offset head roughly doubles it.

## 5. RTL at MAX_W = 320

`gen_rtl.py --max-w 320` already parameterised every width-dependent memory (`MAX_W >> k` per layer); the FIFO
depths are sized at the minimum width (docs/fifo_sizing.md) and do not change. Grid 40 → `sd_peak` MAX_WG = 40,
det-out FIFO 32 (≥ one grid row of detections: ⌈40/2⌉ + 1). The first run at 320 found the only width-related
RTL defect (docs/bug_log.md S5-1): `sd_peak`'s 2-row memory had depth 2·MAX_WG but is addressed
{row parity, clog2(MAX_WG)-bit column}, which is only equivalent for a power-of-two MAX_WG. Fixed by rounding
the depth to a power of two; identical memory for every earlier top.

Line buffers grow linearly with MAX_W (3 row slots per 3x3 conv, one row per pool, at MAX_W/2^k words);
nothing depends on H. Memory, resources and Fmax: reports/shapes_resources.md. Verification:
`tb/verilator/run_shapes.py` (same harness `tb_top.cpp`, new `s320_*` vector sets in `make_vectors.py`,
fast and SVA builds via `SD_GEN`/`SD_OUT` of `tb/verilator/build.sh`): reports/shapes_regression.md.
Synthesis: `syn/synth_ecp5.sh` with `SD_GEN`/`SD_SYN_OUT`, same wrapper and flags (50 MHz, no
`--timing-allow-fail`).

## 6. Limitations / not done

* The centre offset has 1-px resolution and w/h are integer pixels, so the very high IoU thresholds stay
  limited (COCO AP at IoU 0.90 / 0.95: 0.163 / 0.007 vs oracle 0.908 / 0.543). The ellipse remains the weakest
  class (thin rotated boxes).
* Shapes are brighter than the background only (as the MNIST scenes); dark-on-bright shapes would need
  training data of both polarities and probably more channels.
* Training uses 160x120 scenes; a model trained directly at 320x240 was not tried (CPU budget).
* The 320x240 top was not run through the formal proofs, the cocotb unit benches or the mutation flow (the
  modules are the same; the bounded `sd_peak` proof is for MAX_WG = 4, a power of two).
* Only F = 4 was generated and synthesised at MAX_W = 320.
