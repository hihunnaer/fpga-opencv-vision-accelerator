# G1: golden model vs OpenCV oracle

- OpenCV 4.14.0 (cv2.setNumThreads(1)), numpy 2.5.5, Python 3.13.18
- cascade: haarcascade_frontalface_default.xml sha256 0f7d4527844eb514d4a4948e822da90fbb16a34a0bbbbc6adc6498747a5aafb0
- dataset: haarexact.dataset (src hash b2a7b03f794b), 300 images each at 320x240 and 640x480, + stress frames
- total runtime: 1420.7 s on 4 workers
- overall: **PASS (0 mismatches)**

| check | cases | items compared | mismatches | negative controls (must be > 0 where meaningful) | runtime s |
|---|---:|---:|---:|---|---:|
| g1_resize | 600 | 661260000 | 0 | INTER_LINEAR (images differing): 590; INTER_AREA (images differing): 590; INTER_NEAREST (images differing): 590; cascaded (images differing): 590 | 19.0 |
| g1_raw | 644 | 30608 | 0 | no clipping (images differing): 142; x,y * double factor (images differing): 2; win size 24 * double factor (images differing): 0 | 709.2 |
| g1_group | 3587 | 134485 | 0 | avg by int division (cases differing): 2591; avg in double (cases differing): 16; no inner-rect filter (cases differing): 501; n2 >= max(3,n1) (cases differing): 71; similar strict < (cases differing): 25 | 4.1 |
| g1_e2e | 2300 | 23922 | 0 | clip before group (default cases differing): 42; no final clip (default cases differing): 0; minNeighbors 2 (default cases differing): 56 | 543.6 |
| g1_grid | 301 | 8985200 | 0 | step >: 31; no stripe limit: 46; W' floor: 159 | 9.1 |
| g1_probe_variance | 1444 | 3685890 | 0 | std>=10: 4; nf>0: 719; float rule 484*vnf<0.1 (should be 0): 0 | 10.3 |
| g1_probe_stump_bits | 11 | 3580417821 | 0 | <= instead of <: 53693; value in double: 20; thr*sqrt(nf): 20; vnf float32 math: 12; vnf unrounded (double): 12 | 124.6 |

## Notes

- **g1_resize**: items = output pixels over 17100 (image, scale) resizes; mismatching resizes: 0
- **g1_raw**: cases = 600 dataset images + 44 stress frames; items = raw windows; mismatches = images whose ordered raw list differs
- **g1_group**: items = input rectangles; case kinds {'syn': 2000, 'empty': 2, 'single': 2, 'two': 1, 'ident': 1, 'raw': 1581}; output groups compared: 27162
- **g1_e2e**: 644 default-parameter cases (raw from cache/recomputed) + 1656 variant cases on 60 images + tiny frames (6 scaleFactor, 17 min/max combos; 490 cases use the no-scale fallback); items = output rects compared
- **g1_grid**: items = windows compared (accept-all cascade); 22772945 grid positions, 13787745 variance-rejected; mismatches/neg = failing cases
- **g1_probe_variance**: 54 designed 24x24 windows with exact nf in [23425560, 23425660] (18 distinct nf = all 18 values achievable in that range: S^2 = -nf mod 484 and Q = S mod 2; nf=23425600 present: True; 724 pass), plus 1 window for each of the 1389 achievable nf in [23421600, 23429600]; + mosaic 576x5808 of all of them on flat 128: 3684447 windows compared (equal: True)
- **g1_probe_stump_bits**: items = stump decisions (windows x 2913 stumps, 61 groups of 48) on photo_astronaut@640x480, photo_astronaut@320x240, photo_coffee@320x240, photo_camera@320x240, photo_chelsea@320x240, photo_rocket@320x240, lowc_face_std10.1@320x240, scene_000@320x240, scene_001@320x240, scene_002@320x240, noise_blurred_1@320x240; window lists of all 61 group cascades equal to golden (rect list mismatches: 0); all stumps covered: True; decision bits = 1: 1797019455; mismatch 0 also confirms vnf = float32(1/sqrt(double nf))
