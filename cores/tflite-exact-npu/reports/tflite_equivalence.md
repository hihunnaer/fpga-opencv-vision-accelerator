# int_ref vs TFLite BUILTIN_REF (tensorflow-cpu 2.22.0)

| program | test images | logits compared | logit mismatches | class mismatches | intermediate tensors (images) | elements | mismatches | REF top-1 | tied maxima |
|---|---|---|---|---|---|---|---|---|---|
| Net-M (MNIST) | 2000 | 20000 | 0 | 0 | 350 (50) | 681300 | 0 | 98.75% | 2 |
| Net-W (synthetic wafer) | 2000 | 18000 | 0 | 0 | 250 (50) | 588450 | 0 | 98.85% | 20 |
| Net-M-wide 16-32-32 (MNIST, stretch) | 2000 | 20000 | 0 | 0 | 350 (50) | 1269300 | 0 | 98.90% | 5 |
| Net-DS depthwise-separable + residual ADD (MNIST, v1.4) | 2000 | 20000 | 0 | 0 | 350 (50) | 1294100 | 0 | 98.10% | 11 |
| Net-ViT tiny Vision Transformer (MNIST, v2.0) | 2000 | 20000 | 0 | 0 | 4200 (50) | 2476500 | 0 | 97.35% | 1 |
| Net-MBV2 MobileNetV2 0.35 96x96 RGB (synthetic shapes, v2.1) | 1000 | 4000 | 0 | 0 | 3200 (50) | 27111000 | 0 | 96.10% | 4 |
| Net-MBV3 MobileNetV3-Small 0.75 96x96 RGB (synthetic shapes, v2.2) | 1000 | 4000 | 0 | 0 | 5400 (50) | 21354400 | 0 | 98.90% | 2 |
