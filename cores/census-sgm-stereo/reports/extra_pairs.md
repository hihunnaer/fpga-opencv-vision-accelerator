# Stretch 4: more real pairs (RTL output, D=64 PATHS=4, P1/P2 = 4/24 tuned on Motorcycle only)

Source: opencv_extra `testdata/cv/stereomatching/datasets` (Middlebury 2001/2003, quarter size); not redistributed. Mask: GT known & x >= 64. `all` = invalid counted bad; `valid` = on the method's own valid pixels. SGBM = OpenCV StereoSGBM(0, 64, 5, P1=200, P2=800) with its default uniqueness/LR. gamma = right camera `round(255*(g/255)**0.5)`.

| pair | size | GT>63 % | RTL==golden | RTL bad-2 all | RTL+median | SGBM all / valid (inv %) | RTL gamma | SGBM gamma all / valid |
|---|---|---:|---|---:|---:|---:|---:|---:|
| barn2 | 430x381 | 0.0 | 0 mismatch | 3.14 | 2.35 | 3.77 / 2.48 (1.32) | 3.22 | 25.7 / 11.86 |
| bull | 433x381 | 0.0 | 0 mismatch | 1.62 | 1.13 | 1.77 / 1.71 (0.06) | 1.64 | 15.46 / 6.95 |
| cones | 450x375 | 0.0 | 0 mismatch | 5.9 | 5.44 | 7.83 / 5.84 (2.12) | 5.92 | 40.5 / 23.81 |
| poster | 435x383 | 0.0 | 0 mismatch | 3.83 | 2.81 | 3.91 / 2.37 (1.58) | 3.99 | 21.08 / 11.17 |
| sawtooth | 434x380 | 0.0 | 0 mismatch | 3.17 | 2.85 | 3.79 / 2.7 (1.13) | 3.19 | 23.15 / 12.06 |
| teddy | 450x375 | 0.0 | 0 mismatch | 9.44 | 8.79 | 11.1 / 8.91 (2.41) | 9.7 | 43.2 / 28.74 |
| tsukuba | 384x288 | 0.0 | 0 mismatch | 7.82 | 6.67 | 6.57 / 5.33 (1.3) | 7.86 | 53.94 / 37.0 |
| venus | 434x383 | 0.0 | 0 mismatch | 3.17 | 1.91 | 1.93 / 1.41 (0.52) | 3.23 | 26.27 / 13.24 |
| **mean** | | | | **4.76** | 3.99 | 5.08 / 3.84 | 4.84 | 31.16 / 18.1 |

RTL == golden on all 24 frames: **True** (total pixel mismatches 0).
