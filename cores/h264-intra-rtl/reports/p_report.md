# P pictures (Stretch 6) -- golden model

176x144, 12 pictures, QP [22, 26, 30, 34, 38]; every stream decoded by FFmpeg == golden output.

| sequence | QP | all-intra bytes / PSNR-Y | IDR+P bytes / PSNR-Y | bytes saved at equal QP |
|---|---|---|---|---|
| pan | 22 | 71493 / 41.33 dB | 10038 / 41.87 dB | 86 % |
| pan | 26 | 51563 / 38.44 dB | 6926 / 38.94 dB | 87 % |
| pan | 30 | 37416 / 35.73 dB | 4949 / 36.15 dB | 87 % |
| pan | 34 | 27006 / 33.11 dB | 3569 / 33.52 dB | 87 % |
| pan | 38 | 18543 / 30.37 dB | 2463 / 30.73 dB | 87 % |
| moving | 22 | 72340 / 43.67 dB | 35813 / 43.70 dB | 50 % |
| moving | 26 | 53263 / 41.06 dB | 27117 / 41.20 dB | 49 % |
| moving | 30 | 40349 / 39.78 dB | 21233 / 39.74 dB | 47 % |
| moving | 34 | 30428 / 37.33 dB | 16823 / 36.96 dB | 45 % |
| moving | 38 | 22946 / 34.03 dB | 13581 / 33.83 dB | 41 % |

BD-rate (PSNR-Y) of IDR+P vs all-intra: pan -87 %, moving -46 % (the curves overlap only partly, so the BD numbers are indicative; the equal-QP rows are exact).

![P vs intra](p_report.png)
