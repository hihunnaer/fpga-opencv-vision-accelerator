# v4.1 golden: progressive encoder == libjpeg-turbo (P1, P2)

| reference | files | byte-exact | modes | with DRI |
|---|---|---|---|---|
| pillow progressive | 1200 | 1200/1200 | 420 300, 422 300, 444 300, gray 300 | 290 |
| opencv progressive | 400 | 400/400 | 411 66, 420 67, 422 67, 440 66, 444 67, gray 67 | 271 |

| P2 stress | whole file | early EOBRUN (buffered bits > 937) | forced EOBRUN (0x7FFF) |
|---|---|---|---|
| corr bits: ramp 512x512 gray q98 (pillow) | exact | 4 | 0 |
| EOBRUN 0x7FFF: flat 77 2048x1024 gray q75 (pillow) | exact | 0 | 4 |
| EOBRUN 0x7FFF: flat 4096x512 4:4:4 q75 (pillow) | exact | 0 | 8 |
| corr bits: smooth 1024x768 gray q95 (pillow) | exact | 0 | 0 |
| EOBRUN 0x7FFF: flat 2048x2048 4:2:0 q75, DRI 64 (opencv) | exact | 0 | 0 |

Overall: **PASS** (14.2 s)
