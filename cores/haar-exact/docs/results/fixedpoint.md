# Why exact matters: typical FPGA approximations vs OpenCV

- OpenCV 4.14.0 (cv2.setNumThreads(1)), haarcascade_frontalface_default.xml, scaleFactor 1.1
- dataset: haarexact.dataset, 600 images (320x240 + 640x480); all variants at 320x240, variants `exact`, `q12_isqrt`, `q16_val`, `q12_lut`, `q8_leaves`, `gate_nfpos`, `norm576`, `no_norm`, `pyr_nn`, `val_double`, `le`, `thr_sqrt` at 640x480
- each variant changes exactly one thing in the bit-exact model (golden/haarexact/approx.py); raw = minNeighbors 0 (clipped) vs `detectMultiScale(img,1.1,0)`, final = default parameters vs `detectMultiScale(img)`; +added / -removed are multiset counts relative to OpenCV
- reference totals: 22772 raw windows, 804 final boxes (320x240: 9310 / 366, 640x480: 13462 / 438)
- runtime 482 s on 4 workers

| variant | what changes | raw: images differing 320 / 640 / all | raw windows +add / -rem (all) | final: images differing 320 / 640 / all | final boxes +add / -rem (all) |
|---|---|---:|---:|---:|---:|
| `exact` | bit-exact reference (this model) | 0 / 0 / **0** | +0 / -0 | 0 / 0 / **0** | +0 / -0 |
| `q12_isqrt` | (a1) Q12 weights/thresholds, Q8 leaves, v*4096 < thr_q*isqrt(nf) | 212 / 246 / **458** | +944 / -787 | 141 / 204 / **345** | +490 / -481 |
| `q16_val` | (a2) 16-bit Q3.12 feature value via Q32 reciprocal std, Q8 leaves | 212 / 246 / **458** | +941 / -781 | 141 / 204 / **345** | +490 / -481 |
| `q12_lut` | (a3) as a1 with a 256-entry sqrt LUT (risto97 style) | 242 / 263 / **505** | +1843 / -1967 | 186 / 222 / **408** | +620 / -615 |
| `q8_leaves` | (a0, diagnostic) only leaves/stage thresholds trunc(x*256); feature path exact | 76 / 104 / **180** | +73 / -160 | 40 / 67 / **107** | +119 / -119 |
| `gate_nfpos` | (b1) variance gate nf > 0 only (no std >= 10 rejection) | 76 / 194 / **270** | +1774 / -1 | 12 / 29 / **41** | +43 / -6 |
| `norm576` | (b2) variance over full 24x24 window (N=576) instead of inset 22x22 (N=484) | 263 / 273 / **536** | +8178 / -7037 | 226 / 240 / **466** | +776 / -780 |
| `no_norm` | (b3) no variance normalisation (fixed sigma_ref) | 258 / 270 / **528** | +4142 / -11439 | 218 / 241 / **459** | +609 / -775 |
| `pyr_nn` | (c1) nearest-neighbour pyramid, 16.16 ratios | 265 / 273 / **538** | +10377 / -10971 | 226 / 242 / **468** | +781 / -794 |
| `pyr_casc` | (c2) cascaded INTER_LINEAR_EXACT pyramid | 258 / n/a / n/a | +2261 / -3611 (320 only) | 219 / n/a / n/a | +330 / -345 (320 only) |
| `val_double` | (d) feature value in double instead of float32 | 0 / 0 / **0** | +0 / -0 | 0 / 0 / **0** | +0 / -0 |
| `le` | (e) stump test <= instead of < | 0 / 2 / **2** | +2 / -0 | 0 / 1 / **1** | +1 / -1 |
| `thr_sqrt` | (f) v < thr*sqrt(nf) in double | 0 / 0 / **0** | +0 / -0 | 0 / 0 / **0** | +0 / -0 |

Image counts are out of 300 per size (600 total). n/a = variant not run at 640x480 (CPU budget on a shared 4-core machine); per-size added/removed counts are in fixedpoint.json.

Example figure: `fixedpoint_example.png` (photo_astronaut_crop @ 320x240, variant `q16_val`).

## Interpretation

The integer re-quantization used by the public FPGA designs (Q12 weights and node thresholds, Q8 leaves, without even their empirical 0.4 stage-threshold factor) changes the raw window list in 458 of 600 images and the final default-parameter boxes in 345 of 600. Variants a1 and a2 are almost identical, so the dominant error is the truncation of thresholds and leaves, not the square root or the 16-bit value. A 256-entry sqrt LUT (a3), the N=576 normalization (b2) and a nearest-neighbour pyramid (c1) are worse: they change the final boxes of 408 to 468 images. Added and removed final boxes are nearly balanced (a2: +490 / -481), which suggests that many differences are boxes moved by a pixel or a scale step rather than faces gained or lost. This was not classified per box. A moved box counts as one removed plus one added, as in `fixedpoint_example.png`. This is a reproducibility measurement against OpenCV, not an accuracy measurement: the dataset has no ground truth, and an approximate detector is not necessarily a worse face detector. The "mathematically equivalent" float changes (d) double value and (f) thr*sqrt(nf) changed no window on these 600 images, and (e) `<=` changed only 2 images (1 final box moved). Their effect exists at the stump level (G1 bit probes) but is far too rare to show up in a dataset comparison. Exact equality for those changes is therefore guaranteed by construction and by the bit-level probes, not by this table.
