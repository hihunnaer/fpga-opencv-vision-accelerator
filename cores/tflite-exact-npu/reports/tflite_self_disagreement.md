# TFLite disagrees with itself (tensorflow-cpu 2.22.0)

All logits compared against the BUILTIN_REF reference kernels.

| program | resolver | logits differing | max abs diff (LSB) | argmax changes |
|---|---|---|---|---|
| Net-M (MNIST) | AUTO (XNNPACK) | 579 / 20000 | 1 | 0 |
| Net-M (MNIST) | BUILTIN_WITHOUT_DEFAULT_DELEGATES | 13 / 20000 | 1 | 0 |
| Net-M (MNIST) | golden/int_ref.py (this repo) | 0 / 20000 | 0 | 0 |
| Net-W (synthetic wafer) | AUTO (XNNPACK) | 77 / 18000 | 1 | 0 |
| Net-W (synthetic wafer) | BUILTIN_WITHOUT_DEFAULT_DELEGATES | 3 / 18000 | 1 | 0 |
| Net-W (synthetic wafer) | golden/int_ref.py (this repo) | 0 / 18000 | 0 | 0 |
| Net-M-wide 16-32-32 (MNIST, stretch) | AUTO (XNNPACK) | 691 / 20000 | 1 | 0 |
| Net-M-wide 16-32-32 (MNIST, stretch) | BUILTIN_WITHOUT_DEFAULT_DELEGATES | 13 / 20000 | 1 | 0 |
| Net-M-wide 16-32-32 (MNIST, stretch) | golden/int_ref.py (this repo) | 0 / 20000 | 0 | 0 |
| Net-DS depthwise-separable + residual ADD (MNIST, v1.4) | AUTO (XNNPACK) | 376 / 20000 | 1 | 0 |
| Net-DS depthwise-separable + residual ADD (MNIST, v1.4) | BUILTIN_WITHOUT_DEFAULT_DELEGATES | 53 / 20000 | 1 | 0 |
| Net-DS depthwise-separable + residual ADD (MNIST, v1.4) | golden/int_ref.py (this repo) | 0 / 20000 | 0 | 0 |
| Net-ViT tiny Vision Transformer (MNIST, v2.0) | AUTO (XNNPACK) | 17164 / 20000 | 19 | 15 |
| Net-ViT tiny Vision Transformer (MNIST, v2.0) | BUILTIN_WITHOUT_DEFAULT_DELEGATES | 7537 / 20000 | 5 | 1 |
| Net-ViT tiny Vision Transformer (MNIST, v2.0) | golden/int_ref.py (this repo) | 0 / 20000 | 0 | 0 |
| Net-MBV2 MobileNetV2 0.35 96x96 RGB (synthetic shapes, v2.1) | AUTO (XNNPACK) | 1813 / 4000 | 9 | 7 |
| Net-MBV2 MobileNetV2 0.35 96x96 RGB (synthetic shapes, v2.1) | BUILTIN_WITHOUT_DEFAULT_DELEGATES | 1579 / 4000 | 5 | 3 |
| Net-MBV2 MobileNetV2 0.35 96x96 RGB (synthetic shapes, v2.1) | golden/int_ref.py (this repo) | 0 / 4000 | 0 | 0 |
| Net-MBV3 MobileNetV3-Small 0.75 96x96 RGB (synthetic shapes, v2.2) | AUTO (XNNPACK) | 2157 / 4000 | 8 | 2 |
| Net-MBV3 MobileNetV3-Small 0.75 96x96 RGB (synthetic shapes, v2.2) | BUILTIN_WITHOUT_DEFAULT_DELEGATES | 2412 / 4000 | 10 | 6 |
| Net-MBV3 MobileNetV3-Small 0.75 96x96 RGB (synthetic shapes, v2.2) | golden/int_ref.py (this repo) | 0 / 4000 | 0 | 0 |
