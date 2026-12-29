# Detection quality

1000 held-out test scenes (test digits only), 2501 GT digits. Weights: int4 (range ±7). THRESH = -181 (int16 logit domain = -0.707 logit), chosen on the validation scenes (train digits), never on the test set.

Matching: centre distance <= 8 px & same class, greedy one-to-one by score. mAP@0.5: VOC all-point AP per class, IoU>=0.5, mean over 10 classes; 'mAP' column uses all local maxima (no threshold), 'mAP@THRESH' only detections above THRESH.

| model | precision | recall | F1 | mAP@0.5 | mAP@0.5 @THRESH | TP / FP / FN |
|---|---|---|---|---|---|---|
| **integer (golden.run_network + golden.peaks)** | 0.8456 | 0.8105 | 0.8277 | 0.7727 | 0.7444 | 2027 / 370 / 474 |
| float fake-quant, float64 + exported M0/2^s (PyTorch) | 0.8456 | 0.8105 | 0.8277 | 0.7727 | 0.7444 | 2027 / 370 / 474 |
| float fake-quant, float32 as trained (PyTorch) | 0.8461 | 0.8109 | 0.8281 | 0.7717 | 0.7433 | 2028 / 369 / 473 |
| float, quantisers off (reference) | 0.7435 | 0.6897 | 0.7156 | 0.6566 | 0.6195 | 1725 / 595 / 776 |

Per-class AP@0.5 (integer): 0: 0.913, 1: 0.616, 2: 0.684, 3: 0.857, 4: 0.823, 5: 0.845, 6: 0.861, 7: 0.751, 8: 0.773, 9: 0.604

64-frame moving-digit video (integer model): P 0.9000 R 0.8906 F1 0.8953

## Float vs integer agreement: float64 fake-quant with exported M0/2^s

* frames with identical detection lists (cell, class, score, w, h): 1.0000
* frames with identical (cell, class) lists: 1.0000
* per-detection agreement (Jaccard of (frame, cell, class)): 1.0000 (both 2397, only float 0, only int 0)
* int16 head values bit-identical: 1.00000 (max |diff| 0)

## Float vs integer agreement: float32 fake-quant as trained (s_in*s_w/s_out multipliers)

* frames with identical detection lists (cell, class, score, w, h): 0.7750
* frames with identical (cell, class) lists: 0.9990
* per-detection agreement (Jaccard of (frame, cell, class)): 0.9992 (both 2396, only float 1, only int 1)
* int16 head values bit-identical: 0.96746 (max |diff| 24)

**GATE integer F1 >= 0.0: PASS** (F1 = 0.8277).
