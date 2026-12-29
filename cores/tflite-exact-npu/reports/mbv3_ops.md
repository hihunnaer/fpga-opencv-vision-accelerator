# v2.2 new operators vs BUILTIN_REF (random quantization, extreme scales / zero points)

| op | cases | elements | mismatches | refused by TFLite (Prepare) | skipped: int32 overflow inside TFLite |
|---|---|---|---|---|---|
| HARD_SWISH | 1000 | 318,904 | 0 | 64 | 0 |
| MEAN | 1000 | 32,867 | 0 | 0 | 0 |
| MUL | 1000 | 4,840,669 | 0 | 0 | 3 |
