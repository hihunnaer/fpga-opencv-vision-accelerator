# Design decisions

Every number here is measured in this repository (see `reports/`).

## 1. Verification strategy: two independent oracles, in a fixed order
1. **Golden vs FFmpeg first.** The Python golden encoder (`golden/h264_golden.py`) was
   written before any RTL and had to pass `scripts/gate_golden_oracle.py`:
   1572 frames, 318 streams, QP 0–51, 12 bundled natural images + 14 synthetic kinds,
   sizes 16x16 … 640x480, **0 mismatching samples** between golden reconstruction and
   FFmpeg's (PyAV/libavcodec) decode, every coeff_token / total_zeros / run_before table
   entry exercised.
2. **RTL vs golden second.** The RTL must produce *the same bytes* as the golden and its
   debug reconstruction port must equal the golden reconstruction; FFmpeg must again
   decode the RTL bytes to exactly the RTL reconstruction (`tb/verilator/run_system.py`).
   With an external decoder in the loop, a misunderstanding of the standard shared by
   golden and RTL cannot pass silently — it would show up as decoder drift.
3. Generated, not typed: the CAVLC VLC tables are parsed from FFmpeg's
   `h264_cavlc.c` (`tools/gen_cavlc_tables.py`) and the SystemVerilog tables are generated
   from that Python file (`tools/gen_cavlc_rtl.py`). A prefix-freeness/Kraft check runs on
   every table.

## 2. Bitstream format choices
| choice | value | why |
|---|---|---|
| profile | Baseline (66), constraint_set0 = 1, constraint_set1 = 0 | constraint_set1 (Main compatibility) was dropped after review: Main limits an MB to 3200 bits, which low-QP noise MBs exceed |
| level_idc | smallest level whose MaxFS covers the picture (3.0/3.1/3.2/4.0/5.1) | bit-rate/MinCR not tracked (fixed QP) |
| pictures | every picture = SPS + PPS + IDR slice, one slice/picture | each frame decodable alone; trivially robust |
| idr_pic_id | picture counter & 1 | consecutive IDRs must differ (7.4.3) |
| pic_order_cnt_type | 2 | no POC syntax needed for intra-only output order |
| QP | pic_init_qp = 26, slice_qp_delta = QP−26, mb_qp_delta = 0 | QP fixed per picture (CSR, sampled at SOF) |
| deblocking | `disable_deblocking_filter_idc = 1` | MVP scope; quality cost measured (≤0.45 dB at QP 44) |
| VUI | absent | full-range flag not signalled; decoders treat samples as-is, bit-exactness unaffected |

## 3. Mode decision
- SAD over the 16x16 luma block for V(0), H(1), DC(2), Plane(3); chroma uses
  SAD(Cb)+SAD(Cr) over DC(0), H(1), V(2), Plane(3).
- **Tie-break: lowest mode number wins** (strict `<` while scanning modes in numeric
  order). Unavailable modes (no top/left neighbour) are skipped; DC is always available.
- No RDO, no SATD — cheap in hardware; measured cost vs x264 ultrafast (also SAD-like,
  16x16 only): BD-rate +0.3 %.

## 4. Transform / quantisation
- Forward 4x4 core transform, 4x4 Hadamard for Intra16x16 luma DC (result `>>1`, arithmetic),
  2x2 Hadamard for chroma DC.
- `Z = sign(W)·((|W|·MF + f) >> qbits)`, `qbits = 15 + QP/6`, intra deadzone `f = 2^qbits/3`;
  DC terms use `qbits+1` and `2f`.
- Reconstruction is the decoder process of the standard (8.5.12): LevelScale with flat
  matrices, horizontal pass first, `(x+32)>>6`, clip to [0,255]. Implemented once in the
  golden, checked against FFmpeg, then mirrored in RTL.

## 5. I_PCM fallback (an encoder-correctness decision)
At low QP a quantised level can exceed what Baseline CAVLC can code (level_prefix ≤ 15 ⇒
|level| ≤ 2063 is always codable, larger levels may need prefix 16+ which only High
profiles allow). Example: flat white MB vs DC prediction 128 at QP 0 gives a luma DC level of
3251. Options considered:
1. clamp the level — keeps the MB type but corrupts quality and can push decoder
   intermediates out of the 16-bit range (the standard forbids that; FFmpeg stores int16);
2. **switch the MB to I_PCM** — lossless, always conformant, simple in HW (the source samples
   are copied into the level buffer and emitted after `pcm_alignment_zero_bit`).
Chosen: 2. Measured: 1282 I_PCM MBs in the 134k-MB golden gate, all at low QP on
flat/noise/checker content; none on natural images at QP ≥ 16. The golden additionally
checks every decoder intermediate fits in int16 (`RangeCheck`) — 0 violations.

## 6. Micro-architecture
```
 AXIS 4:2:2 ─► h264_frontend ─► 2 x MB-row bank (EBR) ─► h264_mb_core (stage A) ─► level packets (ping-pong) ─► h264_bs_ctrl (stage B) ─► AXIS bytes
   (1 px/clk)   422→420 avg,        16 Y + 8 Cb + 8 Cr      pred/SAD, T/Q, recon,       2 banks x 102 words x 52b        headers, CAVLC, packer, EP
                protocol checks      lines per bank          I_PCM, top line, left col                                    
                                                         └─► recon MB ping-pong ─► AXIS 32-bit debug port
```
- **Two-stage MB pipeline.** Stage A (≈871 cycles/MB after timing pipelining) and stage B (CAVLC, data-dependent)
  run concurrently on different MBs through a ping-pong level buffer; the left/top
  intra dependency stays entirely inside stage A, the nC (TotalCoeff) context entirely
  inside stage B. This is why stage B can lag without stalling prediction.
- **Stage A schedule per MB** (4 samples/clk datapath): top-line read, plane tables (16),
  luma SAD (64 words), chroma SAD (32 words), 2-cycle tree decision, 16 luma + 8 chroma
  blocks of read/transform/quant (~14 cycles each), DC Hadamard/quant, recon 24 blocks
  (~13 cycles each: read, dequant, 2-stage IDCT, 4 row writes + 2 drain). Measured total 871 cycles/MB.
- **Neighbour storage.** Top neighbours: one line of reconstructed luma/Cb/Cr samples
  (`MAX_W/4` + 2×`MAX_W/8` words). The top-left sample is captured before the MB to its left
  overwrites that line position. Left neighbours: 16+8+8 registers.
- **Memories** are all simple dual-port so Yosys infers ECP5 DP16KD (two write ports would
  explode to LUTs — measured 265k LUT4 for a 4096x12 true-dual-port test in synthesis).
- **Debug reconstruction port**: 32-bit words, MB order. It lets the testbench compare the
  RTL's *own* reconstruction with FFmpeg — stronger than comparing golden to FFmpeg only.

## 7. Protocol-error policy (chosen option: "output a legal picture")
Early EOL, missing EOL, or SOF in the middle of a frame → the rest of the picture (from x=0
of the offending line) is filled with Y=Cb=Cr=128 internally, so the encoder still emits a
complete, legal IDR picture (bytes already sent cannot be recalled in a streaming encoder);
the sticky error bit is set, ERR_FRAMES increments, the front-end then discards non-SOF beats
until the next SOF. A SOF that caused the error is not consumed and starts the next frame.
Data before any SOF is dropped and flagged. All of this is modelled beat-by-beat in
`golden/frontend_model.py` and checked in the system gate (CSR counters included).

## 8. Throughput and the speed-up path
Measured 899 cycles/MB with Intra16x16 only (stage A bound; 676 before the timing pipelining,
871 before the deblocking-related pipelining) → at 50 MHz: 720p 15.4 fps, 1080p 6.8 fps.
With Intra4x4 enabled (CTRL[3]): 1125–1346 cycles/MB → 720p 10.3 fps (`reports/perf.md`).
Ways to go faster, in order of payoff:
1. Overlap block read/transform/quant (currently sequential, ~13 cycles/block → 4 cycles/block):
   ~2x.
2. Compute SAD for luma and chroma concurrently (separate read ports already exist).
3. 16 px/clk transform (one 4x4 block per clock) and 4 quant lanes → 16: ~4x more.
4. Pipeline prediction of MB n+1 with recon of MB n (requires the left column early —
   classic intra dependency; only the last column of MB n is needed).
For 1080p30 at 100 MHz the budget is 408 cycles/MB, reachable with 1.

## 9. What was intentionally not done in the MVP (v1.0)
Intra4x4 (then the largest quality gap), deblocking, RDO, rate control, non-multiple-of-16
sizes (frame cropping), CABAC, P/B frames. Deblocking was added in v1.1 (§11), Intra4x4 in
v1.2 (§12).

## 10. Timing closure (19.4 → 51.2 MHz on ECP5-85F)
The first P&R ran at 19.4 MHz. Eleven iterations, each fixing the one path nextpnr reported:
- compute intra prediction in the RAM *address* cycle and register it (plus a second stage for
  the Plane add/clip), delaying the RAM data one cycle to stay aligned;
- Plane prediction from per-MB tables `B[x]=b(x−7)`, `C[y]=a+16+c(y−7)` built incrementally in 16
  cycles → no multipliers per pixel;
- AC dequant as `level × K[class]`, K = V<<qp/6 precomputed per phase with the tested dequant
  module (level = 1); chroma-DC as `(H2(c)·K0) >>> 1`; identities checked exhaustively in
  `tb/unit/tq/test_dc_identities.py`;
- never use a non-power-of-2 *variable* part-select (`v[i*5 +: 5]`): Yosys built a DSP multiplier
  for the index; explicit compare-muxes instead;
- CAVLC encoder: register inputs, two analysis stages, one-coefficient level prefetch
  (still 1 codeword/cycle);
- stage B: 2-entry command FIFO in front of the bit packer, registered packet metadata and RAM data;
- mode decision as a 2-level tree (ties still to the lowest mode number).
Every change was re-verified by the full system gate; one of them (dequant constants one cycle
late for chroma) was caught only by the debug-reconstruction comparison (bug_log #4b).

## 11. Stretch 1 — in-loop deblocking (v1.1)
- **Where it sits.** In an intra-only stream intra prediction uses the *unfiltered*
  reconstruction, so the loop filter does not change the bitstream except for the slice
  header (`disable_deblocking_filter_idc` 0 + two `se(0)` offsets). It produces the decoder's
  output picture (and, for P frames later, the reference). `h264_deblock` therefore sits on
  the reconstruction stream between stage A and the debug port; CTRL[2] selects idc 0/1 per
  picture (sampled at SOF like QP/size).
- **Golden** (`golden/deblock.py`): direct transcription of 8.7 — intra ⇒ bS 4 on MB edges,
  3 inside; qPav of the two MBs (I_PCM qP = 0), chroma QPc per MB; tables generated into
  `rtl/h264_deblock_tables.svh` from the same Python lists (`tools/gen_deblock_tables.py`).
- **RTL v1 (discarded)** used a 20x20 register window with arbitrary-position line reads and
  writes: functionally correct on the first run, but +28k LUT4 and ~30 MHz — the position
  decoders/muxes dominate.
- **RTL v2: rotating windows.** During vertical-edge filtering the window *rows* rotate one
  position per cycle; during horizontal-edge filtering the *columns* rotate. Every line is
  read at a fixed position (row 4 / col 4) and, two cycles later, written back at the fixed
  position the line has rotated into (row/col 17 for luma, row 7 / col 9 for chroma). Loading
  and write-back use the same rings, so the window needs only shift wiring plus a few fixed
  ports. Phases are padded to a whole number of ring rotations (80 cycles luma, 24 chroma)
  so the window is aligned again at every phase boundary.
- **Output order / latency.** An MB is final only after the MB below it is filtered, so the
  engine keeps a 2-bank MB-row buffer and emits MB (x, y−1) after filtering MB (x, y); the
  last MB row is flushed at the end of the picture. Output order stays MB raster order.
- **Quality.** BD-rate −3.8 % / +0.28 dB vs the same encoder without deblocking
  (`reports/rd_compare.md`); now 3.6 % better than x264 `ultrafast` (which disables it).

## 12. Stretch 2 — Intra4x4 (v1.2)
- **Golden** (`golden/intra4x4.py`): the 9 predictions of 8.3.1.2 incl. the top-right rule
  (T[4..7] = T[3] when the block above-right is unavailable or not yet coded); predicted mode
  min(A, B), 2 if a neighbour is unavailable, neighbours that are not I_NxN count as 2.
  Decision per block in luma4x4BlkIdx order, each block predicted from the reconstruction of
  the previous ones: `cost = SAD + λ(QP)·(1 if mode == predicted else 4)` (the flag / flag+rem
  bits), λ = round(2^((QP−12)/6)) (x264's SAD-domain λ), ties to the lowest mode. MB level:
  I_NxN if `Σ cost < SAD16 + 6λ`. I_NxN syntax: `mb_type ue(0)`, 16 × (flag [+ rem 3 b]),
  chroma mode, `coded_block_pattern` me(v) through the Intra column of Table 9-4,
  `mb_qp_delta` only if cbp ≠ 0, 16-coefficient luma blocks per coded 8x8.
- **Why SAD + λ·bits, not SATD/RDO**: the cost must be bit-exact between golden and RTL and
  cheap in hardware; SATD would add a Hadamard per mode and block. Even so the gain over
  Intra16x16 is −10.7 % BD-rate (+0.84 dB), and the encoder is now 9.9 % better than x264's
  I16-only RDO+trellis and 6.7 % behind x264 `medium` (`reports/rd_compare.md`).
- **Golden verification**: `tb/golden/test_i4_coverage.py` (`make golden-i4`) — 720 FFmpeg-decoded
  pictures, 0 mismatches; all 9 modes, flag 0/1, mixed I_NxN/I16 pictures, deblocking on/off, and
  all 48 coded_block_pattern values (8 of them reached only with a forced-I_NxN test hook on
  crafted 16x16 pictures).
- **RTL** (`rtl/h264_i4_engine.sv`), one 4x4 block at a time (~33 cycles/block):
  - *prediction without multiplexers*: all 9 modes x 16 samples are one of 13 edge samples
    E = {L3..L0, Q, T0..T7}, 10 two-tap values F2, 11 three-tap values F3, two special
    filters or DC. Which one depends only on (mode, x, y), so the 144 predicted samples are
    constant wiring (`rtl/h264_i4_pred.svh`, generated and self-checked against the golden by
    `tools/gen_i4_pred.py`);
  - neighbours: rows 3/7/11 and columns 3/7/11 of the MB being coded are kept in registers;
    rows above / left / top-left / top-right come from stage A's existing neighbour registers
    (top-right = one extra word read from the top-line RAM);
  - SAD one row of all 9 modes per cycle (36 abs-diffs), cost, a tie-preserving 3-level min tree;
  - residual → `h264_fwd4x4` → 4 `h264_quant` lanes (all 16 coefficients) → level buffer;
    16 parallel `level × K[class]` dequant products → `h264_idct4x4_p` → clip → recon port.
  - 4x4 mode memories for the predicted mode: a 16-bit line buffer per MB column (bottom row
    modes of the MB above) and a 16-bit register (right column of the MB on the left);
    I16 / I_PCM MBs store 2.
- **Integration in stage A**: after the Intra16x16 SAD decision the engine runs and writes its
  levels and reconstruction directly into stage A's level and recon buffers; if Intra16x16 wins
  its forward/recon path simply overwrites them, if I_NxN wins the luma part of the I16 path is
  skipped (so I_NxN MBs are not slower than I16 MBs). Stage B gets 69 more metadata bits
  (I_NxN flag, cbp per 8x8, 16 × flag/rem). Enabled per picture by CTRL[3] (reset 0, so the
  v1.0/v1.1 behaviour and throughput are unchanged by default).
- **Verification**: engine vs golden `i4_path` MB by MB (`tb/unit/i4`, 210 MBs incl. picture
  edges and I16/I_PCM neighbours, 0 mismatches — first run); system gate with Intra4x4 on in 19
  scenarios (106 pictures at 14 QPs from 0 to 48, 2380 I_NxN MBs, CSR toggling between segments, 3-5 % starvation),
  RTL bytes == golden bytes and FFmpeg decode == RTL recon == golden.
- **Note**: an Intra4x4 level can never exceed 2063 with 8-bit samples (max 1632 at QP 0), so the
  I_PCM fallback of an I_NxN MB can only be triggered by its chroma.

## 13. Stretch 3 — frame cropping (any W x H)
- **What the standard allows.** With 4:2:0 and frame_mbs_only, `frame_crop_*_offset` counts in
  units of 2 luma samples (CropUnitX = CropUnitY = 2), so an *odd* width or height cannot be
  signalled: 1x1, 17x9 and 641x479 decode as 2x2, 18x10 and 642x480. The extra column/row is a
  replica of the last one (see padding). This is a property of H.264 4:2:0, not of this design;
  the CSR accepts any 1..2048 x 1..2048.
- **Padding rule** (golden `pad_to_mbs`, identical in RTL): horizontally the line is extended to
  the next multiple of 16 in the 4:2:2 domain by repeating the last Y and the last Cb/Cr (odd W:
  the last column's missing Cr = previous Cr of the line, 128 if W = 1); then 4:2:0 conversion,
  where an odd last line is paired with itself; then vertically the last luma row / last 4:2:0
  chroma row is repeated. Edge replication keeps the padded MBs cheap to code.
- **RTL cost is tiny**: the front-end generates the horizontal pad beats itself (one new state,
  input stalled), and does *nothing* vertically: the frame simply ends after line H−1 and the
  MB-row bank read ports clamp the line address to the last valid line (per-bank metadata).
  An odd last 4:2:2 line is written to the 4:2:0 bank as its own average. Stage B writes
  `frame_cropping_flag` + four ue(v) offsets into the SPS (registered, ≤ 21 bits).
- **Verification**: golden vs FFmpeg on 14 sizes incl. 1x1, 2x2, 17x9, 641x479, 130x7, 9x130
  (`make golden-crop`, decoded size and every sample checked); front-end unit test with protocol
  errors on cropped sizes; system scenarios `crop_*` (1x1 … 641x479, errors, starvation, I4).
- One bug on the way: the SPS tail length was 8 + len(ue(r)) + len(ue(b)) instead of 7 + … —
  caught by the first crop system run (byte 9 of the stream).

## 14. Stretch 4 — frame-level rate control
- **Controller** (`golden/ratecontrol.py` == `rtl/h264_rc.sv`): after every picture the QP state
  moves by −3…+3 from integer comparisons of the picture's byte count b with the target T
  (b ≥ 2T: +3, 2b ≥ 3T: +2, 8b ≥ 9T: +1, 4b ≤ T: −3, 2b ≤ T: −2, 8b ≤ 7T: −1), clamped to
  [QP_MIN, QP_MAX]. CSR: CTRL[4], RC_TARGET (0x28), RC_QP_RANGE (0x2C), RC_QP (0x30, RO).
- **The interesting part is determinism.** Stage A starts picture n while picture n−1 is still in
  stage B, and with output back-pressure picture n−2 may still be draining. If the QP of picture n
  were "the latest state", it would depend on timing and the RTL could never match a golden model
  byte for byte. So: QP[n] = state after exactly n−1 updates (two-picture lag), and stage A waits
  at the first MB of picture n until picture n−2 has left the encoder (`rc_fd ≥ n−1`). Because
  picture n−1 may or may not have finished by then, the RC block keeps the current and the previous
  state; stage A picks `q_prev` if `rc_fd == n`, else `q_cur`. The QP sequence is then a pure
  function of the byte counts, and the system gate (`rc_*` scenarios, 2–5 % output ready) shows
  identical bytes to the golden.
- **Behaviour** (`reports/rc_report.md`): converges within a few pictures, recovers from a scene
  cut and a noise burst; steady state sits ~10 % under target because of the dead band and lag.
  It is not a VBV/HRD-constrained CBR controller (no buffer model, no MB-level QP) — stated as such.

## 15. Stretch 6 — P pictures (P_L0_16x16, integer-pel ME)
- **Golden** (`golden/pframe.py`): IDR + P pictures (one reference, sliding window, frame_num mod 16,
  POC type 2). Per MB: median mv prediction (8.4.1.3, D replaces C, the B/C→A rule, the one-ref
  rule), full search of integer mvs ±8 with cost SAD + λ·(bits of se(mvd_x) + se(mvd_y)) (first
  minimum in raster scan order), luma integer copy with edge clamping, chroma bilinear (odd integer
  mv → half-sample chroma), 16-coefficient luma blocks (no luma DC transform for inter), inter
  rounding f = 2^qbits/6, P_Skip when the mv equals the P_Skip mv (8.4.1.1) and every level is 0,
  I_PCM (mb_type 30) as fallback. Deblocking: bS 4/3 for intra (I_PCM), 2 if either 4x4 luma block
  has a nonzero level, 1 if the mvs differ by ≥ 4 quarter samples, else 0. FFmpeg-exact first time
  (`make golden-p`); at equal QP IDR+P saves 86–87 % (pan) / 41–50 % (non-rigid motion) of the bytes.
- **RTL**:
  - `h264_refstore`: two on-chip reference banks (ping-pong), written from every word that leaves
    the deblocking engine (the decoder output) — the picture size travels in a small FIFO from the
    deblocking input. Pictures up to `P_MAX_W x P_MAX_H` (default 176x144, 38 EBR); larger pictures
    are coded all-IDR. Stage A waits at the first MB of a P picture until the previous picture is
    completely in the store (counter interlock, same idea as the rate-control interlock).
  - `h264_me`: loads the 32x32 window (word-column memories: one write port each → 5.1k LUT4 instead
    of 21k with one 256-bit-wide memory and 8 write lanes), one candidate row (16 |diff|) per cycle,
    3-stage pipeline, 289x16 cycles; then the predicted luma rows and, row by row as the reference
    rows arrive, the chroma prediction (8 bilinear units feeding a 16x64-bit RAM; the first version
    computed all 128 samples in parallel from a 162-byte register window — correct but large).
  - Stage A reuses the Intra4x4 engine in an *inter* mode (prediction from the MC RAM, no mode search,
    inter rounding in `h264_quant`) for luma, and the existing chroma path with the MC prediction.
    Neighbour mvs: a left register and a line buffer (D comes from the previous MB's B register,
    because the line entry is already overwritten — found while writing the predictor).
  - Stage B: P slice header, `mb_skip_run` (counted on P_Skip MBs, flushed before the next coded MB
    and at the end of the picture), mvd se(v), coded_block_pattern through the Inter column of
    Table 9-4, SPS/PPS only for IDR pictures, idr_pic_id = parity of the IDR count.
  - Deblocking engine: per-line bS from per-MB {inter, mv, 4x4 nonzero map} of the current, left and
    top MB (line buffer), tC0 for bS 1/2/3.
  - CSR: CTRL[5] P pictures, GOP (0x34). A picture is P if enabled, GOP > 1, its GOP position ≠ 0,
    its size equals the previous picture's and fits the store.
- **Verification**: `tb/unit/me` (mv, every luma/chroma predicted sample of 104 MBs vs the golden,
  incl. picture edges, noise, odd mvs — found two width bugs: SAD accumulator and row sum); system
  scenarios `p_*` (GOPs 3–8, size changes incl. oversize → all IDR, cropping + P, I_PCM in P, P with
  rate control under 3–4 % output starvation, deblocked P pictures with bS 0–4): bytes == golden,
  RTL recon == FFmpeg.
- **Cost / speed**: +7.5k LUT4 over v1.4 (47.7k total), 149 DP16KD; ~5100 cycles per P MB →
  176x144 at ~99 fps (50 MHz). A wider ME (several candidates per cycle) would trade LUTs for speed.

## 16. v2.0 — CABAC (Main profile), I and P pictures
- **Switch**: CTRL[6] selects CABAC (SPS profile_idc 77, constraint_set1 = 1; PPS
  entropy_coding_mode_flag = 1), CTRL[8:7] = cabac_init_idc of P slices; both sampled at SOF and
  carried per picture through the MB metadata. CAVLC is unchanged (CTRL[6] = 0). A change of the
  entropy coding mode **or of the cropping** forces an IDR (new SPS/PPS) — the second rule closed a
  latent v1.5 bug (bug_log #27).
- **Decisions are entropy-coder independent**: the MB decisions (λ·bits estimates) are those of the
  CAVLC encoder, so the CAVLC and CABAC streams of a picture reconstruct identically (checked for
  every G1 picture). No RDO with CABAC bit counts.
- **Tables** (golden/cabac_tables.py, Tables 9-12..9-33, 9-44, 9-45) were written from the standard;
  the G2 test compares all 3,086 (m, n) pairs, rangeTabLPS and transIdx with the tables inside PyAV's
  libavcodec / libx264 / libx265 (read at test time, offsets searched). First comparison: 5 of 1,543
  written pairs wrong (no copy of the standard here) — corrected to the value both implementations hold.
- **Golden**: MB syntax recorded per MB (`mi['syn']`), golden/cabac.py writes the slice data: 9.3.4.2
  encoder (EncodeDecision / RenormE / PutBit / Bypass / Terminate / Flush), binarizations (U, TU, FL,
  UEG0, UEG3), every ctxIdxInc rule used (mb_skip, mb_type I / P prefix+suffix, chroma pred mode, CBP
  prefix/suffix, mvd absMvdComp sum, coded_block_flag with transBlockN availability, significance /
  last, levels), I_PCM (terminate 1 + flush, pcm alignment, re-init), end_of_slice_flag.
- **cabac_zero_word** (7.4.2.10): appended while BinCounts > 32/3 · NumBytesInVclNALunits +
  RawMbBits · PicSizeInMbs / 32 (each word adds 3 bytes 00 00 03 incl. the final 0x03). Happens at QP 0
  on noise (~410 words per 32x32 picture); FFmpeg does not check it, the golden / RTL implement it.
- **RTL engine** (h264_cabac_engine): context RAM (276 x 7 bit) + init ROM (4 tables x 276 (m, n)),
  ~280-cycle initialisation per slice (m·qp multiply, clip). 1 bin/clock for decision, bypass and
  terminate 0 (EncodeFlush 2 cycles). The loop range[7:6] → rLPS → subtract → LZC shift is the only
  single-cycle feedback; the rLPS rows of the next state are precomputed, same-context bins are
  forwarded (distance 1 and 2). RenormE is unrolled (≤ 7 steps, bit tests only); the PutBit events of
  a cycle become one record {b0, run = bitsOutstanding, tail ≤ 7 bits} → FIFO → expander → ≤ 32-bit
  packer commands, so long outstanding runs never stall the bin loop. golden/cabac_hw_model.py models
  exactly this and is checked against the bit-serial encoder.
- **bitsOutstanding bound (counter width)**: bitsOutstanding is incremented only by a RenormE step
  (or a bypass bin) and reset by every PutBit, so it never exceeds the number of renormalisation steps
  in a slice. Per bin ≤ 7 steps (decision ≤ 6 because rLPS ≥ 6, EncodeFlush 7, bypass 1). Bins per MB
  ≤ ~150 (header) + 27 blocks x (1 cbf + 30 map + 16 x (14 prefix + 23 UEG0 suffix + 1 sign)) < 17,500
  (|level| ≤ 2063 by the I_PCM fallback). With ≤ 16,384 MBs (2048 x 2048) a slice has < 2.9·10^8 bins
  → bitsOutstanding < 2.0·10^9 < 2^31. The counter (and the record run field) is 32 bits; an overflow
  flag (`os_ovf`) is asserted never to rise in the formal check. Observed maximum: 40 (G1).
- **RTL binarizer** (h264_cabac_mb): per MB from the packet metadata + level buffer, one bin per clock
  (block loads add 4–6 idle cycles per coded block); neighbour state = left register + top line buffer
  (35 bits per MB column: type, CBP, chroma-mode ≠ 0, |mvd|, DC / edge coded_block_flags).
- **Stream end**: after end_of_slice_flag the bitstream controller waits for the engine and the
  packer to drain, computes the NAL size (RBSP bits it pushed + EP bytes counted by h264_ep_insert),
  appends the zero words and the final 0x03, and only then releases TLAST — a 1-byte holding stage
  after the EP inserter keeps the newest byte until the end of the picture is known (CAVLC passes its
  packer last flag through it).
- **Verification**: G1 golden vs FFmpeg 480 pictures; G2 tables; G3 context coverage (every reachable
  context with MPS and LPS, 9 single-valued contexts explained); engine unit test (126k random bins incl.
  PCM re-init, back-pressure); G4 system 105 CABAC pictures byte-exact; G5 formal equivalence of the
  arithmetic engine with the bit-serial reference from any invariant-respecting state (it found an
  expander chunking bug the random test missed, bug_log #29).

## 17. v2.1 — stretch items: multi-slice, cabac_init_idc, 2 bins / clock
- **Multi-slice (done)**: CTRL[16:9] = MB rows per slice (0 = one slice; sampled at SOF, may change
  from picture to picture without an IDR — the slice structure is in the slice headers only). Slices
  are whole MB rows, so only the row above can be in another slice: one "row inside the slice"
  counter (`srow`, stage A) replaces every `mby != 0` top-availability test (intra 16x16 / chroma /
  4x4 prediction and top-right, predicted I4 mode, mv predictor B / C / D, P_Skip; with one slice
  srow == mby, so the v2.0 behaviour is unchanged). The MB metadata carries slice-first, slice-last
  and top-available; stage B uses them for the CAVLC nC and the CABAC ctxIdxInc of B, starts a slice
  header (IDR: from the slice NAL start code, P: as before) with first_mb_in_slice = mby · width
  (registered multiply + Exp-Golomb), re-initialises the CABAC contexts per slice and ends each
  slice with its trailing bits / end_of_slice_flag + flush. TLAST and the cabac_zero_words stay per
  picture: 7.4.2.10 bounds the bins of the whole picture by all its VCL NAL bytes, so stage B sums
  bins and NAL bytes over the slices and appends the zero words to the last slice. Deblocking is
  unchanged: disable_deblocking_filter_idc 0 filters across slice edges. Golden: `slice_rows` in
  encode_frame / encode_p_frame / encode_gop (a fresh CABAC SliceCoder per slice, so MBs of other
  slices are simply absent from its neighbour map).
- **Automatic cabac_init_idc (measured, not built)**: `scripts/idc_study.py` codes the 4 RD sequences
  x 7 QPs with idc 0 / 1 / 2. Fixed idc 0 is best at every QP; choosing the best idc per picture with
  hindsight saves 0.26 % of the P bytes, a causal choice (best idc of the previous picture) 0.21 %.
  A causal selector in RTL needs three shadow context-state memories updated per bin and a per-bin
  cost accumulator — not worth it on a device whose LUTs are 86 % used. idc stays a CSR field (0 by
  default). With many small slices the init matters more: with 1-row slices
  (`--slice-rows 1`, reports/idc_study_slr1.md) idc 0 is still the best fixed choice, the per-picture
  choice saves 1.07 % (hindsight) / 0.93 % (causal) — still below the cost of three shadow context
  memories.
- **What slices cost** (`scripts/slice_cost.py`, reports/slice_cost.md, QP 28): all-intra 320x240
  +1.2 % (3 slices) … +8.6 % / +9.3 % (15 slices, CAVLC / CABAC); P QCIF +2.3 / +6.7 % (2 slices) …
  +15.8 % / +38.4 % (9 slices). CABAC pays more in P pictures because each slice restarts every
  context from its initial state while a QCIF P row has only ~50 bins/MB to adapt them; PSNR is
  unchanged within 0.05 dB (the lost top neighbours cost rate, not quality).
- **2 bins per clock (measured, not built)**: `scripts/bins_study.py`. The engine is not the only
  limit: at QP 16 the whole encoder sustains 0.66 bins / clock (binarizer block loads, MB headers),
  and stage B is the bottleneck only below QP ≈ 24 (QP 16: 1393 cycles/MB vs ≈ 1000–1100 for stage
  A). Pairing only the bypass bins (sign, UEG0 suffix) saves ≤ 86 cycles/MB at QP 16 (≈ 6 %);
  two context-coded residual bins per clock (significant + last) ≤ 513, but chains two range
  updates (rLPS lookup → subtract → renormalise) in one cycle, needs two context-RAM read ports with
  forwarding between them, and the design closes 50 MHz with 1.5 % margin. Not attempted; overlapping
  the next block's coefficient load with the current block's bins (≈ 5 cycles per coded block) is the
  cheaper first step if low-QP throughput matters.
