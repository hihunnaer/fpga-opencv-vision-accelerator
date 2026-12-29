# v2.0 feasibility probe: tiny ViT on the TFLite-exact contract

Config: 7x7 patches (16 tokens), dim 48, 2 encoder blocks, 2 heads, MLP ratio 2, GELU, global average pooling.
Trained on the 8,000-image MNIST split for 40 epochs with ±2 px shifts and cosine LR. Converted with the repo's pinned
TF 2.22.0 full-int8 settings (int8 in/out, representative dataset of 500 training images).

| variant | float acc | converts | float / Flex / custom ops | BUILTIN_REF runs | int8 REF acc |
|---|---|---|---|---|---|
| keras `LayerNormalization` (dim 32, 8 epochs) | 91.70% | yes | **5 x DEQUANTIZE→SQUARE(float)→QUANTIZE** | yes | 91.40% |
| hand LN with `d*d` (MUL) (dim 32, 20 epochs) | 93.10% | yes | **none** (tensor types INT8, INT32 only) | yes | 93.20% |
| **hand LN with `d*d`, dim 48, 40 epochs + shifts (adopted)** | **97.25%** | yes | **none** | yes | **97.05%** |

Decision: keep LayerNorm, but write it by hand with MUL instead of SQUARE (the first option in the plan's list of
fallbacks). The keras layer emits SQUARE, which the int8 converter leaves in float. RMSNorm, BatchNorm folding
and LN-free residuals were not needed.

Op histogram of the adopted model (84 ops): FULLY_CONNECTED 13, MUL 13, ADD 11, MEAN 11, RESHAPE 9, TRANSPOSE 8,
SUB 5, RSQRT 5, BATCH_MATMUL 4, SOFTMAX 2, GELU 2, CONV_2D 1 (7x7 stride 7 patch embedding).

New for the NPU (v2.0): BATCH_MATMUL (Q·Kᵀ, A·V), SOFTMAX, GELU, RSQRT, MEAN, SUB, MUL, TRANSPOSE, and the 7x7/7 patch
embedding, which maps to a loader layout plus a 1x1 layer with Cin = 49. FULLY_CONNECTED runs per token
(M = 16) on the existing array. ADD and RESHAPE exist already.

Model file: build/vit/vit_probe_lnmul_d48.tflite. It is not committed; the v2.0 training script will regenerate it.
