# G2/G3 RTL end-to-end

frames 302, raw windows 12008, final boxes 634, wall 643 s

| job | seed | in valid %% | out ready %% | frames | golden+OpenCV mismatches | stats mismatches | AXIS protocol |
|---|---|---|---|---|---|---|---|
| g2_s11 | 11 | 100 | 100 | 19 | 0 | 0 | ok |
| g2_s12 | 12 | 60 | 40 | 19 | 0 | 0 | ok |
| g2_s13 | 13 | 30 | 70 | 19 | 0 | 0 | ok |
| g2_s14 | 14 | 85 | 15 | 19 | 0 | 0 | ok |
| g2_s15 | 15 | 50 | 50 | 17 | 0 | 0 | ok |
| g3_stress_a | 21 | 40 | 30 | 28 | 0 | 0 | ok |
| g3_stress_b | 22 | 90 | 5 | 28 | 0 | 0 | ok |
| g2_variants | 31 | 70 | 70 | 18 | 0 | 0 | ok |
| g2_stream_e2c2 | 51 | 75 | 60 | 29 | 0 | 0 | ok |
| g2_stream_e4c2 | 52 | 95 | 30 | 29 | 0 | 0 | ok |
| g2_e4c1 | 53 | 60 | 60 | 34 | 0 | 0 | ok |
| g2_e4c2 | 54 | 60 | 60 | 33 | 0 | 0 | ok |
| g2_640 | 41 | 60 | 60 | 10 | 0 | 0 | ok |

totals: golden mismatch 0, OpenCV raw mismatch 0, OpenCV final mismatch 0, stats mismatch 0, protocol failures 0
