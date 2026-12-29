# GATE: golden vs FFmpeg oracle (full)

**Result: PASS**  (wall 45.5 s on 4 workers, PyAV 19.0.2)

| metric | value |
|---|---|
| streams | 318 |
| frames | 1572 |
| mbs | 134440 |
| mismatching_streams | 0 |
| range_bad | 0 |
| pcm | 1282 |
| plane_zero_res | 3372 |
| bytes | 12582473 |
| cpu_enc_s | 178.1 |
| cpu_dec_s | 1.7 |

## Checks

- OK  frames>=300
- OK  all_jobs_ran
- OK  zero_mismatch
- OK  range_ok_all_mbs
- OK  level_reparse_ok
- OK  required_qps_covered
- OK  sizes_16x16_and_640x480
- OK  all_images_covered

## Coverage of content

Frames by size: 640x480: 56, 176x144: 196, 320x240: 112, 80x48: 156, 208x112: 26, 48x32: 156, 64x48: 636, 240x16: 26, 16x16: 156, 16x128: 26, 128x16: 26

Frames by QP: 0: 213, 1: 12, 2: 3, 3: 3, 4: 11, 5: 3, 6: 3, 7: 9, 8: 3, 9: 3, 10: 218, 11: 3, 12: 3, 13: 12, 14: 3, 15: 3, 16: 3, 17: 12, 18: 3, 19: 3, 20: 12, 21: 3, 22: 218, 23: 3, 24: 3, 25: 14, 26: 3, 27: 3, 28: 239, 29: 3, 30: 3, 31: 12, 32: 3, 33: 11, 34: 3, 35: 3, 36: 228, 37: 3, 38: 3, 39: 3, 40: 9, 41: 3, 42: 3, 43: 3, 44: 9, 45: 3, 46: 3, 47: 11, 48: 3, 49: 3, 50: 9, 51: 214

Images: astronaut, brick, camera, checker, checker1, checker16, checker1_bw, checker4, chelsea, china, coffee, flat0, flat128, flat255, flat_color, flower, grad_diag, grad_h, grad_v, grass, gravel, noise, noise_mixed, noise_yuv, page, pan, rocket, text

## Mode histograms (non-PCM MBs, all streams incl. forced sub-test)

Luma I16x16: DC: 32780, H: 26335, V: 56158, Plane: 17885

Chroma: DC: 88852, Plane: 14100, V: 14080, H: 16126

CBP (luma 0/15, chroma 0/1/2): 0,0: 38319, 0,1: 4366, 0,2: 13125, 15,0: 36868, 15,1: 4023, 15,2: 36457

## Forced-mode sub-test

Every luma x chroma intra mode combination forced from outside (other modes reported unavailable whenever the forced one is available); all decoded bit-exactly by FFmpeg.

frames: 480, mbs: 5512, forced_mode_used: 3349, combo_LV_CDC: 30, combo_LV_CH: 30, combo_LV_CV: 30, combo_LV_CPlane: 30, combo_LH_CDC: 30, combo_LH_CH: 30, combo_LH_CV: 30, combo_LH_CPlane: 30, combo_LDC_CDC: 30, combo_LDC_CH: 30, combo_LDC_CV: 30, combo_LDC_CPlane: 30, combo_LPlane_CDC: 30, combo_LPlane_CH: 30, combo_LPlane_CV: 30, combo_LPlane_CPlane: 30

## CAVLC syntax coverage

| table | hit / possible | hit / possible (TotalCoeff<=15, i.e. reachable by AC blocks) |
|---|---|---|
| coeff_token 0<=nC<2 | 62 / 62 | 58 / 58 |
| coeff_token 2<=nC<4 | 62 / 62 | 58 / 58 |
| coeff_token 4<=nC<8 | 62 / 62 | 58 / 58 |
| coeff_token 8<=nC | 62 / 62 | 58 / 58 |
| coeff_token nC=-1 (chroma DC) | 14 / 14 | 14 / 14 |
| total_zeros | 135 / 135 | |
| chroma_dc_total_zeros | 9 / 9 | |
| run_before | 42 / 42 | |

Missing entries:


level_prefix histogram: {'0': 3624702, '1': 2282250, '2': 1234669, '3': 794113, '4': 472582, '5': 301656, '6': 217641, '7': 181745, '8': 126754, '9': 111558, '10': 60562, '11': 50057, '12': 39164, '13': 96075, '14': 46921, '15': 626747}

level_prefix 14 escapes (suffixLength 0): 19309

level_prefix 15 escapes: suffixLength 0: 130828, suffixLength>0: 495919 (by suffixLength {'0': 130828, '1': 143471, '2': 183070, '3': 72698, '4': 88236, '5': 4483, '6': 3961})

suffixLength histogram (per coded level): {'0': 774798, '1': 2510127, '2': 2069272, '3': 1609352, '4': 1188588, '5': 1061182, '6': 1053877}

independent level re-parse errors: 0

blocks coded: {'luma_dc': 133158, 'ac': 1634224, 'chroma_dc': 115942}
