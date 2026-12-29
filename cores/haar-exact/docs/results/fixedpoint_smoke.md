# Why exact matters: typical FPGA approximations vs OpenCV

- OpenCV 4.14.0 (cv2.setNumThreads(1)), haarcascade_frontalface_default.xml, scaleFactor 1.1
- dataset: haarexact.dataset, 4 images (320x240 + 640x480); all variants at 320x240, variants `exact`, `q12_isqrt`, `q16_val`, `q12_lut`, `q8_leaves`, `gate_nfpos`, `norm576`, `no_norm`, `pyr_nn`, `val_double`, `le`, `thr_sqrt` at 640x480
- each variant changes exactly one thing in the bit-exact model (golden/haarexact/approx.py); raw = minNeighbors 0 (clipped) vs `detectMultiScale(img,1.1,0)`, final = default parameters vs `detectMultiScale(img)`; +added / -removed are multiset counts relative to OpenCV
- reference totals: 70 raw windows, 3 final boxes (320x240: 24 / 1, 640x480: 46 / 2)
- runtime 18 s on 4 workers

| variant | what changes | raw: images differing 320 / 640 / all | raw windows +add / -rem (all) | final: images differing 320 / 640 / all | final boxes +add / -rem (all) |
|---|---|---:|---:|---:|---:|
| `exact` | bit-exact reference (this model) | 0 / 0 / **0** | +0 / -0 | 0 / 0 / **0** | +0 / -0 |
| `q12_isqrt` | (a1) Q12 weights/thresholds, Q8 leaves, v*4096 < thr_q*isqrt(nf) | 1 / 2 / **3** | +5 / -4 | 0 / 1 / **1** | +1 / -1 |
| `q16_val` | (a2) 16-bit Q3.12 feature value via Q32 reciprocal std, Q8 leaves | 1 / 2 / **3** | +5 / -4 | 0 / 1 / **1** | +1 / -1 |
| `q12_lut` | (a3) as a1 with a 256-entry sqrt LUT (risto97 style) | 1 / 2 / **3** | +7 / -6 | 1 / 1 / **2** | +2 / -2 |
| `q8_leaves` | (a0, diagnostic) only leaves/stage thresholds trunc(x*256); feature path exact | 0 / 0 / **0** | +0 / -0 | 0 / 0 / **0** | +0 / -0 |
| `gate_nfpos` | (b1) variance gate nf > 0 only (no std >= 10 rejection) | 1 / 1 / **2** | +6 / -0 | 0 / 1 / **1** | +1 / -0 |
| `norm576` | (b2) variance over full 24x24 window (N=576) instead of inset 22x22 (N=484) | 2 / 2 / **4** | +36 / -31 | 1 / 2 / **3** | +3 / -3 |
| `no_norm` | (b3) no variance normalisation (fixed sigma_ref) | 1 / 2 / **3** | +12 / -57 | 1 / 1 / **2** | +3 / -2 |
| `pyr_nn` | (c1) nearest-neighbour pyramid, 16.16 ratios | 2 / 2 / **4** | +48 / -38 | 1 / 2 / **3** | +2 / -3 |
| `pyr_casc` | (c2) cascaded INTER_LINEAR_EXACT pyramid | 1 / n/a / n/a | +7 / -13 (320 only) | 1 / n/a / n/a | +1 / -1 (320 only) |
| `val_double` | (d) feature value in double instead of float32 | 0 / 0 / **0** | +0 / -0 | 0 / 0 / **0** | +0 / -0 |
| `le` | (e) stump test <= instead of < | 0 / 0 / **0** | +0 / -0 | 0 / 0 / **0** | +0 / -0 |
| `thr_sqrt` | (f) v < thr*sqrt(nf) in double | 0 / 0 / **0** | +0 / -0 | 0 / 0 / **0** | +0 / -0 |

Image counts are out of 300 per size (600 total). n/a = variant not run at 640x480 (CPU budget on a shared 4-core machine); per-size added/removed counts are in fixedpoint.json.

Example figure: `fixedpoint_example.png` (photo_astronaut @ 640x480, variant `q16_val`).

## Interpretation

(not written yet)
