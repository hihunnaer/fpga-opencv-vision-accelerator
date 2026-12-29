# RTL SHA-256 table

Pillow 13.0.0, libjpeg-turbo 3.2.0. Campaign `full` (filtered); TVALID gap 0 %. One row per case at its most stressful TREADY profile (order 10 > bursty > 50 > 90 > 100); "runs" = passing runs / all profile x seed runs.

| case | size | mode | q/table | profile | seed | rtl sha256 | golden sha256 | pillow sha256 | header | scan | match | runs | bytes | cycles | stalls |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| c420_astronaut_1x1_q5 | 1x1 | 420 | q5 | 100 | 1 | `53fbf269834a6f1b` | `53fbf269834a6f1b` | `53fbf269834a6f1b` | yes | yes | yes | 1/1 | 630 | 744 | 0 |
| c420_coffee_1x1_q50 | 1x1 | 420 | q50 | 100 | 1 | `8915417138530e92` | `8915417138530e92` | `8915417138530e92` | yes | yes | yes | 1/1 | 632 | 744 | 0 |
| c420_chelsea_1x1_q90 | 1x1 | 420 | q90 | 100 | 1 | `3e3983eb09494b17` | `3e3983eb09494b17` | `3e3983eb09494b17` | yes | yes | yes | 1/1 | 633 | 744 | 0 |
| c420_coffee_2x2_q5 | 2x2 | 420 | q5 | 100 | 1 | `5e5b3adb2bc6f1b7` | `5e5b3adb2bc6f1b7` | `5e5b3adb2bc6f1b7` | yes | yes | yes | 1/1 | 630 | 747 | 0 |
| c420_chelsea_2x2_q50 | 2x2 | 420 | q50 | 100 | 1 | `d9468fe796f4eefd` | `d9468fe796f4eefd` | `d9468fe796f4eefd` | yes | yes | yes | 1/1 | 631 | 747 | 0 |
| c420_rocket_2x2_q90 | 2x2 | 420 | q90 | 100 | 1 | `30a70c8dabdeb661` | `30a70c8dabdeb661` | `30a70c8dabdeb661` | yes | yes | yes | 1/1 | 634 | 747 | 0 |
| c420_chelsea_7x5_q5 | 7x5 | 420 | q5 | 100 | 1 | `63909dabdec74c43` | `63909dabdec74c43` | `63909dabdec74c43` | yes | yes | yes | 1/1 | 631 | 779 | 0 |
| c420_rocket_7x5_q50 | 7x5 | 420 | q50 | 100 | 1 | `7dd2adb07d40a348` | `7dd2adb07d40a348` | `7dd2adb07d40a348` | yes | yes | yes | 1/1 | 631 | 778 | 0 |
| c420_china_7x5_q90 | 7x5 | 420 | q90 | 100 | 1 | `1286d33babfa7eaa` | `1286d33babfa7eaa` | `1286d33babfa7eaa` | yes | yes | yes | 1/1 | 666 | 779 | 0 |
| c420_rocket_8x8_q5 | 8x8 | 420 | q5 | 100 | 1 | `0bdf192f9836d4a3` | `0bdf192f9836d4a3` | `0bdf192f9836d4a3` | yes | yes | yes | 1/1 | 630 | 807 | 0 |
| c420_china_8x8_q50 | 8x8 | 420 | q50 | 100 | 1 | `0aeb3151e59cdcf3` | `0aeb3151e59cdcf3` | `0aeb3151e59cdcf3` | yes | yes | yes | 1/1 | 646 | 807 | 0 |
| c420_flower_8x8_q90 | 8x8 | 420 | q90 | 100 | 1 | `313acf8e378b645f` | `313acf8e378b645f` | `313acf8e378b645f` | yes | yes | yes | 1/1 | 636 | 807 | 0 |
| c420_china_9x1_q5 | 9x1 | 420 | q5 | 100 | 1 | `5317a2e895e5fe6f` | `5317a2e895e5fe6f` | `5317a2e895e5fe6f` | yes | yes | yes | 1/1 | 630 | 752 | 0 |
| c420_flower_9x1_q50 | 9x1 | 420 | q50 | 100 | 1 | `15543954efaf3cef` | `15543954efaf3cef` | `15543954efaf3cef` | yes | yes | yes | 1/1 | 642 | 752 | 0 |
| c420_noise_9x1_q90 | 9x1 | 420 | q90 | 100 | 1 | `0044f2c001058941` | `0044f2c001058941` | `0044f2c001058941` | yes | yes | yes | 1/1 | 668 | 752 | 0 |
| c420_flower_15x17_q5 | 15x17 | 420 | q5 | 100 | 1 | `bb925030fb9872bd` | `bb925030fb9872bd` | `bb925030fb9872bd` | yes | yes | yes | 1/1 | 637 | 1559 | 0 |
| c420_noise_15x17_q50 | 15x17 | 420 | q50 | 100 | 1 | `e6ce25a52ed8ad9f` | `e6ce25a52ed8ad9f` | `e6ce25a52ed8ad9f` | yes | yes | yes | 1/1 | 762 | 1559 | 0 |
| c420_ramp_15x17_q90 | 15x17 | 420 | q90 | 100 | 1 | `5a0c3221563fe0ef` | `5a0c3221563fe0ef` | `5a0c3221563fe0ef` | yes | yes | yes | 1/1 | 703 | 1559 | 0 |
| c420_noise_16x16_q5 | 16x16 | 420 | q5 | 100 | 1 | `f7e30580822a3c67` | `f7e30580822a3c67` | `f7e30580822a3c67` | yes | yes | yes | 1/1 | 640 | 999 | 0 |
| c420_ramp_16x16_q50 | 16x16 | 420 | q50 | 100 | 1 | `5a708daab5a4dc11` | `5a708daab5a4dc11` | `5a708daab5a4dc11` | yes | yes | yes | 1/1 | 650 | 999 | 0 |
| c420_checker_16x16_q90 | 16x16 | 420 | q90 | 100 | 1 | `243abee9cba13aea` | `243abee9cba13aea` | `243abee9cba13aea` | yes | yes | yes | 1/1 | 710 | 999 | 0 |
| c420_ramp_17x23_q5 | 17x23 | 420 | q5 | 100 | 1 | `255dc228857fbd5b` | `255dc228857fbd5b` | `255dc228857fbd5b` | yes | yes | yes | 1/1 | 657 | 2743 | 0 |
| c420_checker_17x23_q50 | 17x23 | 420 | q50 | 100 | 1 | `cc0c1cadfc25b196` | `cc0c1cadfc25b196` | `cc0c1cadfc25b196` | yes | yes | yes | 1/1 | 733 | 2744 | 0 |
| c420_astronaut_17x23_q90 | 17x23 | 420 | q90 | 100 | 1 | `2a3f980d057d5f3d` | `2a3f980d057d5f3d` | `2a3f980d057d5f3d` | yes | yes | yes | 1/1 | 801 | 2743 | 0 |
| c420_checker_31x33_q5 | 31x33 | 420 | q5 | 100 | 1 | `a05388255957dec7` | `a05388255957dec7` | `a05388255957dec7` | yes | yes | yes | 1/1 | 782 | 4120 | 656 |
| c420_astronaut_31x33_q50 | 31x33 | 420 | q50 | 100 | 1 | `27a3355e625ff1f1` | `27a3355e625ff1f1` | `27a3355e625ff1f1` | yes | yes | yes | 1/1 | 744 | 4119 | 656 |
| c420_coffee_31x33_q90 | 31x33 | 420 | q90 | 100 | 1 | `25cb9c9c1acf0c1a` | `25cb9c9c1acf0c1a` | `25cb9c9c1acf0c1a` | yes | yes | yes | 1/1 | 935 | 4119 | 656 |
| c420_astronaut_33x9_q5 | 33x9 | 420 | q5 | 100 | 1 | `cd814c93d9f91c33` | `cd814c93d9f91c33` | `cd814c93d9f91c33` | yes | yes | yes | 1/1 | 641 | 2192 | 0 |
| c420_coffee_33x9_q50 | 33x9 | 420 | q50 | 100 | 1 | `206cd3cd2179093e` | `206cd3cd2179093e` | `206cd3cd2179093e` | yes | yes | yes | 1/1 | 654 | 2192 | 0 |
| c420_chelsea_33x9_q90 | 33x9 | 420 | q90 | 100 | 1 | `87320e02dd807276` | `87320e02dd807276` | `87320e02dd807276` | yes | yes | yes | 1/1 | 776 | 2192 | 0 |
| c420_coffee_64x64_q5 | 64x64 | 420 | q5 | 100 | 1 | `7878189391d27226` | `7878189391d27226` | `7878189391d27226` | yes | yes | yes | 1/1 | 727 | 10407 | 2560 |
| c420_chelsea_64x64_q50 | 64x64 | 420 | q50 | 100 | 1 | `b6b18255a64868ac` | `b6b18255a64868ac` | `b6b18255a64868ac` | yes | yes | yes | 1/1 | 1131 | 10407 | 2560 |
| c420_rocket_64x64_q90 | 64x64 | 420 | q90 | 100 | 1 | `12eb61a75ceee349` | `12eb61a75ceee349` | `12eb61a75ceee349` | yes | yes | yes | 1/1 | 1149 | 10407 | 2560 |
| c420_chelsea_101x77_q5 | 101x77 | 420 | q5 | 100 | 1 | `ed9bcaf3a8eeda96` | `ed9bcaf3a8eeda96` | `ed9bcaf3a8eeda96` | yes | yes | yes | 1/1 | 814 | 21943 | 7248 |
| c420_rocket_101x77_q50 | 101x77 | 420 | q50 | 100 | 1 | `a044166cdf53fa63` | `a044166cdf53fa63` | `a044166cdf53fa63` | yes | yes | yes | 1/1 | 1157 | 21944 | 7248 |
| c420_china_101x77_q90 | 101x77 | 420 | q90 | 100 | 1 | `add07db43a516538` | `add07db43a516538` | `add07db43a516538` | yes | yes | yes | 1/1 | 5919 | 21943 | 7248 |
| c420_rocket_250x3_q5 | 250x3 | 420 | q5 | 100 | 1 | `e814c5abd1962e6e` | `e814c5abd1962e6e` | `e814c5abd1962e6e` | yes | yes | yes | 1/1 | 698 | 10133 | 0 |
| c420_china_250x3_q50 | 250x3 | 420 | q50 | 100 | 1 | `a34e4108278fa04c` | `a34e4108278fa04c` | `a34e4108278fa04c` | yes | yes | yes | 1/1 | 919 | 10133 | 0 |
| c420_flower_250x3_q90 | 250x3 | 420 | q90 | 100 | 1 | `cdbc08acffebc060` | `cdbc08acffebc060` | `cdbc08acffebc060` | yes | yes | yes | 1/1 | 1007 | 10133 | 0 |
| c420_china_3x250_q5 | 3x250 | 420 | q5 | 100 | 1 | `7898d19728a000c5` | `7898d19728a000c5` | `7898d19728a000c5` | yes | yes | yes | 1/1 | 733 | 9432 | 7392 |
| c420_flower_3x250_q50 | 3x250 | 420 | q50 | 100 | 1 | `778878f48a391c4a` | `778878f48a391c4a` | `778878f48a391c4a` | yes | yes | yes | 1/1 | 712 | 9431 | 7392 |
| c420_noise_3x250_q90 | 3x250 | 420 | q90 | 100 | 1 | `5c650b3227aaff22` | `5c650b3227aaff22` | `5c650b3227aaff22` | yes | yes | yes | 1/1 | 2662 | 9431 | 7392 |
| c420_flower_512x512_q5 | 512x512 | 420 | q5 | 100 | 1 | `21183c925178f61b` | `21183c925178f61b` | `21183c925178f61b` | yes | yes | yes | 1/1 | 6488 | 598183 | 307200 |
| c420_noise_512x512_q50 | 512x512 | 420 | q50 | 100 | 1 | `4d095b1e40acb7d0` | `4d095b1e40acb7d0` | `4d095b1e40acb7d0` | yes | yes | yes | 1/1 | 108134 | 598187 | 307200 |
| c420_ramp_512x512_q90 | 512x512 | 420 | q90 | 100 | 1 | `5d9f9fe0a4a2b814` | `5d9f9fe0a4a2b814` | `5d9f9fe0a4a2b814` | yes | yes | yes | 1/1 | 14264 | 598183 | 307200 |
| c420_noise_640x427_q5 | 640x427 | 420 | q5 | 100 | 1 | `265652911c16e02a` | `265652911c16e02a` | `265652911c16e02a` | yes | yes | yes | 1/1 | 18315 | 632487 | 320000 |
| c420_ramp_640x427_q50 | 640x427 | 420 | q50 | 100 | 1 | `1c6d0460f1fafebc` | `1c6d0460f1fafebc` | `1c6d0460f1fafebc` | yes | yes | yes | 1/1 | 9391 | 632487 | 320000 |
| c420_checker_640x427_q90 | 640x427 | 420 | q90 | 100 | 1 | `bad4e6a572647ece` | `bad4e6a572647ece` | `bad4e6a572647ece` | yes | yes | yes | 1/1 | 92786 | 632487 | 320000 |
| c420_ramp_2048x16_q5 | 2048x16 | 420 | q5 | 100 | 1 | `93b8bbfba742a88f` | `93b8bbfba742a88f` | `93b8bbfba742a88f` | yes | yes | yes | 1/1 | 1872 | 106664 | 0 |
| c420_checker_2048x16_q50 | 2048x16 | 420 | q50 | 100 | 1 | `5e0cdba632b3c77f` | `5e0cdba632b3c77f` | `5e0cdba632b3c77f` | yes | yes | yes | 1/1 | 5105 | 106663 | 0 |
| c420_astronaut_2048x16_q90 | 2048x16 | 420 | q90 | 100 | 1 | `9695de95a6fe4374` | `9695de95a6fe4374` | `9695de95a6fe4374` | yes | yes | yes | 1/1 | 6213 | 106663 | 0 |
| c420_checker_1920x1080_q75 | 1920x1080 | 420 | q75 | 100 | 1 | `cbd7c0aeb71aed35` | `cbd7c0aeb71aed35` | `cbd7c0aeb71aed35` | yes | yes | yes | 1/1 | 389666 | 4731047 | 2534400 |
| c420rqt_astronaut_64x64_rq0 | 64x64 | 420 | rq0 | 100 | 1 | `a6561cc41f475496` | `a6561cc41f475496` | `a6561cc41f475496` | yes | yes | yes | 1/1 | 980 | 10408 | 2560 |
| c420rqt_coffee_17x23_rq1 | 17x23 | 420 | rq1 | 100 | 1 | `993461b7e968bb3f` | `993461b7e968bb3f` | `993461b7e968bb3f` | yes | yes | yes | 1/1 | 691 | 2743 | 0 |
| c420rqt_chelsea_101x77_rq2 | 101x77 | 420 | rq2 | 100 | 1 | `571f626cc552e506` | `571f626cc552e506` | `571f626cc552e506` | yes | yes | yes | 1/1 | 1873 | 21943 | 7248 |
| c420rqt_rocket_40x24_rq3 | 40x24 | 420 | rq3 | 100 | 1 | `0ddc7e4fde927ca7` | `0ddc7e4fde927ca7` | `0ddc7e4fde927ca7` | yes | yes | yes | 1/1 | 650 | 4263 | 0 |
| c420rqt_china_9x1_rq4 | 9x1 | 420 | rq4 | 100 | 1 | `17c7b386e5fc3453` | `17c7b386e5fc3453` | `17c7b386e5fc3453` | yes | yes | yes | 1/1 | 636 | 752 | 0 |
| c420rqt_flower_64x64_rq5 | 64x64 | 420 | rq5 | 100 | 1 | `305ea58251e142d4` | `305ea58251e142d4` | `305ea58251e142d4` | yes | yes | yes | 1/1 | 1069 | 10407 | 2560 |
| c420rqt_noise_17x23_rq6 | 17x23 | 420 | rq6 | 100 | 1 | `5dd0934a8fb7241e` | `5dd0934a8fb7241e` | `5dd0934a8fb7241e` | yes | yes | yes | 1/1 | 853 | 2743 | 0 |
| c420rqt_ramp_101x77_rq7 | 101x77 | 420 | rq7 | 100 | 1 | `9d648670f760c393` | `9d648670f760c393` | `9d648670f760c393` | yes | yes | yes | 1/1 | 900 | 21943 | 7248 |
| c420rqt_checker_40x24_rq8 | 40x24 | 420 | rq8 | 100 | 1 | `c157802cafa1411c` | `c157802cafa1411c` | `c157802cafa1411c` | yes | yes | yes | 1/1 | 793 | 4263 | 0 |
| c420rqt_astronaut_9x1_rq9 | 9x1 | 420 | rq9 | 100 | 1 | `6550e6698b41c343` | `6550e6698b41c343` | `6550e6698b41c343` | yes | yes | yes | 1/1 | 630 | 752 | 0 |
| c420_noise_64x64_q100 | 64x64 | 420 | q100 | 100 | 1 | `43a7f93ab4c4bc0c` | `43a7f93ab4c4bc0c` | `43a7f93ab4c4bc0c` | yes | yes | yes | 1/1 | 8732 | 10426 | 2560 |
| c420_blockdc_160x32_dc1 | 160x32 | 420 | dc1 | 100 | 1 | `611f9167c6b06ddb` | `611f9167c6b06ddb` | `611f9167c6b06ddb` | yes | yes | yes | 1/1 | 1198 | 14247 | 0 |

64/64 runs match; 64/64 cases fully match.
