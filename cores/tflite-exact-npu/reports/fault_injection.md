# Weight-SRAM bit-flip injection (Net-M, RTL Variant B, loaded over AXI4-Lite)

100 trials x 200 test images; each trial flips the same 32 random weight bytes either at bit 7 (sign) or bit 0 (LSB). Clean accuracy on these images: 98.00%.

| flipped bit | mean accuracy | worst trial | mean drop (pts) | worst drop (pts) | trials with any drop |
|---|---|---|---|---|---|
| bit 7 (sign) | 97.29% | 76.00% | 0.71 | 22.00 | 49 / 100 |
| bit 0 (LSB) | 98.00% | 98.00% | -0.00 | 0.00 | 0 / 100 |

A sign-bit flip in two's complement changes a weight by 128 (e.g. +3 -> -125), an LSB flip by 1. Per-word parity (1 bit per 64-bit WSRAM word, detect-only) would flag every single flip; SEC-DED (8 bits / 64) would correct it — the table is the argument for spending that EBR width.
