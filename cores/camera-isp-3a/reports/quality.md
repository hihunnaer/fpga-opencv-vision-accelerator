<!-- BEGIN quality -->
# Image quality of the golden twin

Reported, not gated. The RTL is bit-exact to the twin, so these numbers are the RTL's. PSNR over the frame minus a 4-pixel border, vs the ground-truth sRGB (`raw_synth`: scene at exposure 0.92 of full scale, noise-free, defect-free). Registers from each frame's JSON (WB = exact inverse illuminant gains, CCM = sensor CCM, BL).

## PSNR vs ground truth (synthetic frames)

| frame | noise+defects | PSNR MHC (dB) | PSNR bilinear (dB) | MHC - bilinear |
|---|---|---|---|---|
| icarus_cconly_160x120_RGGB_r10_6500K | yes | 26.33 | 27.71 | -1.38 |
| icarus_flower_160x120_RGGB_r10_4000K | yes | 27.94 | 25.95 | +1.99 |
| syn_astronaut_640x480_RGGB_r10_6500K | yes | 31.84 | 29.67 | +2.17 |
| syn_astronaut_640x480_RGGB_r10_6500K_clean | no | 33.10 | 30.29 | +2.81 |
| syn_astronaut_64x48_BGGR_r10_6500K | yes | 21.58 | 18.55 | +3.03 |
| syn_astronaut_64x48_GBRG_r10_6500K | yes | 21.84 | 18.73 | +3.10 |
| syn_astronaut_64x48_GRBG_r10_6500K | yes | 21.56 | 18.51 | +3.05 |
| syn_astronaut_64x48_RGGB_r10_6500K | yes | 21.76 | 18.66 | +3.10 |
| syn_cconly_640x480_BGGR_r10_4000K | yes | 31.44 | 32.68 | -1.24 |
| syn_cconly_640x480_GRBG_r10_2856K | yes | 31.48 | 32.72 | -1.24 |
| syn_cconly_640x480_RGGB_r10_6500K | yes | 31.33 | 32.61 | -1.28 |
| syn_chelsea_128x96_GBRG_r10_4000K | yes | 30.27 | 28.37 | +1.89 |
| syn_chelsea_640x480_BGGR_r12_4000K | yes | 36.06 | 35.80 | +0.26 |
| syn_china_1920x1080_BGGR_r10_6500K | yes | 34.17 | 33.03 | +1.14 |
| syn_china_640x480_GBRG_r10_4000K | yes | 24.82 | 21.97 | +2.85 |
| syn_coffee_1920x1080_RGGB_r12_2856K | yes | 34.49 | 35.89 | -1.40 |
| syn_coffee_320x240_GRBG_r10_2856K | yes | 27.67 | 26.42 | +1.25 |
| syn_colorchecker_1920x1080_RGGB_r12_6500K | yes | 32.09 | 31.67 | +0.42 |
| syn_colorchecker_640x480_BGGR_r12_6500K | yes | 28.56 | 28.00 | +0.56 |
| syn_colorchecker_640x480_GBRG_r10_4000K | yes | 28.38 | 27.76 | +0.62 |
| syn_colorchecker_640x480_GRBG_r10_2856K | yes | 28.32 | 27.81 | +0.51 |
| syn_colorchecker_640x480_RGGB_r10_6500K | yes | 28.40 | 27.78 | +0.62 |
| syn_colorchecker_640x480_RGGB_r10_6500K_clean | no | 29.04 | 28.25 | +0.79 |
| syn_flower_320x240_BGGR_r12_2856K | yes | 30.55 | 28.80 | +1.75 |
| syn_ramps_640x480_RGGB_r12_4000K | yes | 28.27 | 29.59 | -1.32 |
| syn_rocket_1280x720_GRBG_r10_6500K | yes | 33.76 | 33.78 | -0.02 |
| syn_slantededge_320x240_GRBG_r10_6500K | yes | 35.86 | 34.54 | +1.32 |
| syn_zoneplate_1920x1080_GBRG_r12_6500K | yes | 12.84 | 9.63 | +3.21 |
| syn_zoneplate_640x480_RGGB_r10_6500K | yes | 12.34 | 9.10 | +3.24 |
| syn_zoneplate_640x480_RGGB_r10_6500K_clean | no | 12.36 | 9.10 | +3.26 |

Mean over 30 frames: MHC 27.62 dB, bilinear 26.45 dB.

## CIEDE2000 on the 24 synthetic ColorChecker patches

Patch mean over the inner 50 % of each patch box (stored in the frame JSON), output sRGB vs ground-truth sRGB, `skimage.color.deltaE_ciede2000` (D65 Lab).

| frame | demosaic | mean dE00 | median | max | worst patch |
|---|---|---|---|---|---|
| icarus_cconly_160x120_RGGB_r10_6500K | MHC | 0.33 | 0.25 | 1.05 | black 2 |
| icarus_cconly_160x120_RGGB_r10_6500K | bilinear | 0.34 | 0.30 | 1.08 | black 2 |
| syn_cconly_640x480_BGGR_r10_4000K | MHC | 0.16 | 0.16 | 0.32 | blue flower |
| syn_cconly_640x480_BGGR_r10_4000K | bilinear | 0.16 | 0.17 | 0.31 | blue flower |
| syn_cconly_640x480_GRBG_r10_2856K | MHC | 0.16 | 0.16 | 0.31 | orange yellow |
| syn_cconly_640x480_GRBG_r10_2856K | bilinear | 0.16 | 0.15 | 0.28 | blue flower |
| syn_cconly_640x480_RGGB_r10_6500K | MHC | 0.17 | 0.17 | 0.29 | orange yellow |
| syn_cconly_640x480_RGGB_r10_6500K | bilinear | 0.16 | 0.16 | 0.26 | blue flower |
| syn_colorchecker_1920x1080_RGGB_r12_6500K | MHC | 0.14 | 0.15 | 0.24 | orange yellow |
| syn_colorchecker_1920x1080_RGGB_r12_6500K | bilinear | 0.14 | 0.14 | 0.24 | moderate red |
| syn_colorchecker_640x480_BGGR_r12_6500K | MHC | 0.16 | 0.17 | 0.26 | light skin |
| syn_colorchecker_640x480_BGGR_r12_6500K | bilinear | 0.16 | 0.16 | 0.26 | blue flower |
| syn_colorchecker_640x480_GBRG_r10_4000K | MHC | 0.18 | 0.19 | 0.36 | neutral 3.5 |
| syn_colorchecker_640x480_GBRG_r10_4000K | bilinear | 0.18 | 0.19 | 0.33 | neutral 3.5 |
| syn_colorchecker_640x480_GRBG_r10_2856K | MHC | 0.20 | 0.18 | 0.77 | blue sky |
| syn_colorchecker_640x480_GRBG_r10_2856K | bilinear | 0.19 | 0.17 | 0.76 | blue sky |
| syn_colorchecker_640x480_RGGB_r10_6500K | MHC | 0.17 | 0.17 | 0.41 | orange yellow |
| syn_colorchecker_640x480_RGGB_r10_6500K | bilinear | 0.17 | 0.16 | 0.36 | orange yellow |
| syn_colorchecker_640x480_RGGB_r10_6500K_clean | MHC | 0.23 | 0.01 | 1.18 | dark skin |
| syn_colorchecker_640x480_RGGB_r10_6500K_clean | bilinear | 0.23 | 0.01 | 1.18 | dark skin |

Per patch, `syn_colorchecker_640x480_RGGB_r10_6500K_clean` (noise-free), MHC:

| # | patch | GT sRGB | twin sRGB | dE00 |
|---|---|---|---|---|
| 1 | dark skin | (107, 76, 63) | (107, 77, 62) | 1.18 |
| 2 | light skin | (182, 140, 121) | (181, 140, 121) | 0.32 |
| 3 | blue sky | (91, 114, 147) | (91, 114, 147) | 0.00 |
| 4 | foliage | (81, 101, 62) | (80, 101, 63) | 0.47 |
| 5 | blue flower | (124, 119, 166) | (124, 119, 165) | 0.27 |
| 6 | bluish green | (96, 177, 159) | (96, 177, 159) | 0.00 |
| 7 | orange | (200, 118, 41) | (200, 118, 41) | 0.00 |
| 8 | purplish blue | (74, 85, 155) | (74, 85, 155) | 0.00 |
| 9 | moderate red | (181, 84, 92) | (181, 84, 92) | 0.00 |
| 10 | purple | (88, 56, 101) | (87, 55, 101) | 0.42 |
| 11 | yellow green | (147, 176, 59) | (147, 176, 59) | 0.00 |
| 12 | orange yellow | (210, 152, 42) | (210, 152, 42) | 0.00 |
| 13 | blue | (52, 56, 140) | (52, 56, 140) | 0.00 |
| 14 | green | (65, 138, 68) | (65, 138, 67) | 0.20 |
| 15 | red | (164, 50, 56) | (164, 50, 55) | 0.34 |
| 16 | yellow | (216, 186, 28) | (216, 186, 27) | 0.05 |
| 17 | magenta | (175, 80, 139) | (175, 80, 139) | 0.00 |
| 18 | cyan | (7, 124, 150) | (6, 124, 150) | 0.03 |
| 19 | white 9.5 | (228, 228, 227) | (228, 228, 227) | 0.00 |
| 20 | neutral 8 | (187, 187, 187) | (187, 187, 187) | 0.00 |
| 21 | neutral 6.5 | (150, 150, 150) | (150, 149, 150) | 0.94 |
| 22 | neutral 5 | (114, 114, 113) | (114, 114, 113) | 0.00 |
| 23 | neutral 3.5 | (79, 79, 79) | (80, 79, 79) | 0.62 |
| 24 | black 2 | (48, 48, 48) | (47, 48, 48) | 0.67 |

The GT here is the exposed scene (white = 0.92 linear), not the published values themselves. On this noise-free frame each patch is uniform, so the residual is pure fixed-point error: RAW10 quantisation (1 DN = 4 LSB at 12 bit), WB/CCM rounding and the 8-bit gamma; one code value on a dark patch is ~1 dE00.

## Bilinear vs MHC on the zone plate

PSNR per radial band of local frequency f = r / max(W,H) cycles/pixel (Nyquist = 0.5).

| frame | demosaic | f 0.0-0.1 | f 0.1-0.2 | f 0.2-0.3 | f 0.3-0.4 | f 0.4-0.5 | f 0.0-0.5 |
|---|---|---|---|---|---|---|---|
| syn_zoneplate_1920x1080_GBRG_r12_6500K | MHC | 29.57 | 20.41 | 13.85 | 13.34 | 9.86 | 13.14 |
| syn_zoneplate_1920x1080_GBRG_r12_6500K | bilinear | 27.46 | 16.08 | 10.33 | 8.60 | 7.63 | 9.81 |
| syn_zoneplate_640x480_RGGB_r10_6500K | MHC | 29.87 | 20.47 | 13.95 | 13.35 | 10.10 | 12.94 |
| syn_zoneplate_640x480_RGGB_r10_6500K | bilinear | 27.75 | 16.09 | 10.32 | 8.56 | 7.55 | 9.40 |
| syn_zoneplate_640x480_RGGB_r10_6500K_clean | MHC | 30.61 | 20.54 | 13.97 | 13.40 | 10.11 | 12.97 |
| syn_zoneplate_640x480_RGGB_r10_6500K_clean | bilinear | 28.20 | 16.11 | 10.33 | 8.57 | 7.55 | 9.40 |

## Integer twin vs float pipeline of the same stages

Float pipeline: BLC, same DPC decision with unrounded correction, WB x g/256, float MHC (own implementation from the paper) or float bilinear, float CCM, exact sRGB OETF; no intermediate rounding. PSNR(int, float) measures the cost of the fixed-point datapath; PSNR vs GT for both shows it is negligible next to demosaic/noise error.

| frame | demosaic | PSNR(int vs float) | PSNR(int vs GT) | PSNR(float vs GT) | max abs(int-float) |
|---|---|---|---|---|---|
| syn_astronaut_640x480_RGGB_r10_6500K | MHC | 57.88 | 31.84 | 31.86 | 2.08 |
| syn_astronaut_640x480_RGGB_r10_6500K | bilinear | 57.91 | 29.67 | 29.69 | 1.84 |
| syn_astronaut_640x480_RGGB_r10_6500K_clean | MHC | 58.55 | 33.10 | 33.11 | 2.12 |
| syn_astronaut_640x480_RGGB_r10_6500K_clean | bilinear | 58.54 | 30.29 | 30.30 | 1.88 |
| syn_cconly_640x480_BGGR_r10_4000K | MHC | 58.66 | 31.44 | 31.44 | 1.82 |
| syn_cconly_640x480_BGGR_r10_4000K | bilinear | 58.65 | 32.68 | 32.69 | 1.76 |
| syn_cconly_640x480_GRBG_r10_2856K | MHC | 58.66 | 31.48 | 31.49 | 2.00 |
| syn_cconly_640x480_GRBG_r10_2856K | bilinear | 58.64 | 32.72 | 32.73 | 1.80 |
| syn_cconly_640x480_RGGB_r10_6500K | MHC | 58.67 | 31.33 | 31.34 | 1.95 |
| syn_cconly_640x480_RGGB_r10_6500K | bilinear | 58.63 | 32.61 | 32.62 | 1.88 |
| syn_chelsea_640x480_BGGR_r12_4000K | MHC | 58.58 | 36.06 | 36.08 | 1.82 |
| syn_chelsea_640x480_BGGR_r12_4000K | bilinear | 58.54 | 35.80 | 35.83 | 1.75 |
| syn_china_640x480_GBRG_r10_4000K | MHC | 58.43 | 24.82 | 24.82 | 1.95 |
| syn_china_640x480_GBRG_r10_4000K | bilinear | 58.36 | 21.97 | 21.97 | 1.83 |
| syn_coffee_320x240_GRBG_r10_2856K | MHC | 57.79 | 27.67 | 27.68 | 1.97 |
| syn_coffee_320x240_GRBG_r10_2856K | bilinear | 57.51 | 26.42 | 26.42 | 1.86 |
| syn_colorchecker_640x480_BGGR_r12_6500K | MHC | 58.55 | 28.56 | 28.57 | 1.83 |
| syn_colorchecker_640x480_BGGR_r12_6500K | bilinear | 58.52 | 28.00 | 28.01 | 1.73 |
| syn_colorchecker_640x480_GBRG_r10_4000K | MHC | 58.57 | 28.38 | 28.38 | 1.83 |
| syn_colorchecker_640x480_GBRG_r10_4000K | bilinear | 58.56 | 27.76 | 27.76 | 1.78 |
| syn_colorchecker_640x480_GRBG_r10_2856K | MHC | 58.52 | 28.32 | 28.32 | 1.80 |
| syn_colorchecker_640x480_GRBG_r10_2856K | bilinear | 58.53 | 27.81 | 27.81 | 1.84 |
| syn_colorchecker_640x480_RGGB_r10_6500K | MHC | 58.56 | 28.40 | 28.40 | 1.93 |
| syn_colorchecker_640x480_RGGB_r10_6500K | bilinear | 58.56 | 27.78 | 27.78 | 1.91 |
| syn_colorchecker_640x480_RGGB_r10_6500K_clean | MHC | 58.07 | 29.04 | 29.05 | 1.16 |
| syn_colorchecker_640x480_RGGB_r10_6500K_clean | bilinear | 58.10 | 28.25 | 28.25 | 0.92 |
| syn_flower_320x240_BGGR_r12_2856K | MHC | 57.32 | 30.55 | 30.56 | 1.96 |
| syn_flower_320x240_BGGR_r12_2856K | bilinear | 56.95 | 28.80 | 28.82 | 2.11 |
| syn_ramps_640x480_RGGB_r12_4000K | MHC | 57.72 | 28.27 | 28.28 | 2.07 |
| syn_ramps_640x480_RGGB_r12_4000K | bilinear | 57.52 | 29.59 | 29.62 | 1.95 |
| syn_slantededge_320x240_GRBG_r10_6500K | MHC | 58.57 | 35.86 | 35.86 | 1.27 |
| syn_slantededge_320x240_GRBG_r10_6500K | bilinear | 58.61 | 34.54 | 34.54 | 1.37 |
| syn_zoneplate_640x480_RGGB_r10_6500K | MHC | 59.52 | 12.34 | 12.34 | 1.84 |
| syn_zoneplate_640x480_RGGB_r10_6500K | bilinear | 59.63 | 9.10 | 9.10 | 1.83 |
| syn_zoneplate_640x480_RGGB_r10_6500K_clean | MHC | 59.54 | 12.36 | 12.36 | 1.79 |
| syn_zoneplate_640x480_RGGB_r10_6500K_clean | bilinear | 59.63 | 9.10 | 9.10 | 1.80 |

Integer vs float: mean 58.43 dB, min 56.95 dB (an ideal 8-bit rounding of a uniform error gives 10log10(255^2*12) = 58.9 dB).

_Runtime: 26.9 s_
<!-- END quality -->

<!-- BEGIN awb -->
# Gray-world AWB firmware analysis

Firmware: `golden/awb_fw.py` (target = SumG*N_c / (Sum_c*N_G), u4.8, clamped to [256, 4095], G fixed at 256, update g += (t - g) >> 1). Statistics are pre-WB (post BLC + DPC) with AWB_DARK_THR = 64 < v < AWB_SAT_THR = 4000.

## Linear means of the 24 patches (equal-area ColorChecker-only scene)

* linear sRGB: R/G = **1.2479**, B/G = **0.8848** (spec expectation ~1.248 / ~0.885: confirmed)
* white-balanced camera space (inverse sensor CCM applied): R/G = 1.1286, B/G = 0.9077. Gray-world forces the *camera-space* means to be equal, so the fixed-point gains are the ideal ones times G/R = 0.8860 and G/B = 1.1017.

## Synthetic ColorChecker-only frames

| frame | ideal WB (R,G,B) | fixed point | ratio fp/ideal R, B | loop from 256: gains / iters | gray patches R/G, B/G at fixed point (CCM out) | gray dE00 at fp | gray dE00 at ideal |
|---|---|---|---|---|---|---|---|
| icarus_cconly_160x120_RGGB_r10_6500K | [545, 256, 366] | [464, 256, 403] | 0.851, 1.101 | [463, 256, 402] / 8 | 0.722, 1.108 | 7.91 (max 11.03) | 0.55 |
| syn_cconly_640x480_BGGR_r10_4000K | [457, 256, 492] | [398, 256, 529] | 0.871, 1.075 | [397, 256, 528] / 9 | 0.760, 1.082 | 7.01 (max 9.87) | 0.15 |
| syn_cconly_640x480_GRBG_r10_2856K | [376, 256, 674] | [333, 256, 707] | 0.886, 1.049 | [332, 256, 706] / 9 | 0.788, 1.044 | 6.30 (max 8.97) | 0.13 |
| syn_cconly_640x480_RGGB_r10_6500K | [545, 256, 366] | [466, 256, 403] | 0.855, 1.101 | [465, 256, 402] / 8 | 0.729, 1.118 | 7.80 (max 10.94) | 0.15 |

Gray-world on a ColorChecker-only scene is biased exactly as predicted: the chart's mean is reddish (R/G 1.25 in linear sRGB), so the firmware under-amplifies R and over-amplifies B; the gray patches come out blue-ish (R/G < 1, B/G > 1). The loop (starting at unity) converges in 8-9 frames, and ends 1 LSB *below* `awb_fw.fixed_point()` in every case: approaching from below, t - g = 1 gives a step of (1 >> 1) = 0. Harmless (0.3 %), but a firmware-in-the-loop check must accept -1 LSB.

## Real ColorChecker capture (Infinite-ISP, 2592x1536, BL 200)

| statistics region | mean R/G | mean B/G | fixed point (R,G,B) | vs gray-patch reference |
|---|---|---|---|---|
| whole frame (mostly white background) | 0.8025 | 0.3870 | [318, 256, 661] | 0.961, 0.884 |
| 24 patches only (chart-only) | 0.8818 | 0.3406 | [290, 256, 751] | 0.876, 1.004 |
| gray patches 19-23 (reference) | 0.7730 | 0.3420 | [331, 256, 748] | 1, 1 |

Gray-patch chromaticity at the CCM output (linear u12) with each WB, CCM identity and the Infinite-ISP Indoor1 CCM (Q10). Ideal R/G = B/G = 1.

| WB | CCM | gray R/G (mean over 6) | gray B/G | worst |1 - ratio| |
|---|---|---|---|---|
| whole-frame gray world [318, 256, 661] | identity | 0.960 | 0.895 | 0.123 |
| whole-frame gray world [318, 256, 661] | Infinite-ISP | 0.911 | 0.796 | 0.236 |
| chart-only gray world [290, 256, 751] | identity | 0.875 | 1.017 | 0.131 |
| chart-only gray world [290, 256, 751] | Infinite-ISP | 0.698 | 0.988 | 0.315 |
| gray-patch ref [331, 256, 748] | identity | 0.999 | 1.013 | 0.052 |
| gray-patch ref [331, 256, 748] | Infinite-ISP | 0.996 | 1.024 | 0.097 |

Whole-frame gray world (frame dominated by the white background) is within 4 % of the gray-patch reference on R but 12 % low on B (the background is not neutral and is vignetted). Chart-only statistics under-correct R by 12 %, as the synthetic chart-only frames predict (~11-15 %), but B is within 1 % instead of the predicted ~+10 %: the predicted bias depends on the camera-space means of the chart, i.e. on the real sensor's spectral response, which the synthetic inverse-CCM model only approximates.

_Runtime: 8.8 s_
<!-- END awb -->
