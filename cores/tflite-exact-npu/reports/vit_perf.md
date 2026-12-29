# Net-ViT vs CNN programs: cycles and array utilization (Variant B, same bitstream)

| program | cycles / inference | source | CONV / FC / 1x1 (MAC array) | depthwise (MAC array) | max-pool | attention Q·Kᵀ, A·V (WCOPY + MAC) | softmax (VPU) | LayerNorm, residual, GELU (VPU) |
|---|---|---|---|---|---|---|---|---|
| Net-M | 10,879 | RTL PERF_LAYER | 9,535 | 0 | 1,344 | 0 | 0 | 0 |
| Net-DS | 12,111 | RTL PERF_LAYER | 5,708 | 3,606 | 1,976 | 0 | 0 | 821 |
| Net-ViT | 27,625 | RTL PERF_LAYER | 13,430 | 0 | 0 | 3,756 | 3,360 | 7,079 |

| MAC layer group | utilization |
|---|---|
| Net-M CONV/FC | 83.7% |
| Net-DS CONV/FC | 46.8% |
| ViT patch embed | 65.5% |
| ViT FC (per token) | 73.6% |
| ViT Q·Kᵀ + A·V | 20.4% |

Q·Kᵀ of one head (16x24x16 = 6,144 MACs): 270 cycles -> 35.6% of 64 x cycles (the WCOPY copy is a separate layer).
