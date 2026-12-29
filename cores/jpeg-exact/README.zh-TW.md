# jpeg-exact

**可合成的 SystemVerilog 基線（SOF0）JPEG 硬體編碼器：AXI4-Stream 像素輸入、完整 `.jpg` 位元組輸出；在所有測過的尺寸（1x1 到 1920x1080）、品質（1 到 100）、隨機量化表與背壓（back-pressure）型態下，輸出檔的 SHA-256 與 Pillow 13.0.0 / libjpeg-turbo 3.2.0 完全相同，涵蓋灰階、4:4:4 與 4:2:0 彩色（4:2:0 即 Pillow 預設的 RGB 存檔）。**

**v3.0 新增反方向：** RTL baseline JPEG **解碼器**（`rtl/dec/`），在 674/674 個測試檔上（Pillow 在 q 1..100 產生的檔案、本專案編碼器的輸出、構造的邊角情況），輸出像素都和 Pillow 的解碼結果相同。詳見下方「v3.0：baseline JPEG 解碼器」。v4.0 新增最佳化 Huffman 表（`optimize=True`），v4.1 新增 progressive 模式（`progressive=True`），v4.2 新增編碼器 restart interval（`restart_marker_blocks`），在 RTL 模擬中都和 Pillow 逐位元組相同。

**狀態：** 所有結果都來自 RTL 模擬、形式驗證，以及開源合成／佈局繞線（place-and-route）的報告。**本設計從未在實體 FPGA 板上執行過**；Vivado / Vitis 腳本**尚未執行（NOT RUN）**（見[限制](#限制)）。以下數字取自 v4.2 乾淨室（clean room）執行（在全新 checkout 中執行 `./run_all.sh`，29/29 個步驟、所有 gate 皆 PASS）。

[English README](README.md)

任何人都能重現這個主張：`make all` 會用 Verilator 模擬 RTL 編碼每個測試案例，再用 `PIL.Image.save(..., 'JPEG', optimize=False, progressive=False, subsampling=0 或 2)` 編碼同一組像素，比對 SHA-256；檔頭區段與熵編碼掃描資料（scan）分開比對，出錯時能定位到第一個不同的位元組與所在區段。

![RTL 品質掃描](docs/img/quality_sweep.gif)

*上圖每一格都是 RTL 模擬寫出的檔案（astronaut 256x192、4:4:4、q = 1..100），再交給 Pillow 解碼；疊字顯示檔案大小、bits/pixel、PSNR，以及 RTL 檔是否等於 Pillow 檔（100/100 相同，見 `reports/quality_sweep.csv`）。*

## SHA-256 對照表

<!-- GEN:sha_hero -->
Oracle: **Pillow 13.0.0 / libjpeg-turbo 3.2.0** (`PIL.features.version('libjpeg_turbo')`). **4557/4557 runs** (307 cases x TREADY profiles x seeds) are byte-identical; one representative row per case group and size is shown (most stressful profile), the full table is [reports/sha_table.md](reports/sha_table.md) / [csv](reports/sha_table.csv).

| case | size | mode | q / table | TREADY | RTL SHA-256 | Pillow SHA-256 | match |
|---|---|---|---|---|---|---|---|
| gray_camera_1x1_q1 | 1x1 | gray | q1 | 10% | `11c1206393c08ec7…` | `11c1206393c08ec7…` | ✅ |
| gray_moon_7x5_q1 | 7x5 | gray | q1 | 10% | `ccaaadd0f49e9493…` | `ccaaadd0f49e9493…` | ✅ |
| gray_coins_8x8_q1 | 8x8 | gray | q1 | 10% | `eba9116a1f90be95…` | `eba9116a1f90be95…` | ✅ |
| gray_text_9x1_q1 | 9x1 | gray | q1 | 10% | `2993dc1b06b93378…` | `2993dc1b06b93378…` | ✅ |
| gray_page_17x23_q1 | 17x23 | gray | q1 | 10% | `d2d938d675e804fe…` | `d2d938d675e804fe…` | ✅ |
| gray_astronaut_64x64_q1 | 64x64 | gray | q1 | 10% | `4f96138415661f91…` | `4f96138415661f91…` | ✅ |
| gray_coffee_101x77_q1 | 101x77 | gray | q1 | 10% | `b3dc5ea58827b163…` | `b3dc5ea58827b163…` | ✅ |
| gray_noise_512x512_q1 | 512x512 | gray | q1 | 10% | `e4d0ed897aacf10c…` | `e4d0ed897aacf10c…` | ✅ |
| gray_checker_640x480_q1 | 640x480 | gray | q1 | 10% | `44e3372cb4d05cdd…` | `44e3372cb4d05cdd…` | ✅ |
| gray_noise_33x17_q100 | 33x17 | gray | q100 | 10% | `d17d75babe5e10d8…` | `d17d75babe5e10d8…` | ✅ |
| gray_checker_64x48_q100 | 64x48 | gray | q100 | 10% | `77c2e9a591a3328b…` | `77c2e9a591a3328b…` | ✅ |
| gray_checker_31x9_q50 | 31x9 | gray | q50 | 10% | `645e78bb44bd6176…` | `645e78bb44bd6176…` | ✅ |
| gray_ramp_200x3_q75 | 200x3 | gray | q75 | 10% | `82587dc0f1efbecf…` | `82587dc0f1efbecf…` | ✅ |
| gray_ramp_3x200_q75 | 3x200 | gray | q75 | 10% | `5f10df062bf683b3…` | `5f10df062bf683b3…` | ✅ |
| gray_flat0_16x16_q75 | 16x16 | gray | q75 | 10% | `f35e115d80ae6860…` | `f35e115d80ae6860…` | ✅ |
| gray_flat255_23x11_q75 | 23x11 | gray | q75 | 10% | `cf826e70d41732fb…` | `cf826e70d41732fb…` | ✅ |
| gray_flat_rand_13x29_q90 | 13x29 | gray | q90 | 10% | `26a5e7fe1536f0e4…` | `26a5e7fe1536f0e4…` | ✅ |
| gray_camera_2048x8_q75 | 2048x8 | gray | q75 | 10% | `336126c82f0e30ec…` | `336126c82f0e30ec…` | ✅ |
| gray_moon_8x2048_q50 | 8x2048 | gray | q50 | 10% | `177e6a02888b3b23…` | `177e6a02888b3b23…` | ✅ |
| gray_text_448x172_q85 | 448x172 | gray | q85 | 10% | `b9eae2c6eecd58b8…` | `b9eae2c6eecd58b8…` | ✅ |
| gray_page_384x191_q60 | 384x191 | gray | q60 | 10% | `509042fd3848f740…` | `509042fd3848f740…` | ✅ |
| gray_coins_384x303_q40 | 384x303 | gray | q40 | 10% | `233965d5f3b3e11a…` | `233965d5f3b3e11a…` | ✅ |
| gray_rocket_640x427_q75 | 640x427 | gray | q75 | 10% | `e1736f29e2fffa82…` | `e1736f29e2fffa82…` | ✅ |
| gray_chelsea_451x300_q30 | 451x300 | gray | q30 | 10% | `299430fbea96fbe6…` | `299430fbea96fbe6…` | ✅ |
| gray_camera_293x293_q99 | 293x293 | gray | q99 | 10% | `2db113138d0534c8…` | `2db113138d0534c8…` | ✅ |
| gray_moon_114x52_q93 | 114x52 | gray | q93 | 10% | `f95f16d50db3745f…` | `f95f16d50db3745f…` | ✅ |
| gray_coins_32x79_q14 | 32x79 | gray | q14 | 10% | `3caefc80ed7f2b4e…` | `3caefc80ed7f2b4e…` | ✅ |
| gray_text_96x161_q12 | 96x161 | gray | q12 | 10% | `2a1733d889d4d2ec…` | `2a1733d889d4d2ec…` | ✅ |
| gray_page_238x73_q79 | 238x73 | gray | q79 | 10% | `67c2b265f69af644…` | `67c2b265f69af644…` | ✅ |
| gray_astronaut_96x238_q97 | 96x238 | gray | q97 | 10% | `98ed207f0d16e500…` | `98ed207f0d16e500…` | ✅ |
| gray_coffee_287x79_q56 | 287x79 | gray | q56 | 10% | `68edca5d7adcb654…` | `68edca5d7adcb654…` | ✅ |
| gray_noise_132x77_q61 | 132x77 | gray | q61 | 10% | `d8d098724e0950eb…` | `d8d098724e0950eb…` | ✅ |
| gray_checker_269x259_q65 | 269x259 | gray | q65 | 10% | `8e05bd277ce693ee…` | `8e05bd277ce693ee…` | ✅ |
| gray_camera_259x156_q68 | 259x156 | gray | q68 | 10% | `32b0f5387769cefd…` | `32b0f5387769cefd…` | ✅ |
| gray_noise_2048x16_q90 | 2048x16 | gray | q90 | 10% | `371e285e75c6daff…` | `371e285e75c6daff…` | ✅ |
| gray_noise_2047x9_q50 | 2047x9 | gray | q50 | 10% | `41cce6aac2bb543d…` | `41cce6aac2bb543d…` | ✅ |
| gray_camera_1920x1080_q75 | 1920x1080 | gray | q75 | bursty | `58d2badd74cd3b58…` | `58d2badd74cd3b58…` | ✅ |
| gray_astronaut_1920x1080_q95 | 1920x1080 | gray | q95 | bursty | `4d054b37f04366a1…` | `4d054b37f04366a1…` | ✅ |
| rqt_camera_64x64_rq0u | 64x64 | gray | rq0u | 10% | `5948e8531058ea98…` | `5948e8531058ea98…` | ✅ |
| rqt_moon_17x23_rq1u | 17x23 | gray | rq1u | 10% | `a11a2e319873693b…` | `a11a2e319873693b…` | ✅ |
| rqt_coins_101x77_rq2u | 101x77 | gray | rq2u | 10% | `946030dc9ee80041…` | `946030dc9ee80041…` | ✅ |
| rqt_text_128x96_rq3u | 128x96 | gray | rq3u | 10% | `73c3b9fd7080efd5…` | `73c3b9fd7080efd5…` | ✅ |
| rqt_page_9x1_rq4u | 9x1 | gray | rq4u | 10% | `53c9f9a7d086bae6…` | `53c9f9a7d086bae6…` | ✅ |
| craft_noise_64x64_z1 | 64x64 | gray | z1 | 10% | `46c4e0e85d131dde…` | `46c4e0e85d131dde…` | ✅ |
| basis_basis1_64x64_z1 | 64x64 | gray | z1 | 10% | `24bc999dfcf5d5d9…` | `24bc999dfcf5d5d9…` | ✅ |
| cbasis_basis1_64x64_z1 | 64x64 | 444 | z1 | 10% | `d91394e03233648a…` | `d91394e03233648a…` | ✅ |
| cbasis_blockdc_160x16_dc1 | 160x16 | 444 | dc1 | 10% | `69c46984ecef3879…` | `69c46984ecef3879…` | ✅ |
| basis_blockdc_160x16_dc1 | 160x16 | gray | dc1 | 10% | `ea9e8ff4c0e7e421…` | `ea9e8ff4c0e7e421…` | ✅ |
| c444_astronaut_1x1_q1 | 1x1 | 444 | q1 | 10% | `fbc23d0f699515a9…` | `fbc23d0f699515a9…` | ✅ |
| c444_coffee_7x5_q50 | 7x5 | 444 | q50 | 10% | `6c74bb9c68dd7a3f…` | `6c74bb9c68dd7a3f…` | ✅ |
| c444_chelsea_8x8_q95 | 8x8 | 444 | q95 | 10% | `caf2e2d7632559c3…` | `caf2e2d7632559c3…` | ✅ |
| c444_rocket_9x1_q10 | 9x1 | 444 | q10 | 10% | `b80760c25269b83a…` | `b80760c25269b83a…` | ✅ |
| c444_china_17x23_q75 | 17x23 | 444 | q75 | 10% | `084966f645f6b3e8…` | `084966f645f6b3e8…` | ✅ |
| c444_flower_64x64_q100 | 64x64 | 444 | q100 | 10% | `c836f36fb8668257…` | `c836f36fb8668257…` | ✅ |
| c444_noise_101x77_q25 | 101x77 | 444 | q25 | 10% | `b0c46c085981bcf3…` | `b0c46c085981bcf3…` | ✅ |
| c444_ramp_512x512_q90 | 512x512 | 444 | q90 | 10% | `7d8ef72e7c51fb58…` | `7d8ef72e7c51fb58…` | ✅ |
| c444_checker_640x480_q1 | 640x480 | 444 | q1 | 10% | `238bae07dc079d8a…` | `238bae07dc079d8a…` | ✅ |
| c444_flat_rand_33x9_q50 | 33x9 | 444 | q50 | 10% | `acc38142b876f7a2…` | `acc38142b876f7a2…` | ✅ |
| c444rqt_astronaut_64x64_rq0 | 64x64 | 444 | rq0 | 10% | `e6a98ce80bc47c1c…` | `e6a98ce80bc47c1c…` | ✅ |
| c444rqt_coffee_17x23_rq1 | 17x23 | 444 | rq1 | 10% | `664091444a0b0424…` | `664091444a0b0424…` | ✅ |
| c444rqt_chelsea_101x77_rq2 | 101x77 | 444 | rq2 | 10% | `3a5317d6f26e1780…` | `3a5317d6f26e1780…` | ✅ |
| c444rqt_rocket_40x24_rq3 | 40x24 | 444 | rq3 | 10% | `885d28a1f4e70a5f…` | `885d28a1f4e70a5f…` | ✅ |
| c444rqt_china_9x1_rq4 | 9x1 | 444 | rq4 | 10% | `d82ead938387d265…` | `d82ead938387d265…` | ✅ |
| c444_china_640x427_q85 | 640x427 | 444 | q85 | 10% | `e1622f0a859061d0…` | `e1622f0a859061d0…` | ✅ |
| c444_astronaut_1920x1080_q90 | 1920x1080 | 444 | q90 | bursty | `4271a17061e82136…` | `4271a17061e82136…` | ✅ |
| c444_noise_2048x16_q75 | 2048x16 | 444 | q75 | 10% | `510c3f5b8108ab39…` | `510c3f5b8108ab39…` | ✅ |
| c420_astronaut_1x1_q5 | 1x1 | 420 | q5 | 10% | `53fbf269834a6f1b…` | `53fbf269834a6f1b…` | ✅ |
| c420_coffee_2x2_q5 | 2x2 | 420 | q5 | 10% | `5e5b3adb2bc6f1b7…` | `5e5b3adb2bc6f1b7…` | ✅ |
| c420_chelsea_7x5_q5 | 7x5 | 420 | q5 | 10% | `63909dabdec74c43…` | `63909dabdec74c43…` | ✅ |
| c420_rocket_8x8_q5 | 8x8 | 420 | q5 | 10% | `0bdf192f9836d4a3…` | `0bdf192f9836d4a3…` | ✅ |
| c420_china_9x1_q5 | 9x1 | 420 | q5 | 10% | `5317a2e895e5fe6f…` | `5317a2e895e5fe6f…` | ✅ |
| c420_flower_15x17_q5 | 15x17 | 420 | q5 | 10% | `bb925030fb9872bd…` | `bb925030fb9872bd…` | ✅ |
| c420_noise_16x16_q5 | 16x16 | 420 | q5 | 10% | `f7e30580822a3c67…` | `f7e30580822a3c67…` | ✅ |
| c420_ramp_17x23_q5 | 17x23 | 420 | q5 | 10% | `255dc228857fbd5b…` | `255dc228857fbd5b…` | ✅ |
| c420_checker_31x33_q5 | 31x33 | 420 | q5 | 10% | `a05388255957dec7…` | `a05388255957dec7…` | ✅ |
| c420_astronaut_33x9_q5 | 33x9 | 420 | q5 | 10% | `cd814c93d9f91c33…` | `cd814c93d9f91c33…` | ✅ |
| c420_coffee_64x64_q5 | 64x64 | 420 | q5 | 10% | `7878189391d27226…` | `7878189391d27226…` | ✅ |
| c420_chelsea_101x77_q5 | 101x77 | 420 | q5 | 10% | `ed9bcaf3a8eeda96…` | `ed9bcaf3a8eeda96…` | ✅ |
| c420_rocket_250x3_q5 | 250x3 | 420 | q5 | 10% | `e814c5abd1962e6e…` | `e814c5abd1962e6e…` | ✅ |
| c420_china_3x250_q5 | 3x250 | 420 | q5 | 10% | `7898d19728a000c5…` | `7898d19728a000c5…` | ✅ |
| c420_flower_512x512_q5 | 512x512 | 420 | q5 | 10% | `21183c925178f61b…` | `21183c925178f61b…` | ✅ |
| c420_noise_640x427_q5 | 640x427 | 420 | q5 | 10% | `265652911c16e02a…` | `265652911c16e02a…` | ✅ |
| c420_ramp_2048x16_q5 | 2048x16 | 420 | q5 | 10% | `93b8bbfba742a88f…` | `93b8bbfba742a88f…` | ✅ |
| c420_checker_1920x1080_q75 | 1920x1080 | 420 | q75 | bursty | `cbd7c0aeb71aed35…` | `cbd7c0aeb71aed35…` | ✅ |
| c420rqt_astronaut_64x64_rq0 | 64x64 | 420 | rq0 | 10% | `a6561cc41f475496…` | `a6561cc41f475496…` | ✅ |
| c420rqt_coffee_17x23_rq1 | 17x23 | 420 | rq1 | 10% | `993461b7e968bb3f…` | `993461b7e968bb3f…` | ✅ |
| c420rqt_chelsea_101x77_rq2 | 101x77 | 420 | rq2 | 10% | `571f626cc552e506…` | `571f626cc552e506…` | ✅ |
| c420rqt_rocket_40x24_rq3 | 40x24 | 420 | rq3 | 10% | `0ddc7e4fde927ca7…` | `0ddc7e4fde927ca7…` | ✅ |
| c420rqt_china_9x1_rq4 | 9x1 | 420 | rq4 | 10% | `17c7b386e5fc3453…` | `17c7b386e5fc3453…` | ✅ |
| c420_blockdc_160x32_dc1 | 160x32 | 420 | dc1 | 10% | `611f9167c6b06ddb…` | `611f9167c6b06ddb…` | ✅ |
<!-- /GEN:sha_hero -->

## 驗證結果（全部由 `make all` 重新產生）

<!-- GEN:gates -->
| gate | measured | target | result |
|---|---|---|---|
| oracle versions | Pillow 13.0.0 / libjpeg-turbo 3.2.0 | Pillow 13.0.0 / libjpeg-turbo 3.2.0 | PASS |
| pre-RTL golden == Pillow (gray) | 180 | >= 60, 0 mismatches | PASS |
| pre-RTL golden == Pillow (colour 4:4:4) | 127 | >= 20 | PASS |
| pre-RTL golden == Pillow (random/crafted qtables) | 105 | >= 30 | PASS |
| marker layout parsed from Pillow | True | gray + 4:4:4 layout as spec | PASS |
| reciprocal quantizer exhaustive proof | 0 mismatches / 8356095 cases | 0 mismatches, |x|<=16384, Q 1..255 | PASS |
| STRETCH 4:2:0 RTL SHA == Pillow default RGB save (subsampling 4:2:0) | 64 cases, 948/948 runs | >= 40 cases, all runs | PASS |
| STRETCH 4:2:0 golden model == Pillow default RGB save (independent case set) | 110/110 | all cases | metric |
| RTL SHA == golden == Pillow (gray) | 180 | >= 100 | PASS |
| RTL SHA == golden == Pillow (colour) | 127 | >= 40 | PASS |
| RTL SHA == golden == Pillow (random/crafted qtables) | 105 | >= 30 | PASS |
| back-pressure runs (5 TREADY profiles x 3 seeds <= 640x480; 1080p 100/90/bursty) | 4557/4557 runs | all runs byte-identical | PASS |
| 1920x1080 at 100% / 90% / bursty TREADY | 4 cases: gray_camera_1920x1080_q75: ['100', '90', 'bursty']; gray_astronaut_1920x1080_q95: ['100', '90', 'bursty']; c444_astronaut_1920x1080_q90: ['100', '90', 'bursty']; c420_checker_1920x1080_q75: ['100', '90', 'bursty'] | pass | PASS |
| protocol / error injection (TLAST, sticky bits, next frame identical) | 16/16 | >= 6 scenarios pass | PASS |
| random multi-frame fuzz (MODE/size/table/error/soft-reset mixes, every good frame == Pillow) | 500/500 seeds x 12 segments | all seeds pass | PASS |
| cocotb tap tests (DCT, quant, symbols, scan, strip, csc, top) | 7 tests, 100899 items, 0 mismatches | 0 mismatches | PASS |
| Verilator line coverage | 96.05% | >= 95% | PASS |
| Annex-K symbol coverage (metric) | DC luma 12/12; DC chroma 12/12; AC luma 158/162; AC chroma 158/162 | DC 12/12, AC >= 90% incl. ZRL/EOB | metric |
| formal packer/stuffer (abc pdr proof + mutants) | real RTL: PASS; real RTL: PASS; mutant: 0xFF not stuffed: FAIL; mutant: packer loses 8 bits: FAIL; mutant: pads with 0-bits: FAIL; mutant: flips bit 0 of every full byte: FAIL | PASS by pdr | PASS |
| yosys check -assert, no latches | True | clean | PASS |
| ECP5 core utilisation | LUT4 11788, FF 7177, DP16KD 198, MULT18X18D 34 | inside expected ranges | PASS |
| nextpnr 50 MHz gate (3 seeds, no --timing-allow-fail) | s1: 75.23 MHz rc=0, s2: 67.46 MHz rc=0, s3: 61.45 MHz rc=0 | rc=0 on all seeds | PASS |
| Fmax toward 74.25 MHz (report, --timing-allow-fail) | max 75.23 / median 67.46 MHz | reported | metric |
| nextpnr gate seeds | 3 | 3 seeds | PASS |
| PROG P3 RTL PROGRESSIVE == Pillow progressive=True (random back-pressure; directed; stress on the large-buffer build) | 120/120 frames, directed 2/2, stress 2/2 | >= 100, all exact | PASS |
| DRI R1-R3 RTL RESTART == Pillow restart_marker_blocks (baseline + OPTIMIZE, random back-pressure); decoder RTL reads them; directed | 120/120 frames, decoder 120/120, directed 5/5 | >= 100, all exact | PASS |
| DEC golden decoder == Pillow decode | 674/674 | >= 300, all | PASS |
| DEC RTL pixels == Pillow (cases; q 1..100, gray/444/420/422, optimize, odd sizes, DRI, encoder files, crafted) | 674/674 cases (gray 322, 444 157, 420 157, 422 38), 8693/8693 runs | >= 300 files, every run | PASS |
| DEC measured clk/px and symbols/clk (TREADY 100%) | clk/px min 1.019, symbols/clk max 0.4999 | reported | metric |
| DEC round trip: RTL encoder -> RTL decoder == Pillow decode | 45/45 | all | PASS |
| DEC corrupt input (truncation / bit flips): finishes, frame closes, next file exact | 1000/1000 seeds, hangs 0, timeouts 0 | >= 1000 seeds, 0 hangs | PASS |
| DEC random input/output back-pressure | 405/405 runs, 5 seeds | >= 5 seeds, all exact | PASS |
| DEC directed: bad tables, sampling, unsupported (SOF2/9, 12-bit, CMYK, 16-bit DQT, W>2048, H>65500), restart markers, truncation, soft reset; next file exact | 64/64 runs | all | PASS |
| DEC Verilator line coverage (rtl/dec, zero-hit points) | 98.06% over 1500 runs | >= 95% | PASS |
| DEC ECP5 core cells | LUT4 15095, FF 10363, DP16KD 116, MULT18X18D 39 | reported | metric |
| DEC nextpnr 50 MHz gate (3 seeds, no --timing-allow-fail) | s1: 56.45 MHz rc=0, s2: 56.14 MHz rc=0, s3: 56.38 MHz rc=0 | rc=0 on all seeds | PASS |
| OPT G1 golden == libjpeg optimize_coding, whole file (Pillow optimize=True; gray/444/422/420, DRI, q 1..100, odd sizes) | Pillow 1200/1200 (851 with DRI), OpenCV 400/400 | >= 1000 Pillow + >= 300 OpenCV, all exact | PASS |
| OPT G2 golden table generator == jpeg_gen_optimal_table (C, ctypes) | 12000 distributions, 0 mismatches, 2866 with length > 16 | >= 10000, 0 mismatches | PASS |
| OPT G2 RTL table generator (Verilator) == jpeg_gen_optimal_table (C) | 12000 distributions, 0 mismatches, 2892 with length > 16 | >= 10000, 0 mismatches | PASS |
| OPT G3 RTL OPTIMIZE == Pillow optimize=True (frame streamed twice, random back-pressure); decoder RTL reads them | 150/150 exact, OPTIMIZE=0 150/150, decoder 150/150 | >= 100, all exact | PASS |
| OPT G4 two-pass cost / gain (TREADY 100 %, photos 320x240 / 640x480) | time x2.008..x2.071, table gen 2951..12715 clk, files 0.99..7.56 % smaller | reported | metric |
| PROG P1 golden progressive == libjpeg-turbo, whole file (Pillow progressive=True; OpenCV incl. 4:1:1 / 4:4:0 / DRI) | Pillow 1200/1200, OpenCV 400/400 | >= 1000 + >= 300, all exact | PASS |
| PROG P2 stress: early EOBRUN (correction bits) and EOBRUN 0x7FFF, whole file | corr bits: ramp 512x512 gray q98: exact, early 4, forced 0; EOBRUN 0x7FFF: flat 77 2048x1024 gray q75: exact, early 0, forced 4; EOBRUN 0x7FFF: flat 4096x512 4:4:4 q75: exact, early 0, forced 8; corr bits: smooth 1024x768 gray q95: exact, early 0, forced 0; EOBRUN 0x7FFF: flat 2048x2048 4:2:0 q75, DRI 64: exact, early 0, forced 0 | all exact | PASS |
| DEC formal (stretch): Huffman builder + lookup == Annex C decoder (<= 256 symbols; A builder, B lookup; mutants FAIL) | A real RTL: PASS; B real RTL: PASS; A mutant: builder: valptr - mincode off by one: FAIL; A mutant: builder: maxcode one too large: FAIL; B mutant: lookup: longest instead of shortest match: FAIL; B mutant: lookup: prefix < maxcode instead of <=: FAIL; B mutant: lookup: HUFFVAL index off by one: FAIL | real PASS, mutants FAIL | PASS |
| DEC end to end (stretch): camera -> RTL encoder (SHA == Pillow) -> RTL decoder (pixels == Pillow) | 24/24 frames | all | PASS |
<!-- /GEN:gates -->

> **和我既有作品（Sobel-HLS、rtl-portfolio）的差別**
> - **「正確」由外部權威定義**：每個檔案都和 libjpeg-turbo（透過 Pillow）逐位元比對，而不是只跟自己寫的 golden model 比。
> - **變動速率輸出**：輸入固定每時脈 1 個樣本，Huffman 碼每時脈 0–27 bits，線上每時脈 1 位元組。背壓必須從輸出一路傳回 `s_axis_tready`，緩衝深度要用分析推導（8 bit/sample 轉折點）。舊作品都是固定速率的影像濾波器。
> - **形式驗證**（SymbiYosys `abc pdr` 無界證明）bit packer 與 byte stuffer，並用變異體證明性質不是空洞成立。
> - **無除法器的量化器**，在寫 RTL 前就做完 840 萬組輸入的窮舉證明。
> - **有紀錄的 P&R 時序收斂過程**（從 49.5 MHz 開始，十一個步驟，每步都重新驗證逐位元組相同），見 `docs/design-decisions.md` 第 8 節。

## 架構圖

```text
 s_axis（24b，TUSER=SOF，TLAST=EOL）            AXI4-Lite：CTRL/MODE、WIDTH、HEIGHT、QTAB、STATUS、計數器
   │
 frame_guard ─ x/y 計數對照影格開始時鎖存的 WIDTH/HEIGHT；黏滯（sticky）錯誤位元；出錯時補滿剩餘畫面、送 EOI、等下一個 SOF
   │ skid
 rgb2ycc ───── libjpeg jccolor（SCALEBITS 16），灰階模式旁路
   │ skid
 strip_reader ─ 2 bank x 16 行 x 2048 x 24b（96 顆 DP16KD）；依 MCU 順序讀出區塊，
   │            座標夾限 = libjpeg 邊緣複製；4:2:0：2x2 平均（偏差 1、2 交替）、
   │            Cb+Cr 同一輪計算（Cr 暫存重播）、dummy Y 區塊
 dct2d ─────── 列 dct1d（12 乘法器）→ 轉置 2x8x8 s16 → 行 dct1d（12 乘法器）→ 2 個結果槽
   │ skid
 quantizer ─── 倒數 ROM[Q] {fq,c,r} + 1 個乘法器，依分量選表
   │ skid
 symbol_gen ── zig-zag RAM 2x64 → 3 級擷取（讀取、DC 差分、size/mag）→ run/ZRL/EOB 狀態機
   │
 huff_enc ──── Annex-K 亮度/色度 DC/AC ROM → {len ≤ 27, bits}
   │
 code FIFO ─── 512 x 33（吸收超過 8 bit/sample 的區塊級突發）
   │
 bit_packer ── 64-bit 累加器，每時脈 1 位元組，結尾補 1
 byte_stuffer  0xFF → 0xFF 0x00
 out_fifo ──── 2 KB
   │
 out_mux ───── 檔頭 ROM 樣板（修補 SOF0 高/寬與 DQT 內容）→ scan → EOI
   │
 m_axis（8b，TLAST 只在最後的 0xD9）
```

吞吐量：每時脈 1 個樣本（灰階 1 px/clk，4:4:4 為 3 clk/px，4:2:0 為 2.25 clk/px；Cb/Cr 合併讀取把 4:2:0 在 512x512 與 1920x1080 的實測從 3.03 降到 2.28 clk/px，見 `docs/design-decisions.md` 第 9 節）。大尺寸灰階影像在編碼率低於 8 bits/sample 時實測 1.008（1920x1080）到 1.017（640x480）cycles/sample；超過時，每時脈 1 位元組的輸出依設計會對輸入施加背壓（見 `docs/design-decisions.md` 第 4 節）。

| | |
|---|---|
| ![stall scatter](docs/img/stall_scatter.png) | ![cycles per sample](docs/img/cycles_per_sample.png) |
| 輸入 stall 週期 vs 編碼 bits/sample，橘線為分析下界 max(0, b/8 − 1)。 | 各類內容的 cycles/sample（小影像包含檔頭與最後一條 strip 的排空時間）。 |

![gallery](docs/img/gallery.png)

*RTL 輸出檔經 Pillow 解碼。* ![quality curve](docs/img/quality_curve.png)

## 實作結果（ECP5 LFE5U-85F）

<!-- GEN:ppa -->
| resource (LFE5U-85F, core `jpeg_enc_top`) | used | available |
|---|---|---|
| LUT4 | 11788 | 83640 |
| TRELLIS_FF | 7177 | 83640 |
| DP16KD | 198 | 208 |
| MULT18X18D | 34 | 156 |
| TRELLIS_DPR16X4 | 315 | 10455 |

| P&R (nextpnr-ecp5 0.6, --85k CABGA381 speed 6) | result |
|---|---|
| gate 50 MHz, seed 1 (no --timing-allow-fail) | 75.23 MHz, PASS |
| gate 50 MHz, seed 2 (no --timing-allow-fail) | 67.46 MHz, PASS |
| gate 50 MHz, seed 3 (no --timing-allow-fail) | 61.45 MHz, PASS |
| report run at 74.25 MHz (--timing-allow-fail) | max 75.23 MHz, median 67.46 MHz |
| xc7z020 estimate (yowasp-yosys synth_xilinx) | see [reports/xc7z020_estimate.md](reports/xc7z020_estimate.md) |
<!-- /GEN:ppa -->

<!-- GEN:fmax_zh -->
3 個 seed 的 post-route Fmax：**61.45–75.23 MHz**（中位數 67.46）；本次執行中 74.25 MHz（720p60 像素時脈）目標在 **1/3 個 seed** 達成。
<!-- /GEN:fmax_zh -->
時序是從最初 49.5 MHz 經過十一次切管線逐步改善的；過程寫在 [docs/design-decisions.md](docs/design-decisions.md) 第 8 節。該過程結束時 v2.0 編碼器為 79.48–80.44 MHz；本處量測的 v4.2 版本（含 progressive 係數緩衝，DP16KD 共用 198/208）依 seed 不同為 61.45–75.23 MHz。

## 與其他開源 RTL JPEG 編碼器比較

<!-- GEN:comparison -->
| Project | Source fetched | Commit (HEAD on fetch date) | README file |
|---|---|---|---|
| lcapossio/mjpegZero | https://github.com/lcapossio/mjpegZero | `90bc0c46d2c2c4bda1020113f306a5f17dcc5f2f` (committed 2026-10-10, "Merge pull request #13 from lcapossio/docs/logo") | `README.md` |
| freecores/jpegencode | https://github.com/freecores/jpegencode | `1cd7f75b5f7f2c2e99640b1fd42f7f875b081044` (committed 2022-10-31, "Add FuseSoC support and Github CI actions") | `Readme.doc` (a Word 97 file; the repository has no Markdown README, so GitHub does not render one). Text pulled out with `strings`. |
| mkjpeg (OpenCores) | Not fetched: `https://github.com/freecores/mkjpeg` returned HTTP 403 from the build environment, `git ls-remote` asked for credentials, and `opencores.org` was unreachable (CONNECT 403). | — | Not compared. I could not check any claim for it, so it has no row. |
| | **jpeg-exact (this repo)** | **lcapossio/mjpegZero** | **freecores/jpegencode** |
|---|---|---|---|
| **Byte identity with libjpeg** | **Yes, required by the spec.** Every run's SHA-256 is compared with the golden model and with Pillow 13.0.0 / libjpeg-turbo 3.2.0, header and scan separately, across 5 TREADY profiles x 3 seeds with random TVALID gaps (counts: README hero table, `reports/sim_summary.json`, `reports/fuzz.json`). | **Not claimed.** The README checks the RTL against its *own* Python reference: "max coefficient difference ≤ 1 (fixed-point rounding tolerance)". It reports PSNR (e.g. 42.38 dB coefficient-level PSNR vs the Python reference at Q95 512x512). Byte-exactness is claimed only for "HW and RTL simulation outputs". | **No.** The README says: "the values calculated by this core will be slightly different than the exact values calculated with better precision". The core does not emit a file: "The JPEG encoder core does not create the jpeg header file. Also, the FFD9, end of scan marker, needs to be added". |
| **Output back-pressure (TREADY)** | **Yes.** `m_axis_tready` is honoured; the payload is held stable while `TVALID && !TREADY` (formal property P5 in `reports/formal.md`, checked every cycle by the harness). The regression runs TREADY profiles 100 / 90 / 50 / 10 / bursty (`reports/sha_table.md`). | **No.** "**No backpressure.** The output has no `tready` signal — the consumer must always accept data when `tvalid` is asserted." The README suggests "a small FIFO (256–512 bytes)" when the sink can stall. The LiteX wrapper adds a FIFO and a sticky `jpeg_overflow` flag. | **Not stated.** The README lists only an output strobe (`data_ready`, plus `eof_data_partial_ready` for the last word) on a 32-bit `JPEG_bitstream` bus. No ready input is described. The input also has a timing rule: "a delay of at least 13 clock cycles before inputting the next block". |
| **Colour modes** | Grayscale, 4:4:4 and 4:2:0 YCbCr (4:2:0 = Pillow's default RGB save, incl. libjpeg's dummy blocks and h2v2 rounding). Input is RGB in UG934 order, converted on chip with libjpeg `jccolor.c` arithmetic. Mode is chosen per frame through `CTRL.MODE` (`docs/spec.md`). | "**Chroma**: YUV 4:2:2 (H=2, V=1 subsampling)". Input is YUYV, or RGB with `RGB_INPUT=1` through a BT.601 converter. | The input is 24-bit RGB ("8 bits each for the Red pixel, Green pixel, and Blue pixel"). Chroma subsampling is not stated. *(Not in README: the repository has separate `y_*`, `cb_*` and `cr_*` DCT, quantizer and Huffman modules.)* |
| **Tables** | Two 64-entry q-tables, programmable over AXI4-Lite. Annex-K Huffman tables. | "Standard Huffman tables (Annex K), standard quantization tables". Quality is 1–100, set at runtime (full mode) or at synthesis (lite mode). | Fixed when the core is compiled: "they are not programmable from an external processor". |
| **Image size** | WIDTH 1..2048, HEIGHT 1..65500, set at runtime; out-of-range sizes are refused with STATUS bit12. Any size; edges are replicated in hardware. | Set by parameters `IMG_WIDTH` ("multiple of 16") and `IMG_HEIGHT` ("multiple of 8"). | The caller must "extend the pixel data" to whole 8x8 blocks and send the input block by block. |

Source notes and fetch dates: [docs/comparison.md](docs/comparison.md).
<!-- /GEN:comparison -->

## 驗證方法

| 層級 | 內容 | 證據 |
|---|---|---|
| golden model | `golden/jpeg_ref.py`（NumPy int64）在寫 RTL 前就與 Pillow 逐案例相同；標記（marker）排列從 Pillow 檔案解析而來 | `reports/golden_gate.json` |
| 量化器 | 倒數乘法 = 精確四捨五入除法，全部 \|x\| ≤ 16384、Q 1..255 | `golden/quant_recip.py` |
| 單元（cocotb 2.1 + Icarus） | DCT 係數、量化區塊、符號、填充後 scan 位元組、strip reader、色彩轉換、頂層，對 golden tap 比對，valid/ready 隨機 | `reports/unit_tests.json` |
| 系統（Verilator C++ harness） | 每個案例 5 種 TREADY 型態 x 3 個 seed，輸入 20% 隨機 TVALID 空檔；1080p 跑 100/90/bursty；協定檢查（TLAST 只在最後 0xD9、SOF 前無輸出、背壓時資料穩定） | `reports/sha_table.csv`、`reports/sim_summary.json` |
| 錯誤處理 | 畫面中途 SOF、短行、長行、缺 SOF；黏滯位元、計數器、下一張畫面仍逐位元組相同 | `reports/protocol.md` |
| 形式驗證 | packer + stuffer：進出位元數守恆、0xFF→0x00、無遺失/重複、AXI 穩定；`abc pdr` 證明 + 2 個變異體 | `reports/formal.md` |
| 覆蓋率 | Verilator 行覆蓋率；各 Huffman 表的 Annex-K 符號覆蓋率（特製 DCT 基底影像 + 特製量化表） | `reports/coverage/summary.md`、`reports/symbol_coverage.md` |
| Lint | `verilator --lint-only -Wall` 無警告、`yosys check -assert`、無 latch | `make lint` |

## v3.0：baseline JPEG 解碼器（像素 == Pillow）

`rtl/dec/jpeg_dec_top.sv` 把 JFIF 位元組串流（AXI4-Stream，每拍 1 byte，TLAST 結束一個檔案）
解成 raster 像素，輸出格式和編碼器輸入相同（UG934 RGB：G [7:0]、B [15:8]、R [23:16]；灰階 Y 在 [7:0]；
TUSER = SOF、TLAST = EOL；CSR 可改輸出 YCbCr 4:4:4）。每個像素都等於 Pillow 13.0.0 / libjpeg-turbo 3.2.0
預設設定下 `numpy.asarray(Image.open(f))` 的結果，也就是 islow 整數 IDCT、4:2:0 用 fancy h2v2 升取樣
（色度寬度 <= 2 時改用複製），以及 jdcolor 的定點 YCbCr->RGB。支援範圍：baseline 8-bit Huffman；
1 個分量（任何合法 H/V），或 3 個分量的 4:4:4 / 4:2:0；任意 DHT/DQT 表（沒有 DHT 時套用 Annex K 表）；WIDTH 1..2048、HEIGHT 1..65500；色彩空間依 libjpeg 規則判定（JFIF／Adobe／R-G-B 分量 ID）。
支援 restart interval（DRI/RSTn）與 4:2:2（stretch）。Huffman 表格建構器 + 平行查表以 SymbiYosys 證明與 Annex C 解碼器等價，涵蓋 parser 接受的所有表格（`make dec_formal`，兩段式證明 + 5 個 mutant）。progressive、arithmetic、12-bit、CMYK、其他取樣比例一律回報錯誤碼並拒絕，不會卡住
（規格見 [docs/dec_spec.md](docs/dec_spec.md)）。

![RTL decoder output vs Pillow](docs/img/dec_result.png)

*RTL 解出的畫面（Verilator，bursty TREADY），以及和 Pillow 解同一個檔案的差異圖（`scripts/dec_figure.py`）。*

![camera -> RTL 編碼器 -> RTL 解碼器](docs/img/e2e.gif)

*端到端（`make dec_e2e`）：每張攝影機畫面先經 RTL 編碼器編碼，輸出位元組和 Pillow 存檔完全相同；這些位元組再經 RTL 解碼器解碼，像素和 Pillow 解碼完全相同。24/24 張全部一致，兩個核心都在 bursty 背壓下執行。*

<!-- GEN:dec -->
| check | result |
|---|---|
| golden decoder == Pillow decode | 674/674 files |
| RTL pixels == Pillow (gray / 444 / 420 / 422) | 674/674 files (322, 157, 157, 38), 8693/8693 runs incl. TREADY 100/90/50/10/bursty + TVALID gaps |
| round trip: RTL encoder -> RTL decoder == Pillow decode | 45/45 |
| corrupt files (truncation, bit flips) | 1000/1000 seeds, 0 hangs, next file exact in 1000 |
| random input / output back-pressure | 405/405 runs (5 seeds) |
| directed error / unsupported streams | 64/64 runs |

| mode (640x480-class files, TREADY 100%) | clk/pixel | symbols/clk |
|---|---|---|
| gray | 1.020 – 2.184 | 0.031 – 0.498 |
| 444 | 3.019 – 3.080 | 0.031 – 0.458 |
| 420 | 1.607 – 1.706 | 0.031 – 0.468 |

| decoder core (LFE5U-85F) | LUT4 | FF | DP16KD | MULT18X18D | P&R gate 50 MHz (3 seeds) |
|---|---|---|---|---|---|
| `jpeg_dec_top` | 15095 | 10363 | 116 | 39 | PASS: 56.45, 56.14, 56.38 MHz |
<!-- /GEN:dec -->

驗證方式：`make dec` 依序執行以下步驟：
1. 先用 golden 解碼器和 Pillow 比對；
2. 用 Verilator harness 讓每個檔案跑 5 種 TREADY 模式，並加上隨機 TVALID 空拍；
3. 編碼器 -> 解碼器 round trip；
4. 1000 個損毀檔 seed（截斷、bit flip），每個後面接一個正常檔，該檔必須完全正確；
5. 隨機 back-pressure，以及定向錯誤串流；
6. 最後做 ECP5 合成與 P&R。

設計重點（細節見 [docs/design-decisions.md](docs/design-decisions.md) §10）：
- **Huffman：** canonical 解碼，16 種碼長同時和 `maxcode` 比較。值索引由 `code + (valptr - mincode)`
  算出，`valptr - mincode` 由 16 個週期的建表器預先算好。每個符號花 2 個 clock（先求碼長，再取值和
  magnitude）。第一版每 clock 解 1 個符號，結果只跑到 17 MHz（bug B29）。
- **IDCT：** 一個 1-D 8 點 islow 單元，用 12 個常數乘法器，先算 column 再算 row。descale、fudge factor
  和 1024 項 range-limit 的回繞都和 jidctint.c 完全相同。
- **壞掉的 scan：**
  - 沒有碼相符：和 libjpeg 一樣當作符號 0（讀掉 17 位元），只設 STATUS bit13 當作 warning；
  - 資料提早結束：libjpeg 只發 warning 並補 0，本解碼器則報錯誤 5，並用全零係數補完該張圖。

  凡是 libjpeg 能無 warning 解完的串流，都保證像素一致，包括兩次獨立審查找到的那些邊角情況（bug log B32–B37）。這些情況包括：
  - libjpeg 的色彩空間規則（JFIF／Adobe transform／R-G-B 分量 ID）；
  - 沒有 DHT 的 Motion-JPEG 自動套用 Annex K 表；
  - 索引超過 63、類別 12–15 的處理方式和 libjpeg 相同。
- **對應哪一個 libjpeg-turbo：** 對真實編碼器不會產生的區塊（反量化值超過 16 位元），libjpeg-turbo 的 C 版和
  AVX2 版 IDCT 結果不同。Pillow 在 x86-64 上跑的是 AVX2，本設計也照 AVX2 的算法；這個算法是用構造檔對
  Pillow 做 fuzz 推導出來的（docs/dec_spec.md §4.2）。

## v4.2：編碼器的 restart interval（Pillow `restart_marker_blocks`）

新增暫存器 `RESTART`（0x3C，單位是 MCU，0 代表關閉）。設定後，編碼器會照 libjpeg 的 `restart_interval`
寫出 DRI 段與 RSTn 標記，適用 baseline 與 OPTIMIZE，gray、4:4:4、4:2:0 都支援。restart 標記讓解碼器在資料損壞後能重新同步，
也能把一個 scan 切成可以各自解碼的片段；在 v4.2 之前，只有解碼器和 golden model 支援。
實作上，symbol_gen 重設 DC 預測值並送出 restart token，bit_packer 補 1 到整個位元組後輸出不經 stuffing 的 `FFD0+m`，
out_mux 在 SOS 前插入 DRI。PROGRESSIVE 模式會忽略 RESTART（spec §9）。

* RTL：120/120 張隨機畫面在隨機背壓下與 Pillow 逐位元組相同（baseline、OPTIMIZE 各 60 張；間隔 1..65535 MCU，
  含「間隔等於 MCU 總數」；共 1 972 個 RSTn）。每個檔案用 v3.0 解碼器 RTL 解回來，像素也都相同。5 個定向測試全過：
  同一顆核心先 DRI 再關閉、OPTIMIZE+DRI 後接 baseline+DRI、PROGRESSIVE 忽略 RESTART、
  OPTIMIZE 兩趟之間改了 RESTART、間隔 1 加上很慢的下游（`reports/dri_sim.md`，`make dri_sim`）。
* 獨立審查找到一個 bug：OPTIMIZE 第二趟會接受第一趟之後才改的 RESTART。現在間隔一改就重新開始第一趟（bug log B45）。
* 時序：restart 判斷讓 OPTIMIZE 的 `miss` 路徑變長，已改成晚一級判斷。另外試過兩種切路徑的做法但都還原了：
  208 個 EBR 用掉 198 個，不同建置之間的 placement 差異比這些修改的效果還大（bug log B44）。交付版本最差的 seed 是 61.45 MHz
  （out_fifo EBR 到輸出位元組選擇器，繞線 9.2 ns），最好的是 75.23 MHz。

## v4.1：progressive 編碼器（Pillow `progressive=True`）

`CTRL.PROGRESSIVE`（bit 5）開啟後，輸出和 Pillow `save(..., progressive=True)` 逐位元組相同：
使用 libjpeg `jpeg_simple_progression` 的掃描腳本（彩色 10 個 scan、灰階 6 個），每個 scan 各自用最佳化表；
EOBRUN 和精修修正位元的處理都照 `jcphuff.c`。畫面只送一次，量化後的係數存進片上緩衝，容量 1800 個 block
（320x240 4:2:0）。接著 `rtl/prog_engine.sv` 逐一處理每個 scan：統計、產生表（沿用 v4.0 的電路）、輸出表頭、輸出資料。

* Golden（`golden/jpeg_enc_prog.py`）：Pillow 1200/1200、OpenCV 400/400 逐位元組相同（OpenCV 這批含 4:1:1、
  4:4:0、DRI）；兩個壓力測試（修正位元緩衝導致提早送出 EOBRUN、EOBRUN 到 0x7FFF）也都相同（`reports/prog_golden.md`）。
* RTL：120/120 張在隨機背壓下逐位元組相同。定向測試涵蓋「畫面超過緩衝容量會被拒絕」與「progressive 後接 baseline」；
  兩個壓力測試在大緩衝的模擬版本上也相同（`reports/prog_sim.md`）。
* 代價：緩衝約佔 88 顆 DP16KD（全部 198/208），每像素約 14 個 clock，Fmax 70.8～74.9 MHz（v4.1 版本；v4.2 版本為 61.45～75.23 MHz）。
  設計取捨（包含用 BRAM 而非 SDRAM 的理由）見 docs/design-decisions.md §12。

## v4.0：最佳化 Huffman 表（libjpeg `optimize_coding`，兩趟式）

`CTRL.OPTIMIZE`（bit 4，預設 0）開啟後，編碼器的輸出和 Pillow `save(..., optimize=True)`
逐位元組相同：Huffman 表依該畫面實際的符號次數產生。來源要把每張畫面送兩次。
第一趟統計符號，計數器放在 RAM：4 張表 × 256 個符號 × 30 bit。
接著循序電路（`rtl/huff_opt.sv`）執行 libjpeg 的 `jpeg_gen_optimal_table()`，照片約需 3k～13k 個 clock。
第二趟用新表編碼，並輸出產生的 DHT segment。OPTIMIZE = 0 時輸出完全不變。

* Golden（`golden/jpeg_enc_opt.py`，也新增 4:2:2 與 restart interval）：Pillow `optimize=True`
  1200 張、OpenCV `IMWRITE_JPEG_OPTIMIZE` 400 張，全部逐位元組相同（`reports/opt_golden.md`）。
* 表格產生器直接和 C 函式本身對拍（以 ctypes 呼叫 Pillow 內附的 libjpeg-turbo）：golden 與 RTL
  各 12,000 組次數分布，0 mismatch，其中約 2,900 組需要 Annex K.2 的碼長截短（`reports/opt_tgen.md`）。
* RTL：150 張在隨機背壓下逐位元組相同，另有 5 個控制流程情境；每個檔案用 v3.0 解碼器 RTL
  解碼，像素也都相同（`reports/opt_sim.md`）。
* 代價與收益：總時間約為單趟的 2.0 倍；照片檔案縮小 1～7.6 %，雜訊影像最多 17 %
  （`reports/opt_perf.md`）。設計取捨見 docs/design-decisions.md §11。

## 限制

- **從未在硬體上執行。** 本設計從未在實體 FPGA 板上執行過，也從未把 bitstream 載入任何元件。README 中所有結果都來自 RTL 模擬（Verilator、Icarus + cocotb）、形式驗證（SymbiYosys），以及 Yosys / nextpnr-ecp5 的報告。Fmax 是 post-route 靜態時序估計，不是在晶片上量到的。
- **Vivado / Vitis 腳本尚未執行（NOT RUN）。** `scripts/vivado/` 與 `scripts/vitis_hls/` 的腳本從未執行過（建置環境沒有 Vivado），是為 Vivado host（Vivado 2024.1）準備的。`reports/xc7z020_estimate.md` 的 xc7z020 數字是 Yosys `synth_xilinx` 的估計，不是 Vivado 結果。
- **74.25 MHz 只在部分 seed 達成**（post-route；ECP5-85 speed 6；v4.2 乾淨室為 3 個 seed 中 1 個，61.45–75.23 MHz；50 MHz 門檻全過；bug log B43、B44；見 P&R 表；結果隨 seed 甚至 checkout 路徑而變，因為 Yosys 的 net 名稱會影響 nextpnr 的擺放）。在 720p60（74.25 Mpx/s）下只有灰階跟得上（4:4:4 需 3 clk/px，4:2:0 需 2.25 clk/px）。
- **彩色吞吐量不到 1 px/clk**：4:4:4 為 3 clk/px（只有一條 DCT/量化 lane），4:2:0 為 2.25 clk/px。三條 lane 的版本沒有做（熵編碼器也要跟著加速，見設計取捨第 9 節）。
- 4:2:0 需要 16 行 strip，strip buffer 變成 96 顆 DP16KD（本版本所有模式共用）。
- Huffman 表為標準 Annex-K 表，或 v4.0 的 `CTRL.OPTIMIZE` 最佳化表（`optimize=True`）；基線循序或 v4.1 progressive；restart marker（v4.2）支援 baseline 與 OPTIMIZE、不支援 progressive；8-bit 樣本、WIDTH ≤ 2048。
- **OPTIMIZE 需要同一張畫面送兩次**（第一趟統計、第二趟編碼）：時間約 2 倍，來源 buffer 多讀一次；無法重送畫面的來源請保持關閉。RTL 支援灰階／4:4:4／4:2:0，可搭配 restart interval（golden 另外涵蓋 4:2:2）。
- **同時只處理一張畫面**：下一個 SOF 要等前一個檔案的 EOI 被接收後才會開始。
- 因錯誤而中止的檔案仍是可解碼的完整 JPEG，剩餘區域以 0 樣本補滿（規格允許任意截斷檔）。
- 量化表是即時讀取的，只能在畫面之間（`STATUS.busy = 0`）寫入。
- 比較表取自其他專案的 README，數字來自其他平台，本專案未重現。
- **解碼器（v3.0）：**
  - v4.2 乾淨室中在 ECP5-85 上為 56.14–56.45 MHz（3 個 seed），沒有達到 74.25 MHz。
  - Huffman 解碼最多每 clock 0.5 個符號。
  - 一次只處理一個檔案：下一個 SOI 要等前一張圖完全送出 `m_axis`。
  - 像素一致只保證 libjpeg 能無 warning 解完的串流；壞掉的 scan 會回報錯誤碼並補完該張圖（docs/dec_spec.md §4）。
  - 真實編碼器不會產生的區塊，比對對象是 Pillow 的 AVX2 路徑（x86-64）；沒有 SIMD 或非 x86 的 libjpeg-turbo 在這些區塊上可能不同。
  - 不支援：progressive、多個 scan、其他取樣比例（4:2:2 和 restart interval 已在 stretch 1–2 加入）。
  - 支援 4:2:0 的代價是 116 個 DP16KD。

## 與 ISP 串接（介面約定，本專案未實作）

編碼器使用與作者其他影像 IP 相同的 AXI4-Stream video 慣例，因此 RAW → ISP → JPEG 只是直接接串流：

| 訊號 | 約定 |
|---|---|
| `TDATA[23:0]` | RGB 依 Xilinx UG934：G = [7:0]、B = [15:8]、R = [23:16]（灰階：Y 在 [7:0]） |
| `TUSER[0]` | 每張畫面第一個像素標 SOF |
| `TLAST` | 每行最後一個像素標 EOL |
| 順序 | raster 順序，每拍一個像素，LSB 對齊 |
| 畫面大小 | SOF 之前要把 ISP 輸出尺寸（與 MODE）寫進 WIDTH/HEIGHT；SOF 時鎖存 |
| 背壓 | 編碼器會拉低 `s_axis_tready`（strip buffer 滿、彩色 2.25–3 clk/px、編碼率 > 8 b/sample）；不能停的 ISP 需要行 FIFO 或以編碼器的速率輸出 |
| 錯誤 | ISP 送出短行、長行或畫面中途 SOF 時，該檔案會乾淨地結束（EOI + TLAST），下一張畫面照常編碼（`docs/spec.md` 第 3 節） |

示範做法：把 ISP 設成 RGB 輸出、接成 `isp_top → jpeg_enc_top`，再拿 ISP golden RGB 輸出經 Pillow 編碼的結果比對 .jpg。ISP RTL 在另一個專案，所以本 repo 不包含這個示範。

## 執行方式（重現步驟）

在全新 clone 的目錄中：

```bash
./run_all.sh            # = make venv && make all
                        #   make venv：建立 .venv（下表的 pip 套件），並把 SymbiYosys（yosys-0.33 tag）clone、安裝到 tools/
                        #   make all ：versions、data、golden、lint、unit、sim、protocol、fuzz、coverage、formal、synth、pnr、
                        #              dec*、opt*、prog*、dri_sim、docs，最後產生 reports/summary.json 與 reports/summary.md
                        #              （README 表格再依這份 summary 重新產生）
make sim                # 只跑 SHA 比對回歸（Verilator）
make dec                # 解碼器：golden gate、像素回歸、round trip、壞檔/背壓/定向測試、覆蓋率、P&R
make unit formal pnr    # 個別步驟，見 Makefile
```

任何步驟失敗時 `make all` 會以非 0 結束；每個步驟的 log 在 `build/log_<step>.txt`。若
`PIL.features.version('libjpeg_turbo') != '3.2.0'`，`make all` 會立即停止（oracle 必須完全一致）。v4.2 乾淨室
在一台 4 核心 x86-64 Linux 機器上約需 75 分鐘；預設 Pillow 走 AVX2 IDCT 路徑（x86-64）。

`make venv` 需要網路（PyPI，以及 github.com 取得 SymbiYosys）；系統工具需事先安裝。乾淨室使用的版本（`reports/versions.txt` 與乾淨室的 `.venv`）：

| 工具 | 使用版本 |
|---|---|
| OS / 編譯器 | Ubuntu 24.04 x86-64、g++ 13.3、GNU Make 4.3、git 2.43 |
| Python | 3.13.18 |
| Yosys（gate flow、`yosys-abc`、`yosys-smtbmc`） | 0.33 |
| Icarus Verilog | 12.0 |
| Verilator | 5.020 |
| nextpnr-ecp5 / ecppack | 0.6 / Project Trellis 1.4 |
| SymbiYosys | `yosys-0.33` tag（由 `make venv` 建置），搭配 Z3 4.8.12 |
| Pillow / libjpeg-turbo | 13.0.0 / 3.2.0（固定版本；oracle） |
| opencv-python-headless | 5.1.0.95（固定版本） |
| cocotb | 2.1.0（固定版本） |
| numpy、scipy、scikit-image、scikit-learn、matplotlib、imageio、yowasp-yosys、pytest | 2.5.5、1.18.1、0.26.0、1.10.0、3.11.2、2.39.0、0.72、9.2.0（`make venv` 未固定版本） |
| Vivado / Vitis HLS | 2024.1 — **未安裝，腳本尚未執行（NOT RUN）** |

## 參考文獻與致謝

- ITU-T T.81（ISO/IEC 10918-1）Annex K 標準表、Annex F 熵編碼。
- Independent JPEG Group，libjpeg（`jfdctint.c`、`jccolor.c`、`jcdctmgr.c`、`jcparam.c`）。
- libjpeg-turbo（`compute_reciprocal()` 量化方法），https://libjpeg-turbo.org。
- C. Loeffler, A. Ligtenberg, G. Moschytz, "Practical fast 1-D DCT algorithms with 11 multiplications", ICASSP 1989。
- OpenCores / freecores `jpegencode`、OpenCores `mkjpeg`、lcapossio/mjpegZero：僅閱讀參考，未使用其程式碼。
- 測試影像：scikit-image 內附資料；scikit-learn 內附的 `china.jpg`（Flickr 使用者 danielbuechele）與 `flower.jpg`（Flickr 使用者 vultilion），皆為 CC BY 2.0；影像在執行時從已安裝的 Python 套件載入。本 repo 只包含衍生內容：`docs/img/` 的 README 圖，以及 `tb/sv/vectors/*.px.hex` 與 `scripts/vitis_hls/dct_quant_vectors.txt` 中的小塊像素裁切。來源與授權見 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

## 授權

MIT，Copyright (c) 2026 the author。見 [LICENSE](LICENSE)。第三方內容見 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
