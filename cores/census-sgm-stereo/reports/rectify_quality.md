# v2.0: raw pair -> rectification -> disparity (RTL output, Motorcycle, D=64, P1/P2 = 4/24)

RTL rectified pair vs cv2.remap: 0 mismatches. RTL disparity vs golden: 0 mismatches.
Vertical misalignment of the raw pair: mean 9.42 px, max 17.87 px.

| bad-2 % (invalid = bad) | unrectified | RTL rectified | original rectified pair |
|---|---:|---:|---:|
| main mask (GT known, x >= 64) | 93.88 | 12.05 | 10.3 |
| common mask (source pixels inside both raw images) | 93.89 | 11.26 | 10.34 |
| main mask, 3x3 median | 93.68 | 11.13 | 9.61 |

Fairer scores for the unrectified pair: against the true horizontal offset in the raw left frame 89.13 % (42.1 % of those offsets lie above the 0..63 search range); after the best constant shift of the right image (dx = 18, dy = 9, picked with the ground truth) **64.32 %**. That last number is what rotation and distortion alone cost.

Sensitivity, original pair with the right image shifted down by v px, bad-2 on the main mask: 0.5 px -> 13.87 %, 1 px -> 32.3 %, 2 px -> 68.94 %, 4 px -> 79.21 %.

The raw pair is synthetic: the rectified Motorcycle pair is pushed through the inverse camera model with bicubic sampling, so the rectified input is resampled twice compared with the original (mean |difference| 1.99 / 1.94 grey levels, left / right).
