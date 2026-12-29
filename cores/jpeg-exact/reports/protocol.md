# Frame-protocol / error-injection tests

STATUS bits: 8 early-EOL (short), 9 late-EOL (long), 10 missing-SOF, 11 mid-frame-SOF, 12 WIDTH/HEIGHT out of range. Each error frame is followed back-to-back by a good frame that must match Pillow.

| scenario | size | mode | q | injected | profile | seed | files (bytes) | result | failed checks |
|---|---|---|---|---|---|---|---|---|---|
| midsof_trunc_gray_64x64 | 64x64 | gray | 75 | trunc@1000 | 100 | 1 | [951, 401] | PASS |  |
| midsof_trunc_c444_17x23 | 17x23 | 444 | 90 | trunc@88 | 50 | 2 | [912, 944] | PASS |  |
| midsof_trunc_gray_9x1_lastpx | 9x1 | gray | 50 | trunc@8 | bursty | 3 | [347, 333] | PASS |  |
| midsof_trunc_gray_17x23_10lines | 17x23 | gray | 60 | trunc@170 | 10 | 13 | [476, 391] | PASS |  |
| short_gray_101x77 | 101x77 | gray | 50 | short@4050 | 90 | 4 | [2193, 1102] | PASS |  |
| short_c444_33x9_lastline | 33x9 | 444 | 75 | short@269 | 10 | 5 | [1021, 722] | PASS |  |
| short_gray_7x5_firstpx | 7x5 | gray | 25 | short@0 | bursty | 6 | [332, 334] | PASS |  |
| long_gray_17x23 | 17x23 | gray | 95 | long@51 | 100 | 7 | [481, 394] | PASS |  |
| long_c444_64x64_lastpx | 64x64 | 444 | 50 | long@4095 | bursty | 8 | [4120, 1225] | PASS |  |
| long_gray_1x8_w1 | 1x8 | gray | 75 | long@2 | 50 | 9 | [348, 341] | PASS |  |
| nosof_gray_8x8 | 8x8 | gray | 75 | nosof@0 | 100 | 10 | [352] | PASS |  |
| nosof_c444_40x24 | 40x24 | 444 | 25 | nosof@0 | bursty | 11 | [654] | PASS |  |
| multi_midsof_short_long_c444_16x16 | 16x16 | 444 | 85 | trunc@100, short@17, long@200 | 90 | 12 | [835, 770, 1017, 640] | PASS |  |
| badcfg_width2049_gray_17x23 | 17x23 | gray | 75 | WIDTH=2049 | bursty | 21 | [339] | PASS |  |
| softreset_midframe_gray_64x64 | 64x64 | gray | 75 | soft reset mid-frame | 10 | 22 | [401, 401] | PASS |  |
| softreset_midframe_c444_40x24 | 40x24 | 444 | 90 | soft reset mid-frame | bursty | 23 | [848, 848] | PASS |  |

16/16 scenarios pass.
