# streamdet ML flow

All commands run from the repository root. Python deps: numpy, opencv-python-headless,
onnx, onnxruntime; torch (CPU) only for training / the float model in `evaluate`.
Everything is deterministic (fixed seeds); generated data goes to `build/data/` (not committed).

| step | command | time (4 vCPU) |
|---|---|---|
| (a) data | `PYTHONPATH=python python3 -m streamdet.data` | ~7 s |
| (a') extra HW sizes | `PYTHONPATH=python python3 -m streamdet.data --sizes 16x16,128x64 --count 32` | <1 s |
| (b) train | `PYTHONPATH=python python3 -m streamdet.train` (writes model/streamdet_qat.pt) | ~17 min idle CPU, 32.6 min measured under load |
| (c) export | `PYTHONPATH=python python3 -m streamdet.export` (npz + json + THRESH on val) | ~5 s |
| (d) ONNX gate | `PYTHONPATH=python python3 -m streamdet.onnx_check` | ~5 s |
| (e) evaluate | `PYTHONPATH=python python3 -m streamdet.evaluate` (`--no-torch` without torch) | ~15 s |
| all | `PYTHONPATH=python python3 -m streamdet.pipeline` | |
| all, FAST | `FAST=1 PYTHONPATH=python python3 -m streamdet.pipeline` | ~30 s |

`FAST=1`: training and export are skipped; the committed `model/streamdet_int.npz` +
`model/streamdet_int.json` (and `model/streamdet_qat.pt` for the float comparison) are used.

## Files produced

* `build/data/{train,val,test}.npz` — 20000 / 1000 / 1000 scenes 128x128 (`images` uint8 (N,128,128),
  `cls` (N,4) int16 (-1 = empty slot), `box` (N,4,4) x0,y0,x1,y1 inclusive ink bbox, `ctr` (N,4,2) centre).
  `val` uses *train* digits (different seed) and is only used for choosing THRESH; `test` uses only
  the 2000 held-out test digits.
* `build/data/video64.npz` — 64-frame moving-digit video (3 digits, constant velocity, bouncing).
* `build/data/hwtest200.npz` — first 200 test scenes (for RTL tests).
* `build/data/scenes_16x16.npz`, `scenes_128x64.npz` — extra sizes (`--sizes HxW,...`).
* `model/streamdet_qat.pt` — float QAT checkpoint; `model/streamdet_int.npz` — golden integer model;
  `model/streamdet_int.json` — scales, THRESH, head logit scale, class names.
* `reports/onnx_crosscheck.{md,json}`, `reports/detection_quality.{md,json}`.

Loading the integer model / THRESH elsewhere:

```python
from streamdet import golden
import json
m = golden.load_model("model/streamdet_int.npz")
thresh = json.load(open("model/streamdet_int.json"))["thresh"]
dets = golden.peaks(golden.run_network(img_u8, m), thresh)
```
