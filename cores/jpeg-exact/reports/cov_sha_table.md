# RTL SHA-256 table

Pillow 13.0.0, libjpeg-turbo 3.2.0. Campaign `full` (filtered); TVALID gap 20 %. One row per case at its most stressful TREADY profile (order 10 > bursty > 50 > 90 > 100); "runs" = passing runs / all profile x seed runs.

| case | size | mode | q/table | profile | seed | rtl sha256 | golden sha256 | pillow sha256 | header | scan | match | runs | bytes | cycles | stalls |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| gray_checker_640x480_q1 | 640x480 | gray | q1 | bursty | 1 | `44e3372cb4d05cdd` | `44e3372cb4d05cdd` | `44e3372cb4d05cdd` | yes | yes | yes | 1/1 | 48330 | 389647 | 0 |
| gray_camera_640x480_q5 | 640x480 | gray | q5 | bursty | 1 | `243970ec49fe125e` | `243970ec49fe125e` | `243970ec49fe125e` | yes | yes | yes | 1/1 | 5701 | 389379 | 0 |
| gray_moon_640x480_q10 | 640x480 | gray | q10 | bursty | 1 | `3fd4041610670ddb` | `3fd4041610670ddb` | `3fd4041610670ddb` | yes | yes | yes | 1/1 | 4761 | 389380 | 0 |
| gray_coins_640x480_q25 | 640x480 | gray | q25 | bursty | 1 | `063d916777fa5121` | `063d916777fa5121` | `063d916777fa5121` | yes | yes | yes | 1/1 | 23396 | 389379 | 0 |
| gray_text_640x480_q50 | 640x480 | gray | q50 | bursty | 1 | `1a048e1714160e75` | `1a048e1714160e75` | `1a048e1714160e75` | yes | yes | yes | 1/1 | 27872 | 389380 | 0 |
| gray_page_640x480_q75 | 640x480 | gray | q75 | bursty | 1 | `c75da4dae8bc9b68` | `c75da4dae8bc9b68` | `c75da4dae8bc9b68` | yes | yes | yes | 1/1 | 66701 | 389379 | 0 |
| gray_astronaut_640x480_q90 | 640x480 | gray | q90 | bursty | 1 | `624bbebe8071b9fa` | `624bbebe8071b9fa` | `624bbebe8071b9fa` | yes | yes | yes | 1/1 | 65301 | 389380 | 0 |
| gray_coffee_640x480_q95 | 640x480 | gray | q95 | bursty | 1 | `63cc8b27fc5c3bbc` | `63cc8b27fc5c3bbc` | `63cc8b27fc5c3bbc` | yes | yes | yes | 1/1 | 115984 | 389428 | 0 |
| gray_noise_640x480_q100 | 640x480 | gray | q100 | bursty | 1 | `10dd6e4da82d3768` | `10dd6e4da82d3768` | `10dd6e4da82d3768` | yes | yes | yes | 1/1 | 485475 | 798375 | 389683 |
| gray_flat0_640x480_q100 | 640x480 | gray | q100 | bursty | 1 | `aa9145219e7fac99` | `aa9145219e7fac99` | `aa9145219e7fac99` | yes | yes | yes | 1/1 | 3934 | 389380 | 0 |
| gray_flat255_640x480_q1 | 640x480 | gray | q1 | bursty | 1 | `55f8eb41c4c26816` | `55f8eb41c4c26816` | `55f8eb41c4c26816` | yes | yes | yes | 1/1 | 3931 | 389379 | 0 |
| c444_checker_640x480_q1 | 640x480 | 444 | q1 | bursty | 1 | `238bae07dc079d8a` | `238bae07dc079d8a` | `238bae07dc079d8a` | yes | yes | yes | 1/1 | 119425 | 966543 | 556689 |
| c444_flat_rand_640x480_q10 | 640x480 | 444 | q10 | bursty | 1 | `21f57fe35925c3e8` | `21f57fe35925c3e8` | `21f57fe35925c3e8` | yes | yes | yes | 1/1 | 9026 | 928189 | 519596 |
| c444_astronaut_640x480_q25 | 640x480 | 444 | q25 | bursty | 1 | `b486c718741b63cd` | `b486c718741b63cd` | `b486c718741b63cd` | yes | yes | yes | 1/1 | 26344 | 928189 | 519596 |

14/14 runs match; 14/14 cases fully match.
