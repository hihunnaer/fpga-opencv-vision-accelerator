# streamdet — ML notes

Commands: `python/streamdet/README_ML.md`. Hardware semantics: `docs/contract.md`, `python/streamdet/golden.py`.

## 1. Dataset (`streamdet.data`)

* **Digits**: the 10 000 MNIST images in `third_party/mnist`, split by instance with a fixed permutation
  (seed 1234): 8 000 train digits / 2 000 test digits. Test scenes use only test digits.
* **Scene**: 128x128 grey uint8, 1–4 digits. Each digit is cropped to its ink bbox (alpha ≥ 0.5) and
  resized (bilinear, aspect kept) so the ink-bbox height is in **[18, 36] px** (re-measured after resize,
  rejected if outside). GT box = tight ink bbox after placement (inclusive pixels), GT centre = bbox centre in
  continuous coordinates (`cx = (x0 + x1 + 1)/2`), GT cell = `floor(centre/8)`. Whole ink bbox inside the image,
  centres pairwise ≥ 24 px apart (rejection sampling).
* **Polarity (choice)**: digits are always **brighter** than the local background: `img += alpha * contrast`,
  contrast U[70,180] grey levels, saturating at 255. A consistent polarity was chosen deliberately for the
  8-16-32-32-channel int4 network.
* **Background**: base level U[10,120] plus one of: smooth noise (2x2..8x8 Gaussian noise, bicubic upsampled,
  amplitude 10–35), linear gradient (±80 levels across the image), or a mix; then 0–6 clutter items
  (long anti-aliased lines, ellipse arcs, short strokes — 1–2 px, ±15..70 levels, both brighter and darker).
  After the digits: Gaussian blur σ U[0,1] (applied if σ > 0.3) and Gaussian noise σ U[2,8], round, clip.
* **Sets** (`build/data/`, fixed seeds, bit-identical on re-generation — checked by md5):
  train 20 000 scenes (49 948 digits), val 1 000 (train digits, own seed; only used to pick THRESH),
  test 1 000 (2 501 digits, test digits only), `video64` (64 frames, 3 test digits, constant velocity
  0.8–2 px/frame, bounce at borders, static background, fresh noise per frame), `hwtest200` (first 200 test
  scenes), and `--sizes HxW` (e.g. 16x16 with 0–1 digit of ink height 8–14 or pure background; 128x64 with 1–2 digits).
  Generation: 4 processes, chunked with per-chunk `SeedSequence([seed, k])`, ~7 s for everything.

## 2. Model and QAT (`streamdet.model`, `streamdet.train`)

Exactly the contract network (15 532 weights): Conv3x3 1→8, ReLU, Pool2 · Conv3x3 8→16, ReLU, Pool2 ·
Conv3x3 16→32, ReLU, Pool2 · Conv3x3 32→32, ReLU · Conv1x1 32→12. No batch-norm (nothing to fold).

**Head** (CenterNet style, 16x16 grid at stride 8): ch0..9 class heatmap logits, sigmoid focal loss
(α=2, β=4, normalised by #objects) against Gaussian-splatted targets at cell `floor(centre/8)`
(σ = 0.35 + 0.15·max(w,h)/8 cells, peak exactly 1). ch10/11 regress `w/32`, `h/32` with L1 at the GT cells
(weight 1). Head bias init: −2.19 for logits, 0.8 for sizes.

**Fake quant** (all roundings `floor(x+0.5)` = the hardware's round-half-up, straight-through gradient):
* input `x = img/255` (exact uint8 grid);
* weights per output channel `s_w = max|w|/7`, `w_q = s_w·clamp(rnd(w/s_w), −7, 7)`;
* hidden activations `y_q = s_out·clamp(rnd(y/s_out), 0, 255)` (ReLU + uint8 in one step; pooling after
  quantisation commutes with the monotone quantiser, as in hardware);
* `s_out` = EMA (momentum 0.95) of the per-batch 99.99th percentile / 255 of the ReLU output,
  observed during the float and QAT phases, frozen afterwards;
* head output fake-quantised to int16 at 1/256 (logits) and 1/32 (sizes → int16 value = pixels);
* final phase ("exact"): scales frozen and biases also fake-quantised to their integer grid `s_in·s_w[c]`.

**Schedule**: 20 epochs, batch 64, AdamW lr 3e-3 (wd 1e-5), 300-step warm-up then cosine to 2 %,
grad-clip 5. Epochs 0–3 float, 4–15 QAT, 16–19 exact. Augmentation: per-image random gain U[0.75,1.25]
and offset U[−25,25] (geometry unchanged). `torch.set_num_threads(4)`, seed 0.

**Measured time** (4 vCPU, no GPU): data generation 6.6 s; training **1 954 s (32.6 min)** total.
This run shared the 4 vCPUs with other agents' RTL simulations (load average 5–6.5): un-contended epochs took
42 s (float) / ~55–65 s (QAT), contended ones up to 350 s. Un-contended the same run is ≈ 17–18 min.
Total data + training stayed inside the 45 min budget. (PyTorch CPU convolution backward is not guaranteed
bit-deterministic across thread counts, so a re-train gives a statistically equivalent, not bit-identical,
checkpoint; the committed model is the one evaluated.)

## 3. Export maths (`streamdet.export`)

Per layer `l`, output channel `c`, with `s_in` = 1/255 for L1, else the previous layer's `s_out`:

```
w_int[c]  = clamp(floor(w[c]/s_w[c] + 0.5), -7, 7)                 s_w[c] = max|w[c]| / 7
bias[c]   = floor(b[c] / (s_in*s_w[c]) + 0.5)                       (int32)
M[c]      = s_in * s_w[c] / s_out[c]
shift[c]  = largest s <= 47 with floor(M*2^s + 0.5) <= 65535  ->  M0[c] = floor(M*2^s + 0.5) in [32768, 65535]
y         = ((acc + bias) * M0 + 2^(shift-1)) >> shift ; clamp [0,255] (hidden) or [-32768,32767] (head)
```

Real value represented: `y_real = s_out · y`. Head: `s_out = 1/256` for ch0..9 (**head logit scale 256**,
int16 logit = round(logit·256), ±128 logit headroom) and `s_out = 1/32` for ch10/11, because the network
regresses size/32 — so the int16 value **is** the box size in input pixels.
Exported shifts are 16–22, M0 33 166–64 821, max relative multiplier error 1.4e-5, max |acc| 23 290 (< 2^15).

**THRESH** = **−135** (int16 logit domain, −0.527 logit). Chosen by sweeping all integer thresholds on the
1 000 *val* scenes (train digits) with the integer model and taking the middle of the F1 plateau
(val F1 0.9373, plateau −138..−133). The test set was never used for it. Note: greedy score-ordered
matching makes the matched set of the surviving detections threshold-independent, so a single matching pass
serves the whole sweep; the sweep path (vectorised peaks) is asserted equal to `golden.peaks`.

## 4. Results (1 000 test scenes, 2 501 digits) — `reports/detection_quality.md`

| model | P | R | F1 | mAP@0.5 |
|---|---|---|---|---|
| **integer (golden)** | 0.9446 | 0.9476 | **0.9461** | 0.8289 |
| float fake-quant (float32, as trained) | 0.9446 | 0.9468 | 0.9457 | 0.8285 |
| float fake-quant (float64 + exported M0/2^s) | 0.9446 | 0.9476 | 0.9461 | 0.8289 |
| float, quantisers off (reference only) | 0.9439 | 0.9016 | 0.9223 | 0.7850 |

Gate (integer F1 ≥ 0.90): **PASS with int4 weights** — no int8 fallback. Video64: F1 0.938.
AP@0.5 per class is 0.79–0.93 except digit **1: 0.45** — "1" boxes are 3–8 px wide, so a 1–2 px width error
already drops IoU below 0.5 (centre-based F1 for class 1 is not affected the same way).

Float-vs-int agreement:
* float32 fake-quant as trained: 99.7 % of frames have identical (cell, class) lists, per-detection Jaccard
  0.998 (1 float-only, 3 int-only detections); fully identical lists incl. score/w/h 63.2 %; 88.2 % of int16
  head values bit-identical (max diff 29 LSB = 0.11 logit). The residual differences come from float32
  summation and the 2^-16 multiplier approximation flipping a few .5 rounding decisions, which the
  ×256 head scale makes visible in the score.
* float64 fake-quant with the exported `M0/2^shift` multipliers: **100 %** identical frames and **all** head
  values bit-identical to `golden.run_network`.

ONNX external oracle (`reports/onnx_crosscheck.md`): 200 test scenes, every layer's accumulator vs
`ConvInteger(u8, s8)` and every pool vs uint8 `MaxPool`: **0 mismatches** (48.1 M accumulators, 11.5 M pool
outputs); uint8-weight variant (w+8, zp 8) on 40 scenes: 0; cv2.dilate pool: 0; requant vs Python ints and
exact Fractions (10 000 real + 20 000 synthetic cases incl. forced .5 ties): 0. Negative control (1 LSB
corrupted golden weight) is detected (343 mismatches).
Section R (added in review round 1, finding 7): requant + ReLU + saturation are now also checked in ONNX,
with integer ops only (`Cast(int64) -> Add(bias) -> Mul(M0) -> Add(2^(s-1)+2^62) -> Cast(uint64) ->
BitShift(RIGHT, s) -> Cast(int64) -> Sub(2^(62-s)) -> Clip -> Cast`; the 2^62 offset turns the unsigned
BitShift into an exact floor, since ONNX has no arithmetic shift and integer `Div` truncates). Per layer on
200 scenes (48.1 M activations incl. saturated/clamped ones): 0 mismatches; the **whole network as one ONNX
graph** (image -> int16 head, golden supplies only the image) on 200 scenes: 0 mismatches in 614,400 head
values; synthetic accumulators incl. 1,022 constructed exact .5 ties: 0. Negative control (one M0 changed in
the golden only) is detected.
