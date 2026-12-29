# Encoder RTL -> decoder RTL round trip

Encoder harness output (out_0.jpg) streamed into the decoder harness; reference = np.asarray(PIL.Image.open(those bytes)).

| case | group | mode | size | q/table | jpg bytes | enc == golden | dec profile | match | first diff | dec cycles | symbols |
|---|---|---|---|---|---|---|---|---|---|---|---|
| gray_astronaut_1x1_q75 | gray | gray | 1x1 | q75 | 332 | yes | 100 | yes |  | 530 | 2 |
| gray_camera_8x8_q95 | gray | gray | 8x8 | q95 | 375 | yes | bursty | yes |  | 849 | 50 |
| gray_checker_64x64_q25 | gray | gray | 64x64 | q25 | 1242 | yes | 50 | yes |  | 9123 | 960 |
| gray_checker_269x259_q65 | gray | gray | 269x259 | q65 | 28094 | yes | 90 | yes |  | 80168 | 19889 |
| gray_text_640x480_q50 | gray | gray | 640x480 | q50 | 27872 | yes | 10 | yes |  | 3082019 | 45407 |
| rqt_astronaut_9x1_rq14u | rqt | gray | 9x1 | rq14u | 333 | yes | 100 | yes |  | 576 | 4 |
| rqt_coffee_17x23_rq6u | rqt | gray | 17x23 | rq6u | 349 | yes | bursty | yes |  | 1437 | 33 |
| rqt_coffee_64x64_rq15u | rqt | gray | 64x64 | rq15u | 676 | yes | 50 | yes |  | 9134 | 407 |
| rqt_page_101x77_rq22u | rqt | gray | 101x77 | rq22u | 1762 | yes | 90 | yes |  | 10031 | 1778 |
| rqt_text_128x96_rq3u | rqt | gray | 128x96 | rq3u | 1134 | yes | 10 | yes |  | 126493 | 1000 |
| craft_camera_64x64_all1_2 | craft | gray | 64x64 | all1_2 | 1435 | yes | 100 | yes |  | 5216 | 1892 |
| craft_noise_64x64_z15 | craft | gray | 64x64 | z15 | 1061 | yes | bursty | yes |  | 7871 | 571 |
| craft_noise_64x64_z31 | craft | gray | 64x64 | z31 | 1055 | yes | 50 | yes |  | 9202 | 576 |
| craft_noise_64x64_z47 | craft | gray | 64x64 | z47 | 1085 | yes | 90 | yes |  | 5587 | 584 |
| craft_noise_64x64_z63 | craft | gray | 64x64 | z63 | 1099 | yes | 10 | yes |  | 41684 | 551 |
| basis_blockdc_160x16_dc1 | basis | gray | 160x16 | dc1 | 430 | yes | 100 | yes |  | 4297 | 80 |
| basis_basis14_64x64_z14 | basis | gray | 64x64 | z14 | 599 | yes | bursty | yes |  | 7354 | 192 |
| basis_basis33_64x64_z33 | basis | gray | 64x64 | z33 | 767 | yes | 50 | yes |  | 9296 | 356 |
| basis_basis5_64x64_z5 | basis | gray | 64x64 | z5 | 626 | yes | 90 | yes |  | 5571 | 228 |
| basis_basis9_64x64_z9 | basis | gray | 64x64 | z9 | 653 | yes | 10 | yes |  | 42190 | 240 |
| cbasis_blockdc_160x16_dc1 | cbasis | 444 | 160x16 | dc1 | 880 | yes | 100 | yes |  | 9796 | 240 |
| cbasis_basis13_64x64_z13 | cbasis | 444 | 64x64 | z13 | 1288 | yes | bursty | yes |  | 14007 | 642 |
| cbasis_basis2_64x64_z2 | cbasis | 444 | 64x64 | z2 | 1149 | yes | 50 | yes |  | 14105 | 585 |
| cbasis_basis63_64x64_z63 | cbasis | 444 | 64x64 | z63 | 1782 | yes | 90 | yes |  | 13671 | 900 |
| cbasis_basis9_64x64_z9 | cbasis | 444 | 64x64 | z9 | 1243 | yes | 10 | yes |  | 43545 | 597 |
| c444_astronaut_1x1_q1 | c444 | 444 | 1x1 | q1 | 628 | yes | 100 | yes |  | 1010 | 6 |
| c444_rocket_7x5_q90 | c444 | 444 | 7x5 | q90 | 633 | yes | bursty | yes |  | 1082 | 11 |
| c444_flower_17x23_q90 | c444 | 444 | 17x23 | q90 | 695 | yes | 50 | yes |  | 2846 | 125 |
| c444_ramp_101x77_q50 | c444 | 444 | 101x77 | q50 | 1409 | yes | 90 | yes |  | 26344 | 1570 |
| c444_flat_rand_640x480_q10 | c444 | 444 | 640x480 | q10 | 9026 | yes | 10 | yes |  | 3090424 | 28800 |
| c444rqt_china_9x1_rq4 | c444rqt | 444 | 9x1 | rq4 | 634 | yes | 100 | yes |  | 1225 | 14 |
| c444rqt_coffee_17x23_rq1 | c444rqt | 444 | 17x23 | rq1 | 723 | yes | bursty | yes |  | 2674 | 117 |
| c444rqt_checker_40x24_rq8 | c444rqt | 444 | 40x24 | rq8 | 1262 | yes | 50 | yes |  | 4355 | 420 |
| c444rqt_flower_64x64_rq5 | c444rqt | 444 | 64x64 | rq5 | 1140 | yes | 90 | yes |  | 13678 | 772 |
| c444rqt_ramp_101x77_rq7 | c444rqt | 444 | 101x77 | rq7 | 903 | yes | 10 | yes |  | 81208 | 786 |
| c420_astronaut_1x1_q5 | c420 | 420 | 1x1 | q5 | 630 | yes | 100 | yes |  | 1209 | 12 |
| c420_flower_8x8_q90 | c420 | 420 | 8x8 | q90 | 636 | yes | bursty | yes |  | 1366 | 17 |
| c420_ramp_17x23_q5 | c420 | 420 | 17x23 | q5 | 657 | yes | 50 | yes |  | 3165 | 65 |
| c420_rocket_64x64_q90 | c420 | 420 | 64x64 | q90 | 1149 | yes | 90 | yes |  | 9369 | 772 |
| c420_ramp_640x427_q50 | c420 | 420 | 640x427 | q50 | 9391 | yes | 10 | yes |  | 2765853 | 18410 |
| c420rqt_astronaut_9x1_rq9 | c420rqt | 420 | 9x1 | rq9 | 630 | yes | 100 | yes |  | 1262 | 12 |
| c420rqt_coffee_17x23_rq1 | c420rqt | 420 | 17x23 | rq1 | 691 | yes | bursty | yes |  | 3238 | 90 |
| c420rqt_checker_40x24_rq8 | c420rqt | 420 | 40x24 | rq8 | 793 | yes | 50 | yes |  | 5062 | 147 |
| c420rqt_flower_64x64_rq5 | c420rqt | 420 | 64x64 | rq5 | 1069 | yes | 90 | yes |  | 9352 | 459 |
| c420rqt_ramp_101x77_rq7 | c420rqt | 420 | 101x77 | rq7 | 900 | yes | 10 | yes |  | 84087 | 610 |

45/45 round trips pixel-exact (gray: 20/20) (444: 15/15) (420: 10/10).
