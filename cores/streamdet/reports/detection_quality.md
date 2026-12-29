# Detection quality

1000 held-out test scenes (test digits only), 2501 GT digits. Weights: int4 (range ±7). THRESH = -118 (int16 logit domain = -0.461 logit), chosen on the validation scenes (train digits), never on the test set.

Matching: centre distance <= 8 px & same class, greedy one-to-one by score. mAP@0.5: VOC all-point AP per class, IoU>=0.5, mean over 10 classes; 'mAP' column uses all local maxima (no threshold), 'mAP@THRESH' only detections above THRESH.

| model | precision | recall | F1 | mAP@0.5 | mAP@0.5 @THRESH | TP / FP / FN |
|---|---|---|---|---|---|---|
| **integer (golden.run_network + golden.peaks)** | 0.9392 | 0.9444 | 0.9418 | 0.9335 | 0.9267 | 2362 / 153 / 139 |
| float fake-quant, float64 + exported M0/2^s (PyTorch) | 0.9392 | 0.9444 | 0.9418 | 0.9335 | 0.9267 | 2362 / 153 / 139 |
| float fake-quant, float32 as trained (PyTorch) | 0.9392 | 0.9444 | 0.9418 | 0.9335 | 0.9267 | 2362 / 153 / 139 |
| float, quantisers off (reference) | 0.9403 | 0.9188 | 0.9294 | 0.9257 | 0.9010 | 2298 / 146 / 203 |

Per-class AP@0.5 (integer): 0: 0.971, 1: 0.823, 2: 0.889, 3: 0.941, 4: 0.971, 5: 0.933, 6: 0.977, 7: 0.944, 8: 0.947, 9: 0.939

64-frame moving-digit video (integer model): P 0.9796 R 1.0000 F1 0.9897

## Float vs integer agreement: float64 fake-quant with exported M0/2^s

* frames with identical detection lists (cell, class, score, w, h): 0.9980
* frames with identical (cell, class) lists: 1.0000
* per-detection agreement (Jaccard of (frame, cell, class)): 1.0000 (both 2515, only float 0, only int 0)
* int16 head values bit-identical: 0.99801 (max |diff| 15)

## Float vs integer agreement: float32 fake-quant as trained (s_in*s_w/s_out multipliers)

* frames with identical detection lists (cell, class, score, w, h): 0.7790
* frames with identical (cell, class) lists: 0.9990
* per-detection agreement (Jaccard of (frame, cell, class)): 0.9992 (both 2514, only float 1, only int 1)
* int16 head values bit-identical: 0.95829 (max |diff| 23)

**GATE integer F1 >= 0.9: PASS** (F1 = 0.9418).
