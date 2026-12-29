# Comparison with other open-source JPEG encoder cores

Fetched on **2026-12-04**. Every cell for the other projects quotes or paraphrases only what
that project's README says. A cell reads "not stated" when the README does not say it. Facts
taken from somewhere other than the README (a source-file header, the repository file list)
are marked *(not in README)* and say where they come from.

> **Version note:** this page was written for the v1.0 encoder. The jpeg-exact resource and Fmax cells
> below (LUT4 7,196, 74.75–76.42 MHz) are v1.0 numbers. The current v4.2 build is larger and slower
> (core LUT4 11,788, DP16KD 198, post-route Fmax 61.45–75.23 MHz on 3 seeds, 74.25 MHz met on 1/3);
> see the README "Implementation" section and `reports/ppa.md`.

| Project | Source fetched | Commit (HEAD on fetch date) | README file |
|---|---|---|---|
| lcapossio/mjpegZero | https://github.com/lcapossio/mjpegZero | `90bc0c46d2c2c4bda1020113f306a5f17dcc5f2f` (committed 2026-10-10, "Merge pull request #13 from lcapossio/docs/logo") | `README.md` |
| freecores/jpegencode | https://github.com/freecores/jpegencode | `1cd7f75b5f7f2c2e99640b1fd42f7f875b081044` (committed 2022-10-31, "Add FuseSoC support and Github CI actions") | `Readme.doc` (a Word 97 file; the repository has no Markdown README, so GitHub does not render one). Text pulled out with `strings`. |
| mkjpeg (OpenCores) | Not fetched: `https://github.com/freecores/mkjpeg` returned HTTP 403 from the build environment, `git ls-remote` asked for credentials, and `opencores.org` was unreachable (CONNECT 403). | — | Not compared. I could not check any claim for it, so it has no row. |

## Summary table

| | **jpeg-exact (this repo)** | **lcapossio/mjpegZero** | **freecores/jpegencode** |
|---|---|---|---|
| **Byte identity with libjpeg** | **Yes, required by the spec.** Every run's SHA-256 is compared with the golden model and with Pillow 13.0.0 / libjpeg-turbo 3.2.0, header and scan separately, across 5 TREADY profiles x 3 seeds with random TVALID gaps (counts: README hero table, `reports/sim_summary.json`, `reports/fuzz.json`). | **Not claimed.** The README checks the RTL against its *own* Python reference: "max coefficient difference ≤ 1 (fixed-point rounding tolerance)". It reports PSNR (e.g. 42.38 dB coefficient-level PSNR vs the Python reference at Q95 512x512). Byte-exactness is claimed only for "HW and RTL simulation outputs". | **No.** The README says: "the values calculated by this core will be slightly different than the exact values calculated with better precision". The core does not emit a file: "The JPEG encoder core does not create the jpeg header file. Also, the FFD9, end of scan marker, needs to be added". |
| **Output back-pressure (TREADY)** | **Yes.** `m_axis_tready` is honoured; the payload is held stable while `TVALID && !TREADY` (formal property P5 in `reports/formal.md`, checked every cycle by the harness). The regression runs TREADY profiles 100 / 90 / 50 / 10 / bursty (`reports/sha_table.md`). | **No.** "**No backpressure.** The output has no `tready` signal — the consumer must always accept data when `tvalid` is asserted." The README suggests "a small FIFO (256–512 bytes)" when the sink can stall. The LiteX wrapper adds a FIFO and a sticky `jpeg_overflow` flag. | **Not stated.** The README lists only an output strobe (`data_ready`, plus `eof_data_partial_ready` for the last word) on a 32-bit `JPEG_bitstream` bus. No ready input is described. The input also has a timing rule: "a delay of at least 13 clock cycles before inputting the next block". |
| **Colour modes** | Grayscale, 4:4:4 and 4:2:0 YCbCr (4:2:0 = Pillow's default RGB save, incl. libjpeg's dummy blocks and h2v2 rounding). Input is RGB in UG934 order, converted on chip with libjpeg `jccolor.c` arithmetic. Mode is chosen per frame through `CTRL.MODE` (`docs/spec.md`). | "**Chroma**: YUV 4:2:2 (H=2, V=1 subsampling)". Input is YUYV, or RGB with `RGB_INPUT=1` through a BT.601 converter. | The input is 24-bit RGB ("8 bits each for the Red pixel, Green pixel, and Blue pixel"). Chroma subsampling is not stated. *(Not in README: the repository has separate `y_*`, `cb_*` and `cr_*` DCT, quantizer and Huffman modules.)* |
| **Tables** | Two 64-entry q-tables, programmable over AXI4-Lite. Annex-K Huffman tables. | "Standard Huffman tables (Annex K), standard quantization tables". Quality is 1–100, set at runtime (full mode) or at synthesis (lite mode). | Fixed when the core is compiled: "they are not programmable from an external processor". |
| **Image size** | WIDTH 1..2048, HEIGHT 1..65500, set at runtime; out-of-range sizes are refused with STATUS bit12. Any size; edges are replicated in hardware. | Set by parameters `IMG_WIDTH` ("multiple of 16") and `IMG_HEIGHT` ("multiple of 8"). | The caller must "extend the pixel data" to whole 8x8 blocks and send the input block by block. |
| **Licence** | MIT (`LICENSE`). | "Apache License 2.0 + Commons Clause v1.0 … **Commercial use** … requires written permission from the author." | Not stated in `Readme.doc`. *(Not in README: the header of `jpeg_top.v` reads "Copyright (C) 2009 David Lundgren … may be used and distributed without restriction provided that this copyright statement is not removed", followed by an AS-IS disclaimer.)* |
| **Resources** | Lattice ECP5 LFE5U-85F, Yosys 0.33 `synth_ecp5`, core only (`reports/ppa.md`): LUT4 7,196, TRELLIS_FF 4,723, DP16KD 54, MULT18X18D 32. Placed with the wrapper: 11,251 TRELLIS_COMB. Yosys estimate for xc7z020 (not Vivado): LUT 6,032, FF 3,218, BRAM36-equivalent 25.5, DSP48E1 32 (`reports/xc7z020_estimate.md`). | Encoder core on XC7A100T, Vivado, post-synthesis: 2,917 LUT / 1,254 FF / 16 BRAM tiles / 24 DSP (Verilog, `LITE_MODE=0`, 1920x1080). 2,600 LUT / 1,199 FF / 11 BRAM / 21 DSP (`LITE_MODE=1`, 1280x720, Q95). | Virtex-5, synthesised "in blocks, as there were not enough resources in a single Virtex-5 device": DSP48E 224, FDRE 19,806 (plus other FD* types), LUT1–LUT6 2,491 / 3,057 / 5,791 / 702 / 796 / 1,122, RAMB36 3. |
| **Fmax** | ECP5-85 speed 6, nextpnr-ecp5 0.6, post-route, 3 seeds: post-route Fmax 74.75 / 75.05 / 76.42 MHz. The 50 MHz gate and the 74.25 MHz target are both met on 3/3 seeds. | "Both modes run at 150 MHz" on XC7A100T. WNS of +0.171 to +0.309 ns is "**post-synthesis** for every row". The Arty A7-100T bitstreams "close timing". | "The maximum clock speed supported in a Virtex-5 device for this core is 290 MHz" (synthesis estimate; the core was synthesised in blocks). |
| **Verification approach** | (1) Golden Python model proven byte-identical to Pillow on 243 cases before any RTL was written (`reports/golden_gate.json`). (2) Exhaustive proof of the reciprocal quantizer: 8,356,095 cases, 0 mismatches (same file). (3) 7 cocotb unit tests, 0 mismatches (`reports/unit_tests.json`). (4) Verilator SHA-256 regression under 5 TREADY profiles with random TVALID gaps (`reports/sha_table.md`). (5) 16/16 error-injection scenarios (truncated frames, bad WIDTH, mid-frame soft reset), each followed by a good frame that must match Pillow (`reports/protocol.md`). (6) Random multi-frame fuzz against Pillow and a counter model (`reports/fuzz.json`). (7) SymbiYosys `abc pdr` proof of packer + stuffer, properties P1–P7, including bit values and 1-padding, plus 4 mutants that must fail (`reports/formal.md`). (8) Verilator line coverage 95.86 %, and Annex-K symbol coverage 100 % DC / 96.9–97.5 % AC (`reports/coverage/summary.md`, `reports/symbol_coverage.md`). | Three tiers. Tier 1: Python-only checks (Huffman ROM matches Annex K, quality tables). Tier 2: iverilog RTL sim in CI, comparing coefficients block by block with the Python reference at Q50/75/95 with tolerance ≤ 1, plus RGB, input-gap, minimum-width, EXIF and AXI-register tests. Optional Verilator coverage over six scenarios. Tier 3: Vivado 720p sim. Hardware: Arty A7-100T "pass Mandrill 720p HW test byte-exact" (hardware vs RTL sim). | "This core has been simulated on many raw images with different quantization and Huffman tables." There is one example testbench (`jpeg_top_TB.v`) on `ja.tif`. The header was made separately with "a matlab program". |
| **Proven on hardware** | No. A bitstream is generated for ECP5 (`reports/ppa.md`), but no board run is reported. | Yes: Arty A7-100T, including RTP/JPEG-over-UDP streaming. Arty S7-50 is "pending". | Not stated. |

## Our row in numbers (current reports)

`reports/ppa.md` and `reports/xc7z020_estimate.md` are from the 15:09 UTC run on 2026-12-04, after timing step v10
(`docs/design-decisions.md` §8). `reports/throughput_points.json` predates the timing steps, which added latency only.
Re-check all of them after the next `make all`.

| Metric | Value | Source |
|---|---|---|
| RTL vs Pillow, quick campaign | 332/332 runs, 166/166 cases (117 gray, 49 colour, 80 random-q-table), 20 % TVALID gap | `reports/sim_summary.json` |
| RTL vs Pillow, throughput campaign | 240/240 cases (178 gray, 62 colour, 94 random-q-table), TREADY 100 %, no gaps | `reports/tp_sim_summary.json` |
| Golden model vs Pillow | 243 cases, 0 mismatches; quantizer proof 8,356,095 cases, 0 mismatches | `reports/golden_gate.json` |
| ECP5 core resources (Yosys `synth_ecp5`) | LUT4 7,196, TRELLIS_FF 4,723, DP16KD 54/208, MULT18X18D 32/156, TRELLIS_DPR16X4 259 | `reports/ppa.md` |
| ECP5 post-route Fmax (3 seeds) | 74.75 / 75.05 / 76.42 MHz. The 50 MHz gate and the 74.25 MHz target are both met on 3/3 seeds. Critical path: strip-buffer EBR → byte select → reader FIFO. | `reports/ppa.md` |
| Throughput | Gray: 1 sample/clk (1.008 cycles/sample at 1920x1080 q75). 4:4:4: 1 px per 3 clk (1.003 cycles/sample at 1920x1080 q90). | `reports/throughput_points.json` |

## How to read the table fairly

* **Different goals.** mjpegZero targets live MJPEG video: 4:2:2, quality set at runtime,
  150 MHz on Artix-7, proven on hardware. jpeg-exact targets bit-exact reproducibility
  against a software reference, with full AXI4-Stream back-pressure. jpegencode is a 2009
  block-level scan generator with no header and no flow control.
* **The resource numbers are not comparable.** They come from three tool chains (Yosys on
  ECP5, Vivado on Artix-7, ISE-era synthesis on Virtex-5) and from different settings
  (mjpegZero reports post-synthesis WNS, ours is post-route). The configurations also
  differ (mjpegZero's BRAM grows with `IMG_WIDTH`; ours is sized for 2048-wide 4:4:4 strips,
  48 of the DP16KD blocks according to `docs/design-decisions.md` §5).
* **LUT counts.** mjpegZero is about 3k LUTs; we are about 7.2k ECP5 LUT4 (6,032 LUTs in the
  xc7z020 Yosys estimate). Part of that gap is a choice: our two 1-D DCT units are fully
  parallel (24 constant multipliers), and our quantization tables sit in 1,024 flip-flops
  with two 128:1 read muxes. A matrix-multiply DCT with a cosine ROM, which is how mjpegZero
  describes its DCT, cannot reproduce libjpeg's intermediate rounding. That is the trade.
