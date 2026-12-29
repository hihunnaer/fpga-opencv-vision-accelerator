# Gate summary

Overall: **PASS**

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
| make coverage | rc=0 | rc=0 | PASS |
| make data | rc=0 | rc=0 | PASS |
| make dec_cov | rc=0 | rc=0 | PASS |
| make dec_e2e | rc=0 | rc=0 | PASS |
| make dec_formal | rc=0 | rc=0 | PASS |
| make dec_golden | rc=0 | rc=0 | PASS |
| make dec_lint | rc=0 | rc=0 | PASS |
| make dec_pnr | rc=0 | rc=0 | PASS |
| make dec_robust | rc=0 | rc=0 | PASS |
| make dec_sim | rc=0 | rc=0 | PASS |
| make dec_synth | rc=0 | rc=0 | PASS |
| make docs | rc=0 | rc=0 | PASS |
| make dri_sim | rc=0 | rc=0 | PASS |
| make formal | rc=0 | rc=0 | PASS |
| make fuzz | rc=0 | rc=0 | PASS |
| make golden | rc=0 | rc=0 | PASS |
| make lint | rc=0 | rc=0 | PASS |
| make opt_golden | rc=0 | rc=0 | PASS |
| make opt_perf | rc=0 | rc=0 | PASS |
| make opt_sim | rc=0 | rc=0 | PASS |
| make opt_tgen | rc=0 | rc=0 | PASS |
| make pnr | rc=0 | rc=0 | PASS |
| make prog_golden | rc=0 | rc=0 | PASS |
| make prog_sim | rc=0 | rc=0 | PASS |
| make protocol | rc=0 | rc=0 | PASS |
| make sim | rc=0 | rc=0 | PASS |
| make synth | rc=0 | rc=0 | PASS |
| make unit | rc=0 | rc=0 | PASS |
| make versions | rc=0 | rc=0 | PASS |
