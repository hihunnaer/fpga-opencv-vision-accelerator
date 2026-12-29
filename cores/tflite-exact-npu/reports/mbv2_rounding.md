# MobileNetV2 op arithmetic vs BUILTIN_REF (tensorflow-cpu 2.22.0)

Op-local on 20 test images (each op fed REF's own inputs) and one-op models cut out of `models/net_mbv2.tflite` driven with random int8 inputs (20 draws per op). Mismatching output elements per MultiplyByQuantizedMultiplier rounding (double = SRDHM + RoundingDivideByPOT, single = one 64-bit rounding shift). Fused RELU6 clamps are included in the conv outputs.

| op class | adopted | images: elements | double | single | random: elements | double | single |
|---|---|---|---|---|---|---|---|
| ADD | double | 302400 | 0 | 0 | 302400 | 0 | 0 |
| CONV_2D k1 s1 | double | 6268320 | 0 | 23166 | 6268320 | 0 | 17162 |
| CONV_2D k3 s2 | double | 737280 | 0 | 493 | 737280 | 0 | 482 |
| DEPTHWISE_CONV_2D k3 s1 | double | 2715840 | 0 | 5869 | 2715840 | 0 | 6277 |
| DEPTHWISE_CONV_2D k3 s2 | double | 794880 | 0 | 1527 | 794880 | 0 | 1696 |
| FULLY_CONNECTED | single | 80 | 0 | 0 | 80 | 0 | 0 |
| MEAN | double | 25600 | 0 | 5047 | 25600 | 0 | 1165 |
