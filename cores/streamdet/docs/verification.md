# streamdet — system-level verification

> Historical design notes. Earlier resource, clock and throughput measurements used a faulty signed clamp. They are invalid for this build. See [current verification](../PUBLIC_STATUS.md).

This document covers the full-system layer: the Verilator C++ harness around the generated
`streamdet_top`, the regression matrix (gates a–e), what each gate proves and what it does not.
Unit-level verification of the blocks is in `docs/conv_engine.md` §4 and `docs/periphery.md`;
the golden model is `python/streamdet/golden.py` (cross-checked against onnxruntime by the ML
flow, `reports/onnx_crosscheck.md`). Results: `reports/regression.md`, `reports/latency.md`,
`reports/fifo_occupancy.md`, `reports/static_checks.md`, `reports/resources.md`.
RTL defects found at this level: `docs/bug_log_system.md`.

```
 make test-sys   ==  tb/verilator/run_regress.sh [-j N] [--F 16,4] [--quick]
   1. build      tb/verilator/build.sh F {fast|sva}  -> build/verilator/F<F>_<variant>/Vstreamdet_top
   2. vectors    tb/verilator/make_vectors.py <set>  -> build/vec/<set>/  (golden expectation; cached under a
                 SHA-256 key of make_vectors.py, python/streamdet/*.py, model npz+json, stimulus data, args)
   3. runs       58 harness runs (29 per F), in parallel (~1.5 min at -j 4)
   4. reports    reports/regression.{md,json}, latency.{md,png}, fifo_occupancy.md; exit != 0 on any failure
 tb/verilator/mutate.sh   harness sensitivity: 18 deliberately broken RTL copies (one per contract rule) must fail
                          -> reports/mutation.md
```

## 1. Harness architecture (`tb/verilator/tb_top.cpp`)

```
              make_vectors.py (Python, golden.py)                          tb_top.cpp (C++, Verilator model)
 images ──► beats (pixel,sof,eol) + injected errors ──► beats.bin ──► s_axis driver ──► ┌───────────────┐
            per phase: frames_from_stream ─► run_network ─► frame_beats                  │ streamdet_top │
                       │                    │                │                          │  (generated,  │
                       │                    ▼                ▼                          │  F=16 / F=4)  │
                       │              exp_head.bin      exp_out.bin ──► compare ◄── m_axis (TREADY driver)
                       │              (12 x int16/cell)        └──────► compare ◄── mon_head_valid/data
                       └─► script.txt: CSR_W size/THRESH, BEATS n, IDLE, CHECK counters ──► AXI4-Lite master
                                                                       probes (public_flat_rd): FIFO levels, conv D
```

* **Stimulus/expectation** come from Python only: `make_vectors.py` builds input beat lists
  (real test scenes `build/data/hwtest200.npz`, `scenes_16x16`, `scenes_128x64`, random images)
  with optional protocol errors, and computes the expected output with the golden model:
  per phase `golden.frames_from_stream` (input-stage model incl. zero fill and error rules) ->
  `golden.run_network` (every head cell) -> `golden.frame_beats` (detections + footer), frame ids
  continuing across phases, plus the expected CSR counters (FRAME_CNT, DET_CNT, ERR_CNT,
  DROP_CNT, FOOTER_CNT, STATUS.ERR and its W1C clear).
* **Script**: `CSR_W` (AXI4-Lite write, BRESP must be OKAY), `CSR_WE` (write that must be refused
  with SLVERR), `WAITACC k` (run until k beats are accepted: places CSR accesses in the middle of a
  frame), `WAITOUT` + `RESET n` (reset while a frame is in flight; beats of the killed frame are
  ignored, everything restarts at frame_id 0), `BEATS n` (release n beats to the input driver),
  `IDLE` (wait until all beats are accepted, the expected number of m_axis beats / head cells
  has been seen and `STATUS.busy == 0` by CSR polling, then a gap — legal CSR size changes
  happen while idle; refused ones are tested explicitly in `csr_safety`), `CHECK addr value` (AXI4-Lite read +
  compare), `END drain` (keeps running to catch extra beats). The harness also checks
  `ID == 'SDET'` and `FOLD_F == F` after reset.
* **Input driver modes**: `periodic` (one beat offered exactly every F clocks on a fixed
  schedule, held until accepted — the nominal camera), `always` (TVALID=1 whenever beats remain:
  measures the throughput the core sustains), `random p` (after each handshake TVALID rises
  with probability p per clock; held until accepted as AXI requires; random junk on TDATA /
  TUSER / TLAST while TVALID=0).
* **Output TREADY modes**: `one`, `random p`, `burst` (random p plus TREADY=0 bursts of
  uniform random length [min,max] started with probability q per clock).
* **Checks per clock**: every m_axis handshake is compared in order with the expectation
  (64-bit TDATA + TLAST) — exact sequence equality, so loss, duplication, reordering and
  extra beats all fail; m_axis payload/TVALID must be stable while TVALID & !TREADY; every
  `mon_head_valid` cell is compared (all 12 int16 channels) with the golden head of that frame.
* **Deadlock watchdog**: no input accept, output beat or head cell for 300k clocks while work
  remains (suspended during harness-generated TREADY=0 bursts) -> fail, with progress counts
  (this is also how *lost* beats show up: the harness waits for them).
* **Measurements**: input stall clocks (TVALID & !TREADY) counted by the harness *and* read from
  CSR IN_STALL_CNT (must agree), first/last accept clock -> clocks per accepted pixel, maximum
  level of each inter-layer FIFO (`lvl_*`), frame-info and detection FIFOs, maximum line-buffer
  write-ahead `D` of each conv3x3 (`dcnt`) — read through `public_flat_rd` probes
  (`tb/verilator/public.vlt`; no RTL change), and with `--log` the clock / input count of every
  m_axis beat and the accept clock of every EOL beat (latency analysis in the runner).
* **Build**: Verilator 5.020 `-O3 --assert --x-assign unique --x-initial unique`, run with
  `+verilator+rand+reset+2 +verilator+seed+<seed>` (every run starts from different random
  register contents; the RTL's synchronous reset must make them irrelevant). `--assert` enables
  the immediate assertions inside the RTL (conv sof/eol/queue/credit checks, pool/peak sof/eol
  checks, frame-info overflow). The `sva` variant additionally binds the concurrent checkers of
  `tb/sva/` (valid/ready hold + payload stability on every periphery stream, FIFO occupancy
  invariants, in-stage frame structure, AXI-Lite response hold) to *every* instance in the full
  design. Speed: ~0.85 M clocks/s (F=16), ~0.4 M clocks/s (F=4).

## 2. Regression matrix and what each gate proves

All runs use the **trained model** (`model/streamdet_int.npz`, ROMs in `rtl/generated/F*`),
THRESH = -135 from `model/streamdet_int.json` unless noted; "low THRESH" = -32768 (every local
maximum of the score map is a detection, ~21 detections per real frame). Each run exists for
F=16 and F=4.

| gate | run | vectors | stimulus | proves |
|---|---|---|---|---|
| a | `real200` | 200 real test scenes 128x128 back-to-back (3,276,800 px) | always-valid input, TREADY=1 | full network bit-exact on real data: 51,200 head cells x 12 channels and 721 m_axis beats identical to golden; sustained clocks/pixel = F |
| a | `lowthr` | 48 real scenes, THRESH -32768 | always-valid, TREADY random 0.9 | detection path under load: 996 detections + 48 footers bit-exact (packet fields, raster order, tie rules, class argmax, w/h clamp) |
| b | `bp_s1..s6` | per seed: 4 real + 4 random 128x128, 64 x 16x16, 16 x 32x32 (low THRESH) | seed-dependent: random valid p=0.05..1, random TREADY p=0.02..0.95, short (100-5k clk) and long (20k-500k clk) TREADY=0 bursts | no deadlock, no loss, no duplication under arbitrary back-pressure; long bursts fill the detection FIFO (16/16), every inter-layer FIFO to its depth and the line buffers to 2W' -> back-pressure reaches s_axis TREADY and releases cleanly; frame-info FIFO reaches 8/8 (F=16) |
| c | `sizes_rand` | phases 16x16 (32 scenes), 64x128 (WxH, 16 scenes), 128x64, 32x48, 128x128, 16x16, 128x16, 16x128; size/THRESH changed over CSR between idle phases | random valid 0.7 / TREADY 0.7 | every legal size class incl. minimum W=H=16, non-square both ways, size changes while idle |
| c | `errors_rand`, `errors_always` | at 128x128, 32x32 and 16x16: junk before SOF, early EOL mid-frame, junk while dropping, missing EOL, mid-frame SOF (also right after pixel 0 and at the last pixel), error in the very last pixel, SOF with TLAST, early EOL in the last row, each followed by a clean resync frame (51 frames, 30 errors, 24 dropped) | random / always-valid | contract §4.2 exactly: zero fill, DROPPED footers, discarded beats, frame ids, ERR/DROP/FRAME/DET/FOOTER counters and sticky STATUS.ERR + W1C over AXI-Lite |
| d | `stream128` | 32 real scenes 128x128 back-to-back | **exactly 1 px every F clocks**, TREADY=1, logged | s_axis never stalls (harness 0 and IN_STALL_CNT 0); detection latency in lines; nominal FIFO occupancy vs the analytic model |
| d | `sizes_periodic` | the `sizes` vectors | 1 px / F, TREADY=1 | zero stall also at every other size incl. W=16 (the FIFO sizing corner) |
| e | `sva_errors`, `sva_bp` | errors / bp_s3 | random + long bursts | the tb/sva concurrent checkers hold on every instance of the real system under errors and full back-pressure |
| c | `oddw_rand` | W in {24, 40, 56, 72, 88, 104, 120} (and 16), H 16..136, random images, low THRESH | random valid 0.7 / TREADY 0.6 | widths that are not powers of two (review round 1) |
| d | `oddw_periodic` | real scenes cropped to W 24 / 40 / 88 / 120 | 1 px / F, TREADY=1 | zero input stall at non-power-of-two widths |
| d | `tall_periodic` | 16x512, 24x504, 128x512, 40x264 | 1 px / F | tallest legal frames (cell_y up to 63 = 6-bit limit, contract §4.1 H <= 512); zero stall |
| c | `fuzz_s1..s3` | per seed: ~130 random segments at W 16/24/32/40 mixing clean frames with every error kind, consecutive errors, SOF+EOL chains, junk runs, stray TLAST; starts with junk + error right after reset (~100 errors, ~93 drops per seed) | random / always-valid | randomised protocol-error injection, compared with `golden.frames_from_stream` |
| c | `wrap_always`, `wrap_rand` | 1030 frames 16x16, early-EOL errors on frames 1021 / 1023 / 1024 | always-valid; TREADY 1 or random 0.3 | system-level frame_id wrap 1023 -> 0 incl. errors around the wrap |
| c | `reset_mid` | 32x32: reset with a partial frame deep in the pipeline; reset after all pixels of a frame were accepted but before its footer | random | frame_id / counters restart at 0, no beat of the killed frame afterwards, core keeps working bit-exact |
| c | `csr_safety` | IMG_W/IMG_H writes in the middle of a frame, at the last pixel, while the last frame drains (all refused with SLVERR, read-back unchanged, STATUS.busy = 1), out-of-range writes while idle (W 136/20/8/0, H 520/1016/12/100: SLVERR), then a legal change to 16x16 and to 24x512 | random | contract §6 size protection; the stream stays bit-exact across every refused write |
| c | `thresh_eq` | 8 real frames, THRESH set to the 50 / 80 / 95 % quantile of the frames' own local-maximum scores | always-valid | `score > THRESH` is strict (a cell with score == THRESH is not a detection) |
| e | `sva_fuzz` | fuzz_s1 | random | SVA checkers under randomised protocol errors |
| d | `lat16`, `lat24` | 3 random frames 16x256 / 24x256, low THRESH, logged | 1 px / F | latency at small widths (informational, `reports/latency.md`) |

Latency (gate d, `reports/latency.md`, `reports/latency.png`): measured 25–32 input lines from
the cell's last input row (mean ~28; time-based 24.4–31.2), max 35 lines from the cell centre
row — below the 40-line gate for both F. The data-dependency floor is 23 lines (3x3 NMS needs
head row r+1, which through four 3x3 convs and three pools needs input row 8r+30).

FIFO occupancy (gate d, `reports/fifo_occupancy.md`): at nominal pacing every inter-layer FIFO
peaks at level 1 (analytic expectation 1 at W=128, <= 2-3 at W=16) and the line-buffer
write-ahead stays below the analytic peak (e.g. L2: 110 measured vs 114 model at F=16, 94 vs 98
at F=4; L3 46 vs 50; L4 22 vs 26). Under stress the FIFOs reach exactly their depth (lossless
back-pressure, never above — also asserted by `sd_sva_fifo`).

Latency at small widths (`lat16`, `lat24`, informational): latency in input lines grows as W
shrinks (64/W lines per grid pixel in L4/L5). At W = 16, F = 4 the worst case is 39.95 lines, a
margin of ~3 clocks to 40; W = 16, F = 16: 37.2; W = 24: 36.6 (F=4) / 34.8 (F=16). The 40-line
requirement is gated at 128x128 only, as specified.

## 3. Harness sensitivity (mutation)

`tb/verilator/mutate.sh` applies one-line bugs to a copy of `rtl/` — one per contract rule — and
requires the harness to fail: NMS tie rules (earlier `<` / later `<=`), argmax tie direction,
`score > THRESH` vs `>=`, requant rounding, input-stage error handling (missing EOL not detected,
zero fill off by one, fill value, junk counted while dropping, mid-frame SOF discarded), frame_id
width (wrap at 512), det_count not cleared, DROPPED flag, output formatter ignoring a full FIFO,
input slice overrun, CSR size protection (busy ignored, no upper bound), and a performance-only
bug (line-buffer write-ahead capped at W'+2: bit-exact, but the zero-stall gate fails). Kill table:
`reports/mutation.md` (all 18 killed).

## 4. Static checks and synthesis

`syn/static_checks.sh`: `verilator --lint-only -Wall` and `yosys hierarchy -check; proc;
check -assert` on the full generated tops (and the synthesis wrapper) for both F — clean
(one documented waiver for reserved ROM bits). `syn/synth_ecp5.sh`: Yosys `synth_ecp5` +
`nextpnr-ecp5 --85k --package CABGA381 --freq 50` without `--timing-allow-fail`; both F meet
50 MHz (61.8 MHz at F=16, 57.5 MHz at F=4 after review round 1). The first P&R found three timing defects in `sd_peak`/`sd_in_stage`
(bug log #1-#3: originally 14.7 / 19.1 MHz) that no simulation could see.

## 5. Honest gaps

* **Simulation, not hardware.** Everything above is Verilator cycle simulation of the RTL; no
  gate-level simulation of the yosys netlist, no board run, no timing simulation. EBR
  read-during-write behaviour on padding rows (docs/conv_engine.md §5) is masked in the RTL
  but only modelled, not measured on silicon.
* **Golden model trust.** The comparison is against `golden.py`; its agreement with a float /
  ONNX reference is the ML flow's ONNX gate, not this one.
* **Coverage is directed + random, not formal or coverage-closed.** No functional-coverage
  model; widths 16..128 (16 of them incl. 24/40/56/72/88/104/120) and heights 16..512 are
  simulated, not every legal combination.
* **CSR**: IMG_W/IMG_H writes while busy or out of range are refused (SLVERR) and tested at unit
  and system level. Since review round 2 THRESH follows the same busy rule (SLVERR), tested by
  `csr_safety` and mutant M22; READY outputs are 0 in reset (tests `reset_hold`, mutants M23–M26). AXI-Lite is exercised at system level by one simple
  master (no simultaneous read/write; the unit bench `test_sd_axil_csr` covers AW/W orderings).
* **Latency** is measured on 92 detections per F (32 frames at the trained THRESH); grid rows
  0 and 15 had no detections in that set (the analysis gives the per-row means).
* **SVA in the system** covers the periphery checkers (`tb/sva`); the conv engines are covered
  by their in-RTL immediate assertions only.
* **Clock-domain / reset**: single clock, synchronous reset; reset during traffic is tested at
  system level (`reset_mid`) with the harness releasing the input; an upstream master that keeps
  TVALID asserted across the reset is not modelled.
* **P&R** without pin constraints (nextpnr places IO freely). The s_axis input now enters an
  input register slice (TREADY is a flip-flop); the AXI-Lite and m_axis paths are unchanged.

## 6. Runtimes (4 vCPU)

| target | time |
|---|---|
| `make all FAST=1` (data, ONNX gate, eval, gen, unit tests, system regression, synthesis + P&R of both F in parallel with the tests, reports) | **9.0 min** (541 s) |
| `make test-sys` (62 runs, 186 M simulated clocks; before review round 1: 30 runs, 154 M) | ~1.5 min at -j 4 (idle machine), 4.3 min at -j 2 |
| `make test-unit` (conv cocotb matrix, 52 jobs incl. the MAX_W 64/128 configs, + periphery) | a few min + ~0.5 min |
| `make syn` (yosys ~70/110 s + nextpnr ~400 s each, F=16 and F=4 in parallel) | ~8.5 min |
| `tb/verilator/mutate.sh` (26 mutant builds + runs) | ~8 min |

## 7. Stretch 1: video overlay

The optional `--overlay` top (`m_axis_vid`, [overlay.md](overlay.md)) has its own benches, outside `make all`:
`make test-ovl-unit` (cocotb unit bench of `sd_overlay` vs `golden.overlay_frame` with a legal random-timing
peak/progress producer), `make test-ovl` (the full-system harness above compiled with `-DSD_OVL`: every
`m_axis_vid` beat is compared too, `reports/overlay_regression.md`), `python3 tb/verilator/mutate_ovl.py`
(`reports/overlay_mutation.md`) and `make static-ovl`. Results: `reports/overlay.md`. The harness's IDLE busy
poll is now bounded by the watchdog interval (found by an overlay mutant, `docs/bug_log.md` OVL-6).

## v2.2 part A additions (sub-cell offset head, packet v2)

* **Python unit tests** (`make test-py`, `python/tests/test_packet.py`, 13 tests): v1/v2 round trips, exact bit
  layout, the strict v1 decoder raises on every v2 beat, the v2.1 decoder (copied verbatim) never yields a
  detection from a v2 beat, unknown versions / types / reserved bits rejected, every accepted random word
  re-encodes to itself, stream-level checks (frame tag, det_count, TLAST, one version), offset codes, overlay centre.
* **Unit (cocotb)**: `peak_fmt_v2` (14 channels, packet v2) and `peak_fmt_v2c` (12 channels, packet v2) next to the
  v1 bench; offset logits around and far outside the clamp range, sizes around 511/512; conv matrix includes the
  L5 32→14 configurations (58 jobs); overlay bench records carry random dx/dy.
* **System**: the regression, overlay, shapes and PCB runners compare against `golden.frame_beats(..., pkt)`;
  `tb_top.cpp` takes the head width (12/14 channels) from the Verilated port. Mutation: 34 system mutants
  (M27–M34 hit the offset path, offset clamps, dx/dy order, version fields and frame tag) and 18 overlay mutant
  runs (O9–O12 hit the offset centre and the new progress / scan rules) — all killed.
* **Formal**: `fv_peak.sv` `FV_V2` (offset codes, 511 clamp) + 3 mutants; every solver run is time-limited.
* Two testbench defects were found on the way (docs/bug_log.md V22-1 stale overlay vectors, V22-2 busy-poll bound).

## v2.3: the variant tops (F4_320, F4_pcb, nano)

```
 make test-variants     tb/run_variants.sh [--quick]: lint + yosys check of the variant parameterisations,
                        run_periph.py --variants --all (12 benches + 3 top smoke tests), run_conv.py --variants
                        (F4_320 / F4_pcb conv instances), run_nano_conv.py (sd_nano_conv); part of `make all`
 make formal-variants   formal/run_formal.sh --variants (docs/formal.md v2.3)
 make mutate-variants   tb/mutate_variants.py: unit -> formal -> system per mutant (reports/mutation_variants.md)
```

* The top smoke test (`tb/cocotb/periph/test_top_smoke.py`) takes `SMOKE_SIZES` / `SMOKE_PXW` and now also reads
  VERSION / F / FOLD_CFG and compares them with the top's `params.json` (a mutant with a wrong FOLD_CFG in the PCB
  top survived every other test).
* The variant system regressions (`run_shapes.py`, `run_pcb.py`, `run_nano.py`) accept `--exe/--runs/--tag`
  for the mutation runner; the cocotb runners accept `SD_RTL` / `SD_BUILD_ROOT` / `SD_TOP` (mutated RTL copies).
* Kill rates: main F-tops 34/34, overlay 18/18, F4_320 18/18, F4_pcb 18/18, nano 20/20.
