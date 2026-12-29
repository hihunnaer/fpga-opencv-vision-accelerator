# ONNX cross-check (external oracle)

Model `model/streamdet_int.npz`, 200 test scenes (variant B / cv2 / requant subsets: first 40 / 40 / 10 scenes). onnxruntime 1.29.0, onnx 1.23.2, opset 13, graph optimisations disabled.

* A: `ConvInteger(uint8 x, int8 w, x_zp=0, w_zp=0)` vs golden `acc{i}` (golden input tensor fed per layer)
* B: `ConvInteger(uint8 x, uint8 w+8, w_zp=8)` vs golden `acc{i}`
* Pool: `MaxPool(2x2, s2)` on uint8 vs golden `pool{i}`; cv2: `cv2.dilate` 2x2 + subsample
* Requant: golden.requant vs pure-Python int `(t + 2^(s-1)) >> s` and exact `Fraction` round-half-up

| layer | A mism / elems | B mism / elems | pool mism / elems | cv2 pool mism | requant py / frac mism (checked) | max abs acc |
|---|---|---|---|---|---|---|
| L1 | 0 / 26214400 | 0 / 5242880 | 0 / 6553600 | 0 | 0 / 0 (2000) | 3799 |
| L2 | 0 / 13107200 | 0 / 2621440 | 0 / 3276800 | 0 | 0 / 0 (2000) | 23000 |
| L3 | 0 / 6553600 | 0 / 1310720 | 0 / 1638400 | 0 | 0 / 0 (2000) | 18881 |
| L4 | 0 / 1638400 | 0 / 327680 | n/a | n/a | 0 / 0 (2000) | 19694 |
| L5 | 0 / 716800 | 0 / 143360 | n/a | n/a | 0 / 0 (2000) | 7212 |

Synthetic requant (random acc/bias/M0/shift incl. forced .5 ties, both clamp kinds): 0 mismatches in 20000 cases.

Negative control (one golden weight of L3 corrupted by 1 LSB, ONNX unchanged): 1024 accumulator mismatches detected -> oracle is sensitive: yes.

## Requant / ReLU / saturation in ONNX (section R)

Integer ONNX ops only (opset 13): `ConvInteger -> Cast(int64) -> Add(bias) -> Mul(M0) -> Add(2^(s-1) + 2^62) -> Cast(uint64) -> BitShift(RIGHT, s) -> Cast(int64) -> Sub(2^(62-s)) -> Clip(lo, hi) -> Cast(uint8 | int16)`, then `MaxPool`. ONNX has no arithmetic right shift (BitShift is unsigned-only) and integer `Div` truncates toward zero, so the floor of the round-half-up shift is formed exactly with an offset: |t| < 2^47 so t + 2^62 >= 0, and 2^62 is a multiple of 2^s (s <= 47). No float op is involved anywhere.

* R1: per layer, golden input tensor -> ONNX conv+requant(+pool) vs golden `act{i}` / `pool{i}`
* R2: the whole network as **one ONNX graph** (image -> int16 head; golden supplies only the image), 200 scenes: **0 mismatches in 716800 head values**
* R3: the requant subgraph alone on synthetic accumulators (uniform |acc| < 2^20, small values, extremes, and exact .5 ties constructed per channel) vs `golden.requant`
* R4: negative control (golden M0 of L2 ch 3 lowered by 64, ONNX unchanged): 130 act mismatches -> sensitive: yes

| layer | R1 act mism / elems | R1 pool mism / elems | saturated at hi / clamped at lo (golden act) | R3 synth mism / checked (exact ties) |
|---|---|---|---|---|
| L1 | 0 / 26214400 | 0 / 6553600 | 2305 / 4985002 | 0 / 48552 (100) |
| L2 | 0 / 13107200 | 0 / 3276800 | 1150 / 9330653 | 0 / 97104 (148) |
| L3 | 0 / 6553600 | 0 / 1638400 | 752 / 3935816 | 0 / 194208 (221) |
| L4 | 0 / 1638400 | n/a | 354 / 267022 | 0 / 194208 (107) |
| L5 | 0 / 716800 | n/a | 0 / 0 | 0 / 84966 (417) |

**Total mismatches: 0 -> PASS**
