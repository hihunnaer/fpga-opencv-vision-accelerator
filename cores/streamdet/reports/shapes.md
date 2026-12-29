# Stretch 5: 320x240 input, geometric shapes, IoU-based mAP — results

> Archived verification record. See [current checks](../PUBLIC_STATUS.md) for tests completed after the signed-clamp correction.

Design notes: [docs/shapes.md](../docs/shapes.md). Detailed generated reports:
[shapes_quality.md](shapes_quality.md) (shapes model), [map_mnist.md](map_mnist.md) (MNIST model, new metric),
[shapes_regression.md](shapes_regression.md) (Verilator), [shapes_resources.md](../PUBLIC_STATUS.md) (ECP5).
All numbers below are measured; none of these flows is part of `make all`.

## 1. Data

Procedural 10-class geometric shapes (`python/streamdet/shapes.py`, no downloads, fixed seeds, `make data-shapes`
~20 s): disk, ring, square, frame, triangle, plus, xcross, diamond, star, ellipse; radius 7–20 px, random
orientation within class limits, random contrast 60–180 with an intensity ramp, line / arc / stroke clutter and
Gaussian blob distractors, blur and sensor noise. Training: 12,000 scenes 160x120 (1–4 shapes, 29,895 objects);
validation 500 and test **1,000 scenes 320x240** (3–12 shapes, **7,523 test objects**, 702–780 per class).

## 2. Model and training

**v2.2 (current model): 14-channel head with the sub-cell centre offset.** Same network as the MNIST v2.2 model
(1→8→16→32→32 + 1x1 head with 10 class logits + w + h + dx + dy; int4 weights, uint8 activations, int16 head),
retrained with the unchanged v1.4 recipe (16 epochs: 3 float, 10 QAT, 3 exact; batch 32, lr 2e-3, final
checkpoint) plus the offset L1 loss (weight 1.0, as for MNIST); 2 torch threads, **1,714 s** wall clock while a
PCB training run and a nextpnr job shared the 4 vCPUs (77–126 s per epoch; build/shapes/v22/train.log, untracked).
THRESH = **−148**, middle of the F1 plateau on `shapes_val` (val F1 0.988), never on the test set; the test set
was evaluated once, after export. The v1.4 12-channel model (THRESH −155) below is kept as the "before" column.

v1.4 model (12-channel head, superseded): same network without the offset channels, new weights. QAT on CPU (4 vCPU): 16 epochs (3 float, 10 QAT, 3 exact),
batch 32, **446.7 s (7.4 min) training** measured (`build/shapes/train_16ep.log`; 22–30 s per epoch). An earlier
run under heavy CPU contention (a concurrent clean-room `make all` with two nextpnr jobs) needed 189–332 s per
epoch; the schedule was chosen only after the contention ended (a 6-epoch run in 283 s reached VOC mAP@0.5
0.830 / COCO mAP 0.325 on the test set and is not used). THRESH = **-155** (int16 logit domain), middle of the F1
plateau on the validation set (val F1 0.991), never on the test set. Model choice: the 16-epoch model is preferred
to the 6-epoch one on validation F1 (0.991 vs 0.913); for transparency, the 6-epoch model's test numbers above
were computed before that choice.
Export: `model/shapes_int.{npz,json}` (golden integer format), `model/shapes_qat.pt`.

## 3. Detection quality (1,000 test scenes 320x240, 7,523 objects)

### v2.2: offset head (packet v2) vs the v1.4 12-channel model

Box = decoded centre (8c + dx, 8r + dy) ± (w/2, h/2) exactly as in the v2 packet (the 12-channel model: cell
centre, dx = dy = 4). Full v2.2 tables: [shapes_quality.md](shapes_quality.md).

| shapes model, integer (= RTL) | centre P / R / F1 @THRESH | VOC mAP@0.5 @THRESH / all maxima | COCO AP50 | COCO AP75 | **COCO mAP@[.5:.95]** @THRESH / all maxima |
|---|---|---|---|---|---|
| v1.4, 12 ch, THRESH −155 (before) | 0.990 / 0.985 / **0.9875** | 0.902 / 0.906 | 0.899 | 0.229 | 0.375 / 0.376 |
| **v2.2, 14 ch, THRESH −148** | 0.993 / 0.983 / **0.9880** | **0.980 / 0.990** | 0.976 | **0.871** | **0.706 / 0.712** |

| IoU t | 0.50 | 0.55 | 0.60 | 0.65 | 0.70 | 0.75 | 0.80 | 0.85 | 0.90 | 0.95 | mean |
|---|---|---|---|---|---|---|---|---|---|---|---|
| v2.2 COCO mAP (all maxima) | 0.987 | 0.981 | 0.975 | 0.966 | 0.935 | 0.876 | 0.743 | 0.484 | 0.163 | 0.007 | 0.712 |
| oracle bound, packet v1 (cell centre) | 0.945 | 0.898 | 0.832 | 0.720 | 0.586 | 0.431 | 0.269 | 0.145 | 0.062 | 0.012 | 0.490 |
| oracle bound, packet v2 (1-px offset) | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 0.993 | 0.908 | 0.543 | 0.944 |

Centre F1 is unchanged (+0.0005; the offset head does not cost classification quality), while every IoU metric
roughly doubles: the matched-detection centre error drops from 3.04 px to **0.85 px** (|w − w_gt| 1.53 → 1.35 px,
|h − h_gt| 1.55 → 1.40 px), so the v2.2 model exceeds the old format's *oracle* bound at every IoU (0.712 vs
0.490) and reaches 75 % of the v2 format's bound (0.712 / 0.944). What remains is mostly the high-IoU tail
(0.85–0.95), set by the 1-px offset resolution, the integer w/h and the ±1–2 px size error; the ellipse is still
the weakest class (COCO 0.515 vs 0.67–0.79 for the others; AP75 0.47).

### v1.4 (12-channel head, superseded; kept for the record)

Box = cell centre (8c+4, 8r+4) ± (w/2, h/2) exactly as in the 64-bit packet; GT = tight shape box.
COCO = pycocotools semantics (101-point AP, best unmatched GT, ≤ 100 dets / image / class), mean over 10 classes;
VOC = all-point AP. The implementation (`metrics.map_iou`) is checked against an independent pycocotools-style
re-implementation at every run (pycocotools is not installed).

| model / operating point | P / R / F1 (centre ≤ 8 px) | P / R / F1 (IoU ≥ 0.5) | VOC mAP@0.5 | COCO AP50 | COCO AP75 | **COCO mAP@[.5:.95]** |
|---|---|---|---|---|---|---|
| **shapes, integer (= RTL), score > THRESH** | 0.990 / 0.985 / **0.987** | 0.925 / 0.921 / 0.923 | **0.902** | 0.899 | 0.229 | **0.375** |
| shapes, integer, all local maxima | — | — | 0.906 | 0.903 | 0.229 | 0.376 |
| shapes, float32 fake-quant, score > THRESH | 0.990 / 0.985 / 0.988 | 0.925 / 0.921 / 0.923 | 0.902 | 0.899 | 0.229 | 0.375 |
| MNIST (128x128, existing model), integer, score > THRESH | 0.945 / 0.948 / 0.946 | 0.855 / 0.857 / 0.856 | 0.822 | 0.818 | 0.132 | 0.306 |
| MNIST, integer, all local maxima | — | — | **0.829** (= reports/detection_quality.md) | 0.827 | 0.132 | 0.308 |

Per class (shapes, integer, all local maxima): 

| class | disk | ring | square | frame | triangle | plus | xcross | diamond | star | ellipse |
|---|---|---|---|---|---|---|---|---|---|---|
| VOC AP@0.5 | 0.967 | 0.970 | 0.942 | 0.927 | 0.891 | 0.962 | 0.909 | 0.864 | 0.885 | 0.737 |
| COCO AP@[.5:.95] | 0.437 | 0.439 | 0.371 | 0.361 | 0.349 | 0.439 | 0.396 | 0.329 | 0.397 | 0.240 |

MNIST per class (VOC AP@0.5 / COCO mAP): 0.79–0.93 / 0.26–0.42 except digit "1": 0.45 / 0.13 (3–8 px wide boxes).
The ellipse is the weakest shape class for the same reason: thin rotated ellipses have small, elongated boxes
where a 1–2 px size error or the cell-centre offset costs most IoU.

**Why COCO mAP is far below AP50 (both models): the packet format.** The head has no sub-cell offset, so a box
centre is always a cell centre, up to ±4 px per axis from the object centre. A *perfect* detector restricted to
that (correct class, exact w/h) reaches IoU ≥ t for this fraction of the GT objects:

| IoU t | 0.50 | 0.55 | 0.60 | 0.65 | 0.70 | 0.75 | 0.80 | 0.85 | 0.90 | 0.95 | mean |
|---|---|---|---|---|---|---|---|---|---|---|---|
| shapes: COCO mAP (integer) | 0.903 | 0.824 | 0.718 | 0.567 | 0.398 | 0.229 | 0.094 | 0.022 | 0.003 | 0.000 | 0.376 |
| shapes: oracle bound | 0.945 | 0.898 | 0.832 | 0.720 | 0.586 | 0.431 | 0.269 | 0.145 | 0.062 | 0.012 | 0.490 |
| MNIST: COCO mAP (integer) | 0.826 | 0.749 | 0.611 | 0.430 | 0.261 | 0.132 | 0.055 | 0.012 | 0.001 | 0.000 | 0.308 |
| MNIST: oracle bound | 0.925 | 0.876 | 0.802 | 0.681 | 0.539 | 0.389 | 0.248 | 0.131 | 0.055 | 0.016 | 0.466 |

So the shapes model reaches 77 % of the format's COCO ceiling (0.376 / 0.490) and 96 % of its AP50 ceiling;
matched detections have mean |w − w_gt| 1.53 px, |h − h_gt| 1.55 px, centre offset 3.04 px. A sub-cell offset
output (two more head channels) would be the next step for higher-IoU quality.

## 4. RTL: `rtl/generated/F4_320` (F = 4, MAX_W = 320)

`gen_rtl.py --model model/shapes_int.npz --F 4 --max-w 320 --out rtl/generated/F4_320` — the existing modules, no
new RTL. Packet fields: 320x240 → 40x30 grid (cell_x ≤ 39, cell_y ≤ 29 fit 6 bits; the largest legal frame,
320x512, gives 40x64 and is in the regression). One latent RTL bug surfaced and was fixed: `sd_peak`'s row memory
was 2·MAX_WG deep but addressed {row parity, clog2(MAX_WG)-bit column}, wrong for MAX_WG = 40 (first 320-wide run:
head cells bit-exact, 407 of 705 beats wrong; docs/bug_log.md S5-1). The fix leaves every power-of-two
configuration (all earlier tops) unchanged.

## 5. Verification (Verilator, bit-exact vs golden)

v2.2 (14-channel model, packet v2 with real dx/dy): **21/21 runs PASS, 517 frames, 62.1 M clocks, 12,487 m_axis
beats + 199,897 head cells (14 int16 each) compared, 0 mismatches**; zero input stall in the periodic runs;
latency (stream16, 109 detections) max 30.52 lines. The v1.4 run (12-channel model) for the record:

`make test-shapes` (`tb/verilator/run_shapes.py`): **21/21 runs PASS, 517 frames (135 at 320x240), 62.0 M clocks,
11.6 M input beats, 12,492 m_axis beats + 199,897 head cells compared, 0 mismatches.** Includes 24 + 16 + 8 held-out
320x240 scenes, five random back-pressure seeds (random TREADY, bursts of TREADY = 0 up to 500,000 clocks, slow
random input), sizes 320x240 / 320x16 / 16x240 / 312x232 / 200x120 / 128x128 / 16x16 / **320x512** / 240x320 /
40x24, all protocol-error kinds at 320x240 and 312x24, seeded protocol fuzz at 320 width, CSR protection with
MAX_W = 320 (IMG_W 328 / 336 / 512 / 2040 / 324 refused with SLVERR, 320 accepted), reset mid-frame, reset with
TVALID held, CSR start-of-frame race, THRESH boundary, and two runs with the SVA bind checkers.

After the `sd_peak` fix the periphery unit regression (`tb/cocotb/periph/run_all.sh`: sd_peak + sd_det_fmt
benches, SVA bench, Verilator -Wall / yosys `check -assert` of every generated top incl. `F4_320`) passes unchanged.

* **Zero input stall** at the design rate (1 px / 4 clk, TREADY = 1): 0 stall clocks (harness and CSR
  IN_STALL_CNT) in `stream16` (16 frames 320x240 back-to-back, 4.0 clk/px) and `sizes_periodic` (10 sizes).
* **Latency** (stream16, 111 detections): min 23.1 / mean 26.8 / **max 30.5 input lines** after the cell's last
  input row (39,034 clocks = 0.78 ms at 50 MHz); 33.5 lines from the cell's centre row. Same line count as the
  128x128 design (max 31.2 lines at F = 4): the latency is set by rows, not by the width.

## 6. Synthesis

Regenerate from the corrected RTL with `make syn reports syn-shapes`.

## 7. Demo

![320x240 shapes, RTL detections](../docs/img/demo_shapes.png)

`make demo-shapes`: 4 held-out test scenes streamed through the Verilator model of `rtl/generated/F4_320`
(periodic input, 0 stall); the m_axis beats are asserted equal to `golden.expected_output` and drawn. v2.2
(boxes at the decoded offset centre): 29 detections, **28 TP at IoU ≥ 0.5** (same class), 28 GT objects (v1.4,
cell-centre boxes: 25 TP).

## 8. Not done

No formal proofs, cocotb unit benches or mutation runs specifically for the 320 top (same modules); only F = 4 at
MAX_W = 320; shapes are bright-on-dark only; CSR reset size stays 128x128 (software sets
320x240). See docs/shapes.md §6.
