# h264-intra-rtl

**An H.264 encoder in SystemVerilog — Baseline (CAVLC) or Main profile (CABAC), I and P pictures, Intra4x4 + Intra16x16 prediction, motion estimation and in-loop deblocking — whose every bitstream decodes in FFmpeg to exactly the RTL's own (deblocked) reconstruction — and whose bytes are identical to a Python golden encoder that was itself checked against FFmpeg first.**

[繁體中文版 README](README.zh-TW.md)

> **Scope of the evidence.** Every number below comes from simulation (Verilator / Icarus), formal checks (Yosys), and open-source ECP5 synthesis + place & route (Yosys + nextpnr). The design has **never been run on a physical FPGA board**. Native FFmpeg 7.1.5 decoded all 23 frames from the five sample streams byte-for-byte against the reference YUV. Vivado (xc7z020) and JM remain untested. Results are those of release v2.1, reproduced from scratch in a clean-room `make all` run (PASS, 78 min 45 s on 4 cores).

| result | number (all measured, reproducible with `make all`) |
|---|---|
| golden encoder vs FFmpeg decode | **1572 frames, 134,440 MBs, 0 mismatching samples** (QP 0–51, 12 bundled photos + 14 synthetic kinds, 16x16 … 640x480, strict `err_detect`) |
| golden Intra4x4 vs FFmpeg | **720 frames, 0 mismatches**: all 9 modes, all 48 coded_block_pattern values, mixed I_NxN / I16x16 pictures |
| golden CABAC vs FFmpeg (v2.0) | **480 pictures (120 I / 360 P), 0 mismatches**, QP 0/10/22/28/37/51, cabac_init_idc 0/1/2; CABAC decode == CAVLC decode; all 3,086 context-init pairs + rangeTabLPS + transIdx equal to the tables inside libavcodec / libx264 / libx265 |
| RTL vs golden vs FFmpeg (Verilator) | **521 pictures / 73 scenarios, 0 mismatches** (130 CABAC pictures, 3,903 cabac_zero_words; 198 with Intra4x4; P pictures; multi-slice CAVLC + CABAC): bytes identical incl. TLAST, RTL reconstruction == golden == FFmpeg decode of the RTL bytes; 503 pictures under random valid/ready back-pressure (33 profiles, 73 seeds) |
| CABAC arithmetic engine, formal | per-bin datapath **proved equal to the standard's bit-serial encoder** from every reachable state (complete); output path (bitsOutstanding, FIFO, expander) bounded proof; planted mutants all caught (`reports/formal.md`) |
| CAVLC table coverage | every coeff_token (4×62 + 14), total_zeros (135 + 9) and run_before (42) entry exercised; level_prefix 15 escapes at every suffixLength 0–6 |
| ECP5 LFE5U-85F, nextpnr, **no** `--timing-allow-fail` | **50 MHz met on all 3 seeds** (seeds 1/2/3: 54.45 / 52.89 / 53.56 MHz) |
| resources | 48.9k LUT4 + 8.3k CCU2C, 25.4k FF, 155 DP16KD, 50 MULT18X18D — everything: CAVLC + CABAC, ME, reference store, deblocking, Intra4x4 (`reports/synth_ecp5.md`) |
| throughput | I16 only: 901 cycles/MB → **15.4 fps 720p at 50 MHz**; Intra4x4 on: ≤ 1346 cycles/MB; CABAC: 986–1393 cycles/MB (1 bin/clock engine, 0.66 bins/clock sustained at QP 16); P (ME ±8, QCIF pan): 5112 cycles/MB (CAVLC) / 5128 (CABAC) |
| CABAC vs CAVLC (v2.0, same decisions) | BD-rate **−7.6 % intra (8 photos), −16.4 % IDR + P (4 sequences)**; x264 Main restricted to our tools is only 0.4 / 0.8 % better, x264 Main `medium` 6.6 / 9.8 % (`reports/rd_cabac.md`) |
| quality vs libx264 (all-intra, CAVLC, same QP) | with Intra4x4: BD-rate **−10.7 % vs this encoder's I16-only mode**, −13.7 % vs x264 `ultrafast`, −9.9 % vs 16x16-only x264 with RDO+trellis, **+6.7 % vs x264 `medium`**; deblocking itself: −3.8 % |

![original / RTL reconstruction / FFmpeg decode](reports/triptych.png)

*Original / RTL reconstruction / FFmpeg decode of the RTL's bytes (640x480, QP 30, 236 kbit/frame): 0 differing samples.*
Moving sequence (original | RTL recon | FFmpeg): ![demo](reports/demo.gif)

> **How this differs from my other portfolio projects**
> | project | what it proves |
> |---|---|
> | Sobel HLS | HLS flow, streaming filter |
> | rtl-portfolio | hand-written RTL building blocks |
> | pcb-aoi | vision algorithm → hardware |
> | **h264-intra-rtl** | **a standard-conformant *video codec*: bit-exact entropy coding (CAVLC, Exp-Golomb, emulation prevention) + an in-loop reconstruction that must agree with an independent decoder (FFmpeg) to the last sample — encoder/decoder drift = 0** |

## What it does
- AXI4-Stream video in (UG934 4:2:2: `[7:0]`=Y, `[15:8]`=Cb/Cr alternating, TUSER=SOF, TLAST=EOL), vertical 4:2:2→4:2:0 `(a+b+1)>>1` in the MB-row buffer.
- Per picture: SPS + PPS + IDR slice(s) (one by default), Baseline, CAVLC, QP 0–51 fixed (CSR) or from the **frame-level rate controller** (CTRL[4], target bytes per picture; deterministic, so the RTL still matches the golden byte for byte under any back-pressure) (v1.4).
- **Any picture size 1x1 … 2048x2048**: padded to whole MBs in the front-end, SPS frame cropping (4:2:0 crops in steps of 2, so odd sizes decode one column/row larger) (v1.3).
- **CABAC, Main profile** (v2.0, CTRL[6]; cabac_init_idc 0–2 in CTRL[8:7]): context initialisation from the standard's (m, n) tables, every binarization / ctxIdxInc this encoder's syntax needs (I16 / I4 / I_PCM / P_L0_16x16 / P_Skip, mvd UEG3, levels UEG0), cabac_zero_words, a 1-bin-per-clock arithmetic engine whose bitsOutstanding runs never stall the bin loop. CAVLC stays selectable per picture; both reconstruct identically (same decisions). At equal QP CABAC saves 7.8 % of the bytes (intra) and 16.5 % (IDR + P) over CAVLC.
- **Multiple slices per picture** (v2.1, CTRL[16:9] = MB rows per slice, 0 = one slice): CAVLC and CABAC, I and P; neighbours in another slice are unavailable for prediction, nC, ctxIdxInc and mv prediction, contexts re-initialised per slice, cabac_zero_words counted per picture; deblocking still filters across slice edges. The slice height may change between pictures without an IDR.
- **P pictures** (v1.5): IDR + P_L0_16x16 / P_Skip with integer-pel full-search motion estimation (±8), median mv prediction, half-sample chroma MC, I_PCM fallback, in-loop deblocking with bS 0–4; on-chip reference store for pictures up to 176x144 (parameter), CTRL[5] + GOP register. At equal QP a camera pan needs 87 % fewer bytes than all-intra.
- **In-loop deblocking filter** (8.7: bS 4/3, alpha/beta/tC0, luma + chroma), switchable per picture (CTRL[2]); a rotating-window engine on the reconstruction path (v1.1).
- Intra16x16 luma (V/H/DC/Plane) and chroma (DC/H/V/Plane), SAD mode decision, ties → lowest mode number.
- **Intra4x4** (all 9 modes, top-right rule, predicted-mode coding, CBP me(v)): per block cost = SAD + λ(QP)·mode bits, I_NxN vs I16x16 per MB; enabled per picture with CTRL[3] (v1.2). The 144 predicted samples are constant wiring from 13 edge samples and their 2/3-tap filters — no multiplexers.
- 4x4 integer transform, 4x4 luma-DC Hadamard, 2x2 chroma-DC Hadamard, MF/qbits quantisation (f = 2^qbits/3), standard dequant + inverse transform reconstruction.
- **I_PCM fallback** when a level exceeds the Baseline CAVLC range (|level| > 2063).
- Annex-B byte stream out (AXI4-Stream, TLAST on the last byte of each picture), emulation prevention.
- Debug AXI4-Stream port with the RTL reconstruction; AXI4-Lite CSR (QP, size, frame/byte counters, sticky errors, debug-port enable).
- Protocol errors (early/missing EOL, SOF mid-frame) → legal grey-filled picture, sticky error, resync on next SOF.

## Architecture
```
 AXIS 4:2:2 ─► h264_frontend ─► 2 x MB-row bank (EBR) ─► h264_mb_core (stage A) ─► level packets (ping-pong) ─► h264_bs_ctrl (stage B) ─► AXIS bytes
   1 px/clk    422→420 average,   16 Y + 8 Cb + 8 Cr        pred + SAD, T/Q, DC          2 x 102 words x 52 bit         SPS/PPS/slice, CAVLC,
               protocol checks    lines per bank            Hadamard, recon, I_PCM                                       bit packer, EP
                                                        └─► recon MB (ping-pong) ─► AXIS 32-bit debug port
 AXI4-Lite ─► h264_axil_csr
```
Stage A owns every intra (left/top) dependency; stage B owns the nC (TotalCoeff) context; they run on different MBs concurrently. Details: [docs/design-decisions.md](docs/design-decisions.md), module tour: [docs/walkthrough.zh-TW.md](docs/walkthrough.zh-TW.md), CAVLC: [docs/cavlc_notes.md](docs/cavlc_notes.md).

## Verification
| layer | check | where |
|---|---|---|
| tables | CAVLC VLC tables parsed from FFmpeg's `h264_cavlc.c` (downloaded at a pinned commit by `make tables`, SHA-256 checked; not committed), prefix-free/Kraft checked, SV tables generated | `tools/` |
| golden | golden bytes → FFmpeg decode == golden recon, 1572 frames | `scripts/gate_golden_oracle.py` |
| units | cocotb + Icarus vs golden (incl. the Intra4x4 engine MB by MB, `tb/unit/i4`), random + exhaustive edges, mutation-tested during development on the module versions of that time (CAVLC 26/26, T/Q 19/20 + 1 equivalent, front-end 12/12; no reproducible mutation script is shipped) | `tb/unit/{cavlc,tq,frontend}` |
| system | Verilator: bytes == golden, recon == golden == FFmpeg(RTL bytes), CSR counters, back-pressure, protocol errors, QP/size changes, 2048-wide, 16x2048 | `tb/verilator/run_system.py` |
| review | independent adversarial review sub-agent; findings + fixes in `STATUS.md` | |
| formal | Yosys `sat` BMC + k-induction: emulation prevention proved for all input sequences (unbounded), bit packer vs a reference bit queue, Exp-Golomb for all 2^17 inputs, CAVLC block properties; planted mutants must fail | `make formal`, `reports/formal.md` |
| CABAC (v2.0) | G1 golden CABAC vs FFmpeg 480 pictures (I + P, QP 0–51, cabac_init_idc 0–2) and CABAC decode == CAVLC decode; G2 all 3,086 init (m, n) + rangeTabLPS + transIdx vs the tables inside PyAV's libavcodec / libx264 / libx265; G3 every reachable context with MPS and LPS; engine unit test (random bins, back-pressure, I_PCM re-init); G4 105 CABAC pictures RTL bytes == golden; G5 per-bin arithmetic datapath proved equal to the standard's bit-serial encoder (complete) + output path BMC | `tb/golden/test_cabac*.py`, `tb/unit/cabac`, `reports/cabac_ctx_coverage.md`, `reports/formal.md` |
| static | `verilator --lint-only -Wall` 0 warnings, `yosys check -assert` clean | `make lint` |

Real bugs and which check caught them: [docs/bug_log.md](docs/bug_log.md).

## Quality vs libx264 (honest)
![RD](reports/rd_curve.png)

Same fixed QP, all-intra, 8 images at 640x480 (`reports/rd_compare.md`). At QP 28: this encoder 0.839 bpp / 38.58 dB PSNR-Y (38.38 dB without deblocking), x264 ultrafast 0.834 / 38.33, x264 medium 0.724 / 38.68. With Intra4x4 (golden I4 curve) the remaining 6.7 % gap to x264 `medium` is RDO mode decision and trellis quantisation.

## Run it
```
make all     # tables, lint, unit tests, golden/FFmpeg gate, RTL system gate, formal, ECP5 P&R (timing must pass), perf, RD, demo
make quick   # tables + lint + units + quick gates
make dist    # ../h264-intra-rtl.zip
```
`make all` from a fresh checkout took **78 min 45 s** on 4 cores in the v2.1 clean room (EXIT 0). The first target, `make tables`, downloads FFmpeg's `libavcodec/h264_cavlc.c` at a pinned commit from `raw.githubusercontent.com` (needs network once; offline: `FFMPEG_H264_CAVLC_C=/path/to/h264_cavlc.c make all`) and generates the CAVLC tables — see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Tool versions used for the published results: Verilator 5.020, Icarus Verilog 12.0, Yosys 0.33, nextpnr-ecp5 0.6, Python 3.13 with numpy 2.5, PyAV 19.0.2 (bundled FFmpeg libavcodec 63.1), scikit-image 0.26, scikit-learn 1.9, matplotlib 3.11, imageio 2.38, cocotb 2.1.0. Other versions may work but are not tested. Play the samples: `ffplay samples/pan_176x144_qp30_16f.264`.

## Limitations
- No RDO (SAD + λ·bits only), no trellis; rate control is frame-level only (no VBV/HRD model, no MB-level QP); odd sizes decode one column/row larger (4:2:0 crop unit).
- P pictures: integer-pel ME only (no sub-pel, no 16x8/8x8 partitions, no intra MBs in P pictures except I_PCM), one reference picture, on-chip reference store limits P to 176x144 by default (larger pictures are coded all-IDR); ~5100 cycles per P MB.
- Slices are whole MB rows (no arbitrary MB counts, no slice groups / ASO); cabac_init_idc is a fixed CSR value — automatic choice measured at ≤ 0.26 % (`reports/idc_study.md`, design-decisions §17); the arithmetic engine takes 1 bin per clock — a 2-bin residual path was measured (`reports/bins_study.md`) but not built.
- CABAC: decisions are the CAVLC encoder's (no RDO with CABAC bit counts); at very low QP the entropy stage (≈ 900 bins/MB at QP 16) becomes the throughput limit (1393 cycles/MB). The arithmetic engine's output path is formally proved only up to a bounded depth (9 cycles; the per-bin datapath proof is complete). Gap to x264 Main `medium` (6.6 % intra / 9.8 % P BD-rate): almost all of it is x264's search (sub-pel ME, partitions, RDO, trellis), not entropy coding — with our tools x264 is within 0.4 / 0.8 %.
- Per-MB bit count is not limited (the 128+RawMbBits = 3200-bit rule): at QP ≤ ~12 on noise-like content an MB can exceed it. FFmpeg decodes it; a strict conformance checker might flag it.
- level_idc is chosen from picture size only (bit-rate/MinCR limits not tracked).
- ~900 cycles/MB (I16 only): not real-time for 1080p at 50 MHz (6.8 fps; speed-up path in design-decisions §8).
- Timing margin at 50 MHz: 5.8–8.9 % over three seeds (52.89–54.45 MHz; the full design fills 86 % of the LFE5U-85F's LUTs). Timing is from nextpnr's static analysis only.
- **Never run on a physical FPGA board.** No bitstream has been loaded onto hardware; there is no board-level test (I/O, DDR, real camera input).
- Run `bash scripts/host_verify_samples.sh` to check the samples with FFmpeg. Vivado (xc7z020) and JM have not been run.

## Acknowledgements
CAVLC VLC tables are parsed at build time from FFmpeg's `libavcodec/h264_cavlc.c` (a transcription of ITU-T H.264 Tables 9-5…9-10; downloaded by `make tables`, not shipped); FFmpeg (via PyAV) is used only as the decode oracle and x264 (via PyAV) only as the quality reference — no FFmpeg or x264 code or binaries are in this repository. Test images: scikit-image and scikit-learn bundled samples, loaded from the installed packages at run time. No third-party RTL is included. Details and licenses: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

License: MIT (`LICENSE`).
