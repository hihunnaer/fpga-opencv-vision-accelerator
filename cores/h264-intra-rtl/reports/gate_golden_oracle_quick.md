# GATE: golden vs FFmpeg oracle (quick)

**Result: PASS**  (wall 3.2 s on 4 workers, PyAV 19.0.2)

| metric | value |
|---|---|
| streams | 36 |
| frames | 386 |
| mbs | 6300 |
| mismatching_streams | 0 |
| range_bad | 0 |
| pcm | 355 |
| plane_zero_res | 109 |
| bytes | 904922 |
| cpu_enc_s | 12.2 |
| cpu_dec_s | 0.2 |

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

Frames by size: 176x144: 24, 640x480: 2, 48x32: 156, 48x48: 48, 16x16: 156

Frames by QP: 0: 66, 10: 65, 22: 65, 28: 66, 36: 62, 51: 62

Images: astronaut, brick, camera, checker1, checker16, checker1_bw, checker4, chelsea, china, coffee, flat0, flat128, flat255, flat_color, flower, grad_diag, grad_h, grad_v, grass, gravel, noise, noise_mixed, noise_yuv, page, rocket, text

## Mode histograms (non-PCM MBs, all streams incl. forced sub-test)

Luma I16x16: DC: 1970, H: 1430, Plane: 729, V: 1816

Chroma: DC: 4148, H: 661, V: 625, Plane: 511

CBP (luma 0/15, chroma 0/1/2): 0,0: 1462, 0,1: 181, 0,2: 243, 15,0: 2049, 15,1: 63, 15,2: 1947

## Forced-mode sub-test

Every luma x chroma intra mode combination forced from outside (other modes reported unavailable whenever the forced one is available); all decoded bit-exactly by FFmpeg.

frames: 48, mbs: 417, forced_mode_used: 232, combo_LV_CDC: 3, combo_LV_CH: 3, combo_LV_CV: 3, combo_LV_CPlane: 3, combo_LH_CDC: 3, combo_LH_CH: 3, combo_LH_CV: 3, combo_LDC_CDC: 3, combo_LH_CPlane: 3, combo_LDC_CH: 3, combo_LDC_CV: 3, combo_LPlane_CDC: 3, combo_LPlane_CH: 3, combo_LDC_CPlane: 3, combo_LPlane_CV: 3, combo_LPlane_CPlane: 3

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


level_prefix histogram: {'0': 247010, '1': 152992, '2': 84985, '3': 49276, '4': 29885, '5': 20207, '6': 13507, '7': 10050, '8': 7443, '9': 5976, '10': 4859, '11': 4370, '12': 3221, '13': 3235, '14': 3821, '15': 41299}

level_prefix 14 escapes (suffixLength 0): 1452

level_prefix 15 escapes: suffixLength 0: 3616, suffixLength>0: 37683 (by suffixLength {'0': 3616, '1': 12659, '2': 12915, '3': 7601, '4': 3390, '5': 451, '6': 667})

suffixLength histogram (per coded level): {'0': 32492, '1': 154489, '2': 143394, '3': 109218, '4': 85777, '5': 66195, '6': 90571}

independent level re-parse errors: 0

blocks coded: {'luma_dc': 5945, 'ac': 82464, 'chroma_dc': 4868}
