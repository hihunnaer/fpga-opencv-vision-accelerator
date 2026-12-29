# v2.1: cost of slices (golden, QP 28)

Intra: 4 photos 320x240 (15 MB rows), all-intra.  P: 4 QCIF sequences (9 MB rows), the 11 P pictures of IDR + 11 P.  Bytes = slice NAL units; change vs one slice per picture.

| pictures | MB rows / slice | slices | CAVLC bytes | vs 1 slice | CABAC bytes | vs 1 slice | PSNR-Y dB |
|---|---|---|---|---|---|---|---|
| I | 15 | 1 | 41945 | +0.0 % | 39752 | +0.0 % | 37.12 |
| I | 5 | 3 | 42460 | +1.2 % | 40321 | +1.4 % | 37.10 |
| I | 3 | 5 | 43008 | +2.5 % | 40846 | +2.8 % | 37.11 |
| I | 2 | 8 | 43738 | +4.3 % | 41702 | +4.9 % | 37.09 |
| I | 1 | 15 | 45542 | +8.6 % | 43453 | +9.3 % | 37.08 |
| P | 9 | 1 | 31352 | +0.0 % | 20933 | +0.0 % | 37.71 |
| P | 5 | 2 | 32063 | +2.3 % | 22337 | +6.7 % | 37.71 |
| P | 3 | 3 | 32630 | +4.1 % | 23626 | +12.9 % | 37.71 |
| P | 2 | 5 | 33824 | +7.9 % | 25654 | +22.6 % | 37.68 |
| P | 1 | 9 | 36320 | +15.8 % | 28969 | +38.4 % | 37.70 |
