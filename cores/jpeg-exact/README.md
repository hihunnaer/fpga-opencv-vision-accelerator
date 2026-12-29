# jpeg-exact

**A synthesizable SystemVerilog baseline (SOF0) JPEG encoder — AXI4-Stream pixels in, complete `.jpg` bytes out — whose output SHA-256 equals Pillow 13.0.0 / libjpeg-turbo 3.2.0 for every tested size (1x1 … 1920x1080), quality (1 … 100), random quantization table and back-pressure pattern, in grayscale, 4:4:4 and 4:2:0 colour (Pillow's default RGB save).**

**v3.0 adds the reverse direction:** a baseline JPEG **decoder** in RTL (`rtl/dec/`) whose output pixels equal Pillow's decode on 674/674 test files (Pillow files at q 1..100, this project's encoder output, crafted corner cases). See [v3.0: baseline JPEG decoder](#v30-baseline-jpeg-decoder-pixels--pillow). v4.0 adds optimized Huffman tables (`optimize=True`), v4.1 a progressive mode (`progressive=True`) and v4.2 encoder restart intervals (`restart_marker_blocks`), all byte-identical to Pillow in RTL simulation.

**Status:** all results come from RTL simulation, formal proofs and open-source synthesis / place-and-route reports. **The design has never run on a physical FPGA board**, and the Vivado / Vitis scripts are **NOT RUN** (see [Limitations](#limitations)). The numbers below are from the v4.2 clean-room run (`./run_all.sh` in a fresh checkout, 29/29 steps, every gate PASS).

[繁體中文說明 README.zh-TW.md](README.zh-TW.md)

Anyone can re-run the claim: `make all` encodes every case in RTL simulation (Verilator), encodes the same pixels with `PIL.Image.save(..., 'JPEG', optimize=False, progressive=False, subsampling=0 or 2)`, and compares SHA-256 — header segment and entropy-coded scan separately.

![RTL quality sweep: one photo encoded by the RTL at q = 1..100](docs/img/quality_sweep.gif)

*Every frame above is a file written by the RTL simulation (astronaut 256x192, 4:4:4, q = 1..100), decoded by Pillow; the overlay shows file size, bits/pixel, PSNR and whether the RTL file equals Pillow's (100/100 do, `reports/quality_sweep.csv`).*

## SHA-256 table (hero)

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

## Results (all regenerated by `make all`)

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

> **What is new vs my Sobel-HLS and rtl-portfolio repos**
> - **An external oracle, not a self-written model, defines "correct":** every file is compared bit-for-bit with libjpeg-turbo through Pillow. Sobel-HLS and rtl-portfolio were verified against my own reference models only.
> - **Variable-rate output:** fixed 1 sample/clk in, 0–27 bits/clk of Huffman code out, 1 byte/clk on the wire. The design has to propagate stalls from the output back to `s_axis_tready` through 12 stages and size its buffers analytically (8 bit/sample knee). The earlier repos are fixed-rate image filters.
> - **Formal proof** (SymbiYosys `abc pdr`, unbounded) of the bit packer and byte stuffer, with mutants to show the properties are not vacuous.
> - **A divider-free quantizer proven exhaustively** (8.4 M input pairs) before any RTL.
> - **A documented P&R timing-closure history** (from 49.5 MHz, in eleven steps, each re-verified byte-exact) in `docs/design-decisions.md` §8.

## Block diagram

```text
 s_axis (24b, TUSER=SOF, TLAST=EOL)          AXI4-Lite: CTRL/MODE, WIDTH, HEIGHT, QTAB, STATUS, counters
   │
 frame_guard ─ x/y vs shadowed WIDTH/HEIGHT; sticky errors; on error: fill rest of frame, EOI, wait for SOF
   │ skid
 rgb2ycc ───── libjpeg jccolor (SCALEBITS 16), bypassed in gray mode
   │ skid
 strip_reader ─ 2 banks x 16 lines x 2048 x 24b (96 DP16KD); block reader in MCU order,
   │            coordinate clamp = libjpeg edge replication; 4:2:0: 2x2 average with
   │            alternating bias, Cb+Cr in one pass (Cr replay buffer), dummy Y blocks
 dct2d ─────── row dct1d (12 MULT) → transpose 2x8x8 s16 → column dct1d (12 MULT) → 2 result slots
   │ skid
 quantizer ─── reciprocal ROM[Q] {fq,c,r} + 1 multiplier, table by component
   │ skid
 symbol_gen ── zig-zag RAM 2x64 → 3-stage fetch (read, DC diff, size/mag) → run/ZRL/EOB FSM
   │
 huff_enc ──── Annex-K luma/chroma DC/AC ROMs → {len ≤ 27, bits}
   │
 code FIFO ─── 512 x 33 (absorbs per-block bursts above 8 bit/sample)
   │
 bit_packer ── 64-bit accumulator, 1 byte/clk, 1-padding at the end
 byte_stuffer  0xFF → 0xFF 0x00
 out_fifo ──── 2 KB
   │
 out_mux ───── header ROM template (patched SOF0 H/W, DQT payloads) → scan → EOI
   │
 m_axis (8b, TLAST on the final 0xD9)
```

Throughput: 1 sample/clk (gray 1 px/clk, 4:4:4 1 px per 3 clk, 4:2:0 ideally 2.25 clk/px; the fused Cb/Cr pass
cut 4:2:0 from 3.03 to 2.28 measured clk/px on 512x512 and 1920x1080, `docs/design-decisions.md` §9). Measured on large frames:
1.008 (1920x1080) – 1.017 (640x480) cycles/sample in gray below 8 coded bits/sample; above it the
1 byte/clk output stalls the input by design (`docs/design-decisions.md` §4).

| | |
|---|---|
| ![stall scatter](docs/img/stall_scatter.png) | ![cycles per sample](docs/img/cycles_per_sample.png) |
| Input stall cycles vs coded bits/sample, with the analytic bound max(0, b/8 − 1). | Cycles/sample by content (small frames include per-frame header and last-strip drain). |

![gallery](docs/img/gallery.png)

*RTL output files decoded by Pillow.* ![quality curve](docs/img/quality_curve.png)

## Implementation (ECP5 LFE5U-85F)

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

<!-- GEN:fmax_en -->
Post-route Fmax over 3 seeds: **61.45–75.23 MHz** (median 67.46); the 74.25 MHz (720p60 pixel clock) target is met on **1/3 seeds** in this run.
<!-- /GEN:fmax_en -->
Timing was improved in eleven pipelining steps from an initial 49.5 MHz; the history is in
[docs/design-decisions.md](docs/design-decisions.md) §8. That history ended at 79.48–80.44 MHz for the
v2.0 encoder. The v4.2 build measured here (with the progressive coefficient buffer, 198/208 DP16KD in
total) reaches 61.45–75.23 MHz depending on the seed.

## Comparison with other open RTL JPEG encoders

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

## Verification

| layer | what | evidence |
|---|---|---|
| golden model | `golden/jpeg_ref.py` (NumPy int64) == Pillow on every case before RTL; marker layout parsed from Pillow files | `reports/golden_gate.json` |
| quantizer | reciprocal scheme == exact rounded division, all \|x\| ≤ 16384, Q 1..255 | `golden/quant_recip.py` |
| unit (cocotb 2.1 on Icarus) | DCT coefficients, quantized blocks, symbols, stuffed scan bytes, strip reader, colour conversion, top — vs golden taps with random valid/ready | `reports/unit_tests.json` |
| system (Verilator C++ harness) | every case under 5 TREADY profiles x 3 seeds with 20% random TVALID gaps; 1080p at 100/90/bursty; protocol checks (TLAST only on final 0xD9, no byte before SOF, payload stable under stall) | `reports/sha_table.csv`, `reports/sim_summary.json` |
| errors | mid-frame SOF, short line, long line, missing SOF; sticky bits, counters, next frame identical | `reports/protocol.md` |
| formal | packer + stuffer: bits in == bits out, 0xFF→0x00, no loss/dup, AXI stability; `abc pdr` proof + 2 mutants | `reports/formal.md` |
| coverage | Verilator line coverage; Annex-K symbol coverage per table (crafted DCT-basis images + crafted tables) | `reports/coverage/summary.md`, `reports/symbol_coverage.md` |
| lint | `verilator --lint-only -Wall` clean, `yosys check -assert`, no latches | `make lint` |

## v3.0: baseline JPEG decoder (pixels == Pillow)

`rtl/dec/jpeg_dec_top.sv` decodes a JFIF byte stream (AXI4-Stream, 1 byte per beat, TLAST ends a
file) into raster pixels on the same AXI4-Stream video convention the encoder consumes
(UG934 RGB: G [7:0], B [15:8], R [23:16]; gray Y in [7:0]; TUSER = SOF, TLAST = EOL; CSR option
for YCbCr 4:4:4 output). Every pixel equals `numpy.asarray(Image.open(f))` with Pillow 13.0.0 /
libjpeg-turbo 3.2.0 defaults: islow integer IDCT, fancy h2v2 upsampling for 4:2:0 (replication
when the chroma width is <= 2), jdcolor's fixed-point YCbCr->RGB, libjpeg's colour-space rules
(JFIF / Adobe transform / R-G-B component IDs), the Annex K tables for DHT-less (Motion-JPEG) files,
and the arithmetic of libjpeg-turbo's AVX2 IDCT that Pillow runs on x86-64. Supported: baseline 8-bit Huffman,
1 component (any legal H/V) or 3 components at 4:4:4 / 4:2:0, any DHT/DQT tables, WIDTH 1..2048,
HEIGHT 1..65500.
Restart intervals (DRI/RSTn) and 4:2:2 are supported (stretch). The Huffman table builder + parallel lookup is proved equal to an Annex C decoder with SymbiYosys for every table the parser accepts (`make dec_formal`, two-part proof + 5 mutants). Progressive, arithmetic, 12-bit, CMYK and other sampling factors are rejected with an error code and never hang
(spec: [docs/dec_spec.md](docs/dec_spec.md)).

```
s_axis (bytes) -> dec_parser --scan bytes (FF00 removed, markers end the scan)--> dec_huff
                    |  DQT / DHT / SOF / SOS                                         | {k, value} records
                    v                                                                v
                 tables (Q, Huffman BITS/HUFFVAL -> maxcode/valoffset builder)    dec_idct: dequant ->
                                                                                  islow column pass ->
dec_out: 16-line Y + 8-line Cb/Cr strips (3/4 slots) <- 64 samples / block ----- row pass + range limit
   -> h2v2 fancy upsampler (row buffer) -> YCbCr->RGB (jdcolor constants) -> skid -> m_axis (pixels)
```

![RTL decoder output vs Pillow](docs/img/dec_result.png)

*Frames decoded by the RTL (Verilator, bursty TREADY) and their difference from Pillow's decode of the same file (`scripts/dec_figure.py`).*

![camera -> RTL encoder -> RTL decoder](docs/img/e2e.gif)

*End to end (`make dec_e2e`): each camera frame is encoded by the encoder RTL, and the bytes equal Pillow's save; the bytes are decoded by the decoder RTL, and the pixels equal Pillow's decode. 24/24 frames, bursty back-pressure on both cores.*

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

How the gates are checked: `make dec` runs the golden decoder against Pillow, then the Verilator
harness on every file under five TREADY profiles with random TVALID gaps, the encoder->decoder round
trip, 1000 corrupt-file seeds (truncation and bit flips; each followed by a good file that must
decode exactly), random back-pressure and directed error streams, then ECP5 synthesis and P&R.

Design notes (details in [docs/design-decisions.md](docs/design-decisions.md) §10):
- **Huffman:** canonical decoding with all 16 code lengths compared in parallel against `maxcode`.
  The value index comes from `code + (valptr - mincode)`, which the 16-cycle table builder
  precomputes. A symbol takes two clocks (code length, then value + magnitude). The first version
  did one symbol per clock and closed at 17 MHz (bug B29).
- **IDCT:** a 1-D 8-point islow unit, 12 constant multipliers, applied to columns and then rows,
  with jidctint.c's exact descale, fudge factor and 1024-entry range-limit wrap.
- **Broken scans:** a code that matches nothing is decoded exactly like libjpeg, as symbol 0 after 17 bits,
  with STATUS bit13 set as a warning. When the data ends early, the decoder reports error 5 and
  completes the frame with zero-coefficient blocks, where libjpeg warns and pads with zero bits.
  Pixels are promised for every supported stream that libjpeg decodes without a warning, including
  the corner cases two independent review passes found (bug log B32–B37).
- **Which libjpeg-turbo:** for blocks no real encoder produces (dequantised values beyond 16 bits),
  libjpeg-turbo's C and AVX2 IDCTs disagree. Pillow on x86-64 runs AVX2, and the decoder follows it.
  The model was derived by fuzzing crafted files against Pillow (docs/dec_spec.md §4.2).

## v4.2: restart intervals in the encoder (Pillow `restart_marker_blocks`)

A new register `RESTART` (0x3C, MCUs, 0 = off) makes the encoder write a DRI segment and
RSTn markers exactly like libjpeg's `restart_interval`, for baseline and OPTIMIZE, in gray, 4:4:4
and 4:2:0. Restart markers let a decoder resynchronise after a corrupted byte and split a scan
into independently decodable pieces. Before v4.2 only the decoder and the golden model had them.
symbol_gen resets the DC predictors and sends a restart token. bit_packer pads with 1-bits and
emits `FFD0+m` unstuffed. out_mux inserts DRI before SOS. PROGRESSIVE ignores RESTART (spec §9).

* RTL: 120/120 random frames (60 baseline, 60 OPTIMIZE; intervals 1..65535 MCUs, including
  interval == MCU count; 1 972 RSTn markers) byte-exact against Pillow under random back-pressure.
  Every file decodes pixel-exact on the v3.0 decoder RTL. The 5 directed sequences pass: DRI then
  no DRI on the same core, OPTIMIZE+DRI then baseline+DRI, PROGRESSIVE ignoring RESTART, RESTART
  changed between the OPTIMIZE passes, and interval 1 with a slow sink (`reports/dri_sim.md`,
  `make dri_sim`).
* An independent review of the change found one bug: OPTIMIZE pass 2 accepted a RESTART value
  changed after pass 1. A changed interval now starts a new pass 1 (bug log B45).
* Timing: the restart term lengthened the OPTIMIZE `miss` path. That flag is now decided one
  stage later. Two further path cuts were tried and reverted: with 198/208 EBR used, placement
  noise between builds is larger than their effect (bug log B44). The delivered build's worst seed
  is 61.45 MHz (out_fifo EBR -> output byte mux, 9.2 ns of routing); the best is 75.23 MHz.

## v4.1: progressive encoder (Pillow `progressive=True`)

`CTRL.PROGRESSIVE` (bit 5) produces exactly the file Pillow `save(..., progressive=True)`
writes: libjpeg's `jpeg_simple_progression` scan script (10 scans for YCbCr, 6 for gray), each
scan with its own optimized tables, EOBRUN and refinement correction bits as in `jcphuff.c`. The
frame is sent once; its quantized coefficients go into an on-chip buffer of 1800 blocks
(320x240 4:2:0). Then `rtl/prog_engine.sv` runs every scan as a counting pass, table generation
(the v4.0 unit), header, and emit pass.

* Golden (`golden/jpeg_enc_prog.py`): 1200/1200 Pillow and 400/400 OpenCV progressive files
  byte-exact, the OpenCV set including 4:1:1, 4:4:0 and DRI. Both stress cases (early EOBRUN from the
  correction-bit buffer, EOBRUN at 0x7FFF) are exact too (`reports/prog_golden.md`).
* RTL: 120/120 frames byte-exact under random back-pressure, plus directed tests: a frame too
  big for the buffer is refused, and PROGRESSIVE then baseline works. Both stress frames are exact on
  a large-buffer simulation build (`reports/prog_sim.md`).
* Cost: ~88 DP16KD for the buffer (198/208 in total), about 14 clocks per pixel, and Fmax
  70.8..74.9 MHz in the v4.1 build (61.45..75.23 MHz in the v4.2 build). Design choices, including BRAM vs SDRAM, are in docs/design-decisions.md §12.

## v4.0: optimized Huffman tables (libjpeg `optimize_coding`, two passes)

`CTRL.OPTIMIZE` (bit 4, default 0) makes the encoder produce exactly what Pillow
`save(..., optimize=True)` writes: Huffman tables built from the frame's own symbol counts. The
source sends each frame twice. Pass 1 counts symbols (4 tables x 256 x 30-bit counters in RAM).
A sequential unit (`rtl/huff_opt.sv`) then runs libjpeg's `jpeg_gen_optimal_table()`, in about
3k..13k clocks for photos. Pass 2 encodes with the new tables and emits the generated DHT
segments. With OPTIMIZE = 0 the output is unchanged.

* Golden (`golden/jpeg_enc_opt.py`, now also 4:2:2 and restart intervals): 1200 Pillow
  `optimize=True` files and 400 OpenCV `IMWRITE_JPEG_OPTIMIZE` files byte-exact
  (`reports/opt_golden.md`).
* Table generator vs the C function itself (ctypes into Pillow's libjpeg-turbo): 12 000
  distributions, golden and RTL, 0 mismatches, including about 2 900 that need the Annex K.2
  length limiting (`reports/opt_tgen.md`).
* RTL: 150 frames byte-exact under random back-pressure, plus 5 control-path scenarios; every
  file decodes pixel-exact on the v3.0 decoder RTL (`reports/opt_sim.md`).
* Cost and gain: about 2.0x the time of a single pass; photo files 1..7.6 % smaller, noise up to
  17 % (`reports/opt_perf.md`). Design choices are in docs/design-decisions.md §11.

## Limitations

- **Never run on hardware.** The design has never been run on a physical FPGA board. No bitstream has been loaded on a device. Every result in this README comes from RTL simulation (Verilator, Icarus + cocotb), formal proofs (SymbiYosys), and Yosys / nextpnr-ecp5 reports. Fmax figures are post-route static timing estimates, not measured on silicon.
- **Vivado / Vitis scripts are NOT RUN.** The scripts in `scripts/vivado/` and `scripts/vitis_hls/` have never been executed (no Vivado in the build environment). They are prepared for a Vivado host (Vivado 2024.1). The xc7z020 numbers in `reports/xc7z020_estimate.md` are Yosys `synth_xilinx` estimates, not Vivado results.
- **74.25 MHz is met only on some seeds** (post-route) on ECP5-85 speed 6 (v4.2 clean room: 1 of 3, 61.45–75.23 MHz; the 50 MHz gate on all; bug log B43, B44; see the P&R table; results vary by seed and even by checkout path, because Yosys net names feed nextpnr's placer). At 720p60 (74.25 Mpx/s) the encoder keeps up in grayscale only (4:4:4 needs 3 clk/px, 4:2:0 2.25 clk/px).
- **Colour throughput** is below 1 px/clk: 4:4:4 at 3 clk/px (one DCT/quantizer lane), 4:2:0 at 2.25 clk/px. A three-lane datapath was not built (it would also need a faster entropy coder; see design decisions §9).
- 4:2:0 costs memory: 16-line strips double the strip buffer to 96 DP16KD (for all modes in this build).
- Huffman tables: standard Annex K, or optimized with v4.0 `CTRL.OPTIMIZE` (`optimize=True`); baseline sequential or v4.1 progressive; restart markers (v4.2) for baseline and OPTIMIZE but not progressive; 8-bit samples, WIDTH ≤ 2048.
- **One frame in flight:** the next SOF waits until the previous file's EOI has been accepted.
- **OPTIMIZE needs the frame twice** (pass 1 counts, pass 2 encodes): about 2x the time and one extra read of the source buffer; a source that cannot replay frames keeps it off. RTL modes: gray / 4:4:4 / 4:2:0, with or without restart intervals (the golden model also covers 4:2:2).
- Error-terminated files are complete, decodable JPEGs whose remaining area is filled with zero samples (the spec allows any truncated file).
- Quantization tables are read live and must only be written between frames (`STATUS.busy = 0`).
- The comparison table is built from other projects' READMEs; their numbers are on other devices and were not reproduced here.
- **Decoder (v3.0):**
  - It closes at 56.14–56.45 MHz on ECP5-85 in the v4.2 clean room (3 seeds), not 74.25 MHz.
  - It decodes at most 0.5 Huffman symbols per clock.
  - It takes one file at a time: the next SOI waits until the previous frame has left `m_axis`.
  - Pixel identity is promised only for streams that libjpeg decodes without warnings. Broken scans get an error code and a completed frame instead (docs/dec_spec.md §4).
  - For blocks no real encoder produces, pixels match Pillow's AVX2 path (x86-64). A non-SIMD or non-x86 libjpeg-turbo can differ there.
  - Not supported: progressive, more than one scan, other sampling factors (4:2:2 and restart intervals were added as stretch 1–2).
  - 4:2:0 support costs 116 DP16KD.

## Chaining with an ISP (interface contract, not built here)

The encoder uses the same AXI4-Stream video convention as the author's other image cores, so a
RAW → ISP → JPEG chain is a plain stream connection:

| signal | contract |
|---|---|
| `TDATA[23:0]` | RGB per Xilinx UG934: G = [7:0], B = [15:8], R = [23:16] (gray: Y in [7:0]) |
| `TUSER[0]` | SOF on the first pixel of every frame |
| `TLAST` | EOL on the last pixel of every line |
| order | raster, one pixel per beat, LSB-aligned |
| frame size | the ISP's output size must be written to WIDTH/HEIGHT (and MODE) before the SOF; they are shadowed at SOF |
| back-pressure | the encoder deasserts `s_axis_tready` (strip buffer full, colour modes at 2.25–3 clk/px, coded rate > 8 b/sample); an ISP that cannot stall needs a line FIFO or must run at the encoder's rate |
| errors | a short/long line or a mid-frame SOF from the ISP aborts that file cleanly (EOI + TLAST) and the next frame is encoded normally (`docs/spec.md` §3) |

A demo would instantiate `isp_top → jpeg_enc_top` with the ISP in RGB-output mode and compare the
resulting .jpg against Pillow encoding of the ISP's golden RGB output; it is not part of this repository
because the ISP RTL lives in another project.

## Run it (reproduction)

From a fresh clone:

```bash
./run_all.sh            # = make venv && make all
                        #   make venv: creates .venv (pip packages below), clones and installs SymbiYosys (yosys-0.33 tag) into tools/
                        #   make all : versions, data, golden, lint, unit, sim, protocol, fuzz, coverage, formal, synth, pnr,
                        #              dec*, opt*, prog*, dri_sim, docs, then reports/summary.json + reports/summary.md
                        #              (and the README tables regenerated from that summary)
make sim                # SHA campaign only (Verilator)
make dec                # decoder: golden gate, pixel campaign, round trip, corrupt/back-pressure/directed, coverage, P&R
make unit formal pnr    # individual steps; see Makefile
```

`make all` exits non-zero if any step fails; each step's log is in `build/log_<step>.txt`. It stops at once if
`PIL.features.version('libjpeg_turbo') != '3.2.0'` (the oracle must be exact). The v4.2 clean room took about
75 minutes on a 4-core x86-64 Linux machine; Pillow's AVX2 IDCT path is assumed (x86-64).

`make venv` needs network access (PyPI and github.com for SymbiYosys). The system tools must already be installed.
Versions of the clean-room run (`reports/versions.txt` and the clean room's `.venv`):

| tool | version used |
|---|---|
| OS / compiler | Ubuntu 24.04 x86-64, g++ 13.3, GNU Make 4.3, git 2.43 |
| Python | 3.13.18 |
| Yosys (gate flow, `yosys-abc`, `yosys-smtbmc`) | 0.33 |
| Icarus Verilog | 12.0 |
| Verilator | 5.020 |
| nextpnr-ecp5 / ecppack | 0.6 / Project Trellis 1.4 |
| SymbiYosys | `yosys-0.33` tag (built by `make venv`), with Z3 4.8.12 |
| Pillow / libjpeg-turbo | 13.0.0 / 3.2.0 (pinned; the oracle) |
| opencv-python-headless | 5.1.0.95 (pinned) |
| cocotb | 2.1.0 (pinned) |
| numpy, scipy, scikit-image, scikit-learn, matplotlib, imageio, yowasp-yosys, pytest | 2.5.5, 1.18.1, 0.26.0, 1.10.0, 3.11.2, 2.39.0, 0.72, 9.2.0 (not pinned by `make venv`) |
| Vivado / Vitis HLS | 2024.1 — **not installed, scripts NOT RUN** |

## Repository map

`rtl/` encoder (`jpeg_enc_top.sv`, `pnr_wrapper.sv`, `gen/` ROMs generated from the golden model) · `rtl/dec/` decoder (`jpeg_dec_top.sv`, `dec_pnr_wrapper.sv`) · `golden/` reference models (`jpeg_ref.py` encoder, `jpeg_dec_ref.py` decoder) · `tb/verilator/` C++ harness · `tb/cocotb/` unit tests · `tb/sv/` plain SV smoke test (also for xsim) · `formal/` SymbiYosys · `scripts/` case matrix, runners, Pillow comparison, PPA, figures · `docs/` spec, design decisions, bug log, Chinese walkthrough.

## References and acknowledgements

- ITU-T T.81 (ISO/IEC 10918-1), Annex K tables; Annex F entropy coding.
- Independent JPEG Group, libjpeg (`jfdctint.c`, `jccolor.c`, `jcdctmgr.c`, `jcparam.c`).
- libjpeg-turbo (`compute_reciprocal()` quantizer scheme), https://libjpeg-turbo.org.
- C. Loeffler, A. Ligtenberg, G. Moschytz, "Practical fast 1-D DCT algorithms with 11 multiplications", ICASSP 1989.
- OpenCores / freecores `jpegencode`; OpenCores `mkjpeg`; lcapossio/mjpegZero — read for context, no code reused.
- Test images: scikit-image bundled data; `china.jpg` (Flickr user danielbuechele) and `flower.jpg` (Flickr user vultilion), both CC BY 2.0, bundled with scikit-learn (`sklearn/datasets/images/README.txt`); the images are loaded from the installed Python packages at run time. The repository contains only derivatives: the README figures in `docs/img/` and small pixel crops in `tb/sv/vectors/*.px.hex` and `scripts/vitis_hls/dct_quant_vectors.txt`. Sources and licences: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## License

MIT, Copyright (c) 2026 the author. See [LICENSE](LICENSE). Third-party content: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
