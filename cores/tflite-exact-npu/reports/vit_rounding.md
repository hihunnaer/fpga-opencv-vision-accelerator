# Net-ViT op arithmetic vs BUILTIN_REF (tensorflow-cpu 2.22.0)

Op-local: every op is fed REF's own input tensors (50 test images), and one-op models cut out of the real flatbuffer are driven with random int8 inputs (200 draws per op, 20 for CONV_2D). Mismatching output elements per rounding variant of MultiplyByQuantizedMultiplier (double = SRDHM + RoundingDivideByPOT, single = one 64-bit rounding shift). SOFTMAX / GELU / RSQRT do not use it (gemmlowp fixed point and interpreter LUTs).

| op | adopted | images: elements | double | single | random: elements | double | single |
|---|---|---|---|---|---|---|---|
| ADD | double | 234400 | 0 | 0 | 937600 | 0 | 0 |
| BATCH_MATMUL | double | 128000 | 0 | 436 | 512000 | 0 | 837 |
| CONV_2D | double | 38400 | 0 | 7 | 15360 | 0 | 8 |
| FULLY_CONNECTED | single | 538100 | 674 | 0 | 2152400 | 2805 | 0 |
| GELU | n/a | 153600 | 0 | 0 | 614400 | 0 | 0 |
| MEAN | double | 10400 | 0 | 1782 | 41600 | 0 | 2207 |
| MUL | double | 473600 | 0 | 3158 | 1894400 | 0 | 10568 |
| RESHAPE | n/a | 345600 | 0 | 0 | - | - | - |
| RSQRT | n/a | 4000 | 0 | 0 | 16000 | 0 | 0 |
| SOFTMAX | n/a | 51200 | 0 | 0 | 204800 | 0 | 0 |
| SUB | double | 192000 | 0 | 12 | 768000 | 0 | 2 |
| TRANSPOSE | n/a | 307200 | 0 | 0 | - | - | - |
