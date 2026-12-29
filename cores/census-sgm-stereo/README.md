# Census-SGM stereo v2.0

[繁體中文](README.zh-TW.md) · [Interfaces and registers](docs/spec.md) · [Status](STATUS.md) · [Third-party notices](THIRD_PARTY_NOTICES.md)

This SystemVerilog core computes disparity from two 8-bit grayscale camera streams.
Use `sgm_top` for a rectified pair or `stereo_top` to apply software-supplied camera
maps before 5×5 census and four-path semi-global matching. The default design
processes one pixel pair per cycle and evaluates 64 candidate disparities.

[Reproduce the results](#reproduce-the-results) or run `make verify-reports` to check the archived
evidence offline. The [original v2.0 run](reports/summary.json) passed 53 of 53 acceptance checks.
Timing and throughput below come from place and route and simulation. No physical board was tested.

## Rectified stereo results

Bad-2 and bad-4 are the percentages of evaluated pixels whose disparity error exceeds 2 and
4 pixels, respectively. Lower is better. All methods use the same mask and count invalid estimates as errors.

| Middlebury 2014 Motorcycle (741x500), finite GT & x >= 64, invalid counted bad | bad-2 | bad-4 |
|---|---:|---:|
| **This RTL** (census 5x5, 4 paths, D=64, P1=4, P2=24) | **10.30 %** | 8.11 % |
| This RTL + 3x3 median | **9.61 %** | 7.72 % |
| OpenCV StereoSGBM (blockSize 5, P1 200, P2 800) | 10.49 % | 9.16 % |
| OpenCV StereoBM (15) | 20.34 % | 19.24 % |
| Census WTA (no aggregation) | 45.82 % | 40.70 % |
| **Right camera gamma 0.5: this RTL / SGBM** | **10.48 % / 39.21 %** | |

| ECP5 LFE5U-85F-6 (D=64, PATHS=4) | LUT4 | CCU2C | FF | DP16KD | DSP | post-route Fmax | 741x500 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Yosys 0.33 + nextpnr-ecp5 0.6, 3 seeds | 19,819 | 7,584 | 8,580 | 71 | 0 | median 25.17 MHz (20 MHz gate met on all 3 seeds) | 67.5 fps |

## v2.0: from raw cameras to disparity

A real stereo pair must be rectified first. `rtl/stereo_top.sv` puts a streaming rectifier in front of the engine, so
the input is the **raw, distorted, misaligned** pair.

| bad-2 (Motorcycle, D=64) [reports/rectify_quality.md](reports/rectify_quality.md) | not rectified | **RTL rectified** | original pair |
|---|---:|---:|---:|
| GT known, x >= 64 | 93.88 % | **12.05 %** | 10.30 % |
| the same, pixels seen by both raw cameras | 93.89 % | **11.26 %** | 10.34 % |
| raw pair after its best constant shift (dx, dy), true raw offsets | 64.32 % | | |

```text
s_axis raw {right,left} -> rect_core -> sgm_top -> m_axis disparity
  writer        one circular line buffer per camera, 32 rows, 4 parity banks (a 2x2 block hits each bank once)
  rect_mapgen   16x16-cell node map (1/32 px) -> per-pixel source position; accumulator, no per-pixel multiplier
  interlock     read only complete rows; never overwrite a row still needed: N >= U + Dn + 1 (12 + 15 + 1 <= 32)
  bilinear      OpenCV fixed-point arithmetic, bit-exact
```

| Check | Result |
|---|---|
| Golden remap == `cv2.remap` (OpenCV 5.1.0; dense, compressed and random maps) | 26 images, 11.2 M pixels, 0 mismatches [reports/rectify_golden.json](reports/rectify_golden.json) |
| RTL rectifier == `cv2.remap`, random cameras / random maps / full-window maps, random back-pressure | 123 random frames + 4 full Motorcycle frames, 0 mismatches [reports/sim/rect_random.json](reports/sim/rect_random.json), [reports/sim/rect_variants.json](reports/sim/rect_variants.json), [reports/sim/rect_motorcycle.json](reports/sim/rect_motorcycle.json) |
| Raw -> disparity RTL == golden | D=16 (II=1 and II=2): 69 frames; D=64: 2 full frames; 0 mismatches [reports/sim/rect_full.json](reports/sim/rect_full.json) |
| Compressed map vs OpenCV's own map | max 1/32 px, mean 0.18/32 px (target 1/8 px) |
| Line-buffer shadow model | 0 violations in 48.6 M reads (all v2.0 suites, incl. the SGM row buffers) |
| Framing errors (9 directed cases), wrong ROWS_UP, node-memory limit, ENABLE, registers | sticky bits as specified, no hang, next frame bit-exact |
| Fuzz: random beat damage, size changes, resets in mid-frame | 32 jobs, 960 frames, 0 mismatches [reports/sim/rect_fuzz.json](reports/sim/rect_fuzz.json) |
| Planted bugs | 20/20 caught [reports/mutation_rect.json](reports/mutation_rect.json) |

| ECP5-85F-6, place and route [reports/ppa.md](reports/ppa.md) | LUT4 | FF | DP16KD | MULT18 | Fmax, 3 seeds (MHz) | target reached |
|---|---:|---:|---:|---:|---:|---|
| v1.x engine, II=1 | 19,819 | 8,580 | 71 | 0 | 24.90 / 25.17 / 25.64 | 20 MHz: 3/3 |
| **v2.0 rectification + engine, II=1** | 21,208 | 10,784 | **111** | 14 | 24.29 / 24.32 / 25.03 | **20 MHz: 3/3** |
| v2.0 with the II=2 engine | 19,645 | 18,065 | 111 | 14 | 49.64 / 53.30 / 54.73 | 50 MHz: **2/3** |
| rectification front end alone | 2,127 | 2,281 | 40 | 14 | 78.24 (1 seed) | - |

No run counted towards the 20 MHz gate uses `--timing-allow-fail`. At the median 24.32 MHz the raw-to-disparity pipeline does **63.4 fps at 741x500**
(383,358 clocks per frame, measured). The front end is not the bottleneck: the critical path stays in the SGM
horizontal recurrence. With the II=2 engine one of three seeds misses 50 MHz by 0.36 MHz, so 50 MHz is reported as a target there,
not as a passed gate.

The raw pair is synthetic: Motorcycle pushed through an inverse camera model (radial and tangential distortion, up to
0.6 degrees of rotation per axis; 9.4 px mean row misalignment), so the ground truth stays known. The derivations of
the buffer depth and the EBR count are in [docs/design-decisions.md §11](docs/design-decisions.md).

## Design trade-offs

- **64 disparities x 4 paths every clock.**
- **A loop-carried recurrence whose Fmax limit is measured and ablated.** PATHS=4 vs PATHS=3 is a synthesis
  parameter.
- **390-bit-wide row memories.** They are built from 66 explicit simple-dual-port EBR banks, with a derived
  write-delay rule for the read/write hazard.
- **Bit widths backed by a formal proof.** L <= 63 and S <= 252 (8 bits) are proved with abc pdr.

## Architecture

```text
s_axis {right,left} gray, TUSER=SOF, TLAST=EOL (WIDTH 16..1024)
 -> frame_guard      sticky framing errors, resync at SOF; virtual-raster tick generator (global clock enable)
 -> census5x5 x 2    1024x32 packed line buffer + 5x5 window, edge replicate without bubbles -> 24-bit codes
 -> cost_unit        right-code delay line (D x 24 b); 64 x popcount(cL ^ cR(x-d)); C = 24 for x < d
 -> sgm_core
      path_h  (H)    single-cycle loop: L,L+P1,m regs -> min/add/compare -> 64-input min tree -> regs  <- Fmax
      path_diag x 3  TL / T / TR: previous-row word {m, L[63:0]} = 390 b in 22 x (1024x18) SDP banks each,
                     read at x+dx one tick early, written with delay L_w = 2 (rule 2 <= L_w <= MIN_W-2)
      S = sum (8 b)  -> argmin tree, 6 levels, registered every 2, lowest d on ties
 -> median3x3        cv2.medianBlur semantics, 2-stage exchange network (optional, MEDIAN_EN)
 -> INVALIDATE_LEFT  x < D -> 0xFF
 -> 2-entry skid     m_axis TDATA[7:0], identical framing; m_axis_tready never reaches the clock enable
```

AXI4-Lite: WIDTH, HEIGHT, P1, P2 (clamped to <= 39 for the 6-bit bound), D (read-only), MEDIAN_EN,
INVALIDATE_LEFT, CTRL, STATUS (W1C sticky errors), FRAMES, CYCLES, VERSION. Full specification:
[docs/spec.md](docs/spec.md). Design trade-offs: [docs/design-decisions.md](docs/design-decisions.md).

## Results

### Quality: identical mask for every method [reports/quality.md](reports/quality.md)

| Method | bad-1 % | bad-2 % | bad-4 % | RMS (own valid) | bad-2 on own valid px | invalid % |
|---|---:|---:|---:|---:|---:|---:|
| RTL census-SGM 4-path | 14.79 | **10.30** | 8.11 | 6.07 | 10.30 | 0.00 |
| RTL + 3x3 median | 12.77 | **9.61** | 7.72 | 5.73 | 9.61 | 0.00 |
| 3-path variant (no H loop, golden) | 16.60 | 11.78 | 9.30 | 6.42 | 11.78 | 0.00 |
| Census 5x5 WTA | 50.92 | 45.82 | 40.70 | 15.82 | 45.82 | 0.00 |
| OpenCV StereoBM (15) | 22.09 | 20.34 | 19.24 | 4.85 | 6.90 | 14.43 |
| OpenCV StereoSGBM (5, 200, 800) | 12.64 | 10.49 | 9.16 | 5.01 | 7.29 | 3.45 |

SGBM marks 3.45 % of the mask invalid, and the table counts those pixels as bad. On only the pixels SGBM keeps,
its bad-2 is 7.29 %. Both numbers are reported, and the gates (frozen before any RTL, [reports/quality_gates.json](reports/quality_gates.json))
use the identical mask.

### Radiometric robustness: only the right camera is distorted [reports/radiometric.md](reports/radiometric.md)

| bad-2 % | none | +40 offset | gain 0.6 | gamma 0.5 | vignetting 1 -> 0.55 |
|---|---:|---:|---:|---:|---:|
| **RTL census-SGM** | 10.30 | **10.86** | **10.62** | **10.48** | **10.53** |
| OpenCV StereoSGBM | 10.49 | 27.39 | 17.47 | 39.21 | 14.46 |
| RTL pixels unchanged vs undistorted | 100 % | 98.2 % | 88.5 % | 93.4 % | 92.4 % |

Census compares only the order of intensities inside the window. Any monotonic brightness change between the two
cameras therefore leaves most codes unchanged, while SGBM's absolute-difference cost sees the whole change.

### PPA and the Fmax ablation [reports/ppa.md](reports/ppa.md)

| Configuration | LUT4 | DP16KD | Fmax (post-route, -6) | bad-2 |
|---|---:|---:|---:|---:|
| D=64, PATHS=4 | 19,819 | 71 | 25.17 MHz median of 3 seeds (max 25.64) | 10.30 % |
| D=64, PATHS=3 (no horizontal loop) | 16,102 | 71 | 32.46 MHz | 11.78 % |
| D=32, PATHS=4 | 10,760 | 38 | 28.81 MHz | 63.40 % (GT reaches 60 px) |

![pareto](docs/img/pareto.png)

At the median Fmax the engine processes 67.5 fps at 741x500 and 81.4 fps at 640x480; frames run
back to back with a 3-line drain. The 71 DP16KD are 3 paths x 22 banks + 4 census + 1 median. The bank count is
set by bandwidth, not capacity: each pixel reads 1,170 bits and writes 1,170 bits of path state.
A yowasp `synth_xilinx` estimate for xc7z020 is also in [reports/ppa.md](reports/ppa.md). The Vivado run is scripted but
**NOT RUN**; see below.

## Stretch features (synthesis parameters, bit-exact to the extended golden)

### Left-right check, uniqueness ratio and Q4 sub-pixel (RTL output, Motorcycle) [reports/stretch_quality.md](reports/stretch_quality.md)

| Method | invalid % | bad-2 all | bad-2 on valid px | bad-0.5 on valid px | RMS on valid px |
|---|---:|---:|---:|---:|---:|
| MVP (dense, integer) | 0.0 | 10.30 | 10.30 | 31.95 | 6.07 |
| + LR check (thr 1) | 7.30 | 12.52 | **5.63** | 27.49 | 4.24 |
| + LR check + uniqueness 10 % | 8.89 | 13.43 | **4.98** | 26.64 | 3.91 |
| + Q4 sub-pixel | 0.0 | 10.18 | 10.18 | **23.73** | 6.07 |
| + Q4 sub-pixel + median | 0.0 | 9.53 | 9.53 | **18.62** | 5.73 |
| + Q4 sub-pixel + LR check | 7.30 | 12.44 | 5.55 | 18.69 | 4.23 |
| OpenCV StereoSGBM (its own LR/uniqueness) | 3.45 | 10.49 | 7.29 | 17.31 | 5.01 |

The right view comes from a diagonal search over the same S volume (no second aggregation): a D-entry
accumulator array shifts once per pixel, and a D-deep register chain feeds the LR compare at a fixed latency.
Uniqueness uses the OpenCV rule with an integer compare. Sub-pixel uses a 17-way comparator bank instead of a
divider. All three are bit-exact on 32 random D=16 frames and on 7 full Motorcycle runs at D=64.

### II=2 mode: 50 MHz met [reports/ppa.md](reports/ppa.md)

II=2 gives each pixel two clocks. In every loop, the work that depends only on values already stable since the
previous tick (C + P2, min(L, L(d+-1)+P1) + C, m + P2, the min of the neighbours read from the EBR) runs in the off
cycle, so the tick cycle is one subtract and one compare plus two min-tree levels. The census and median row
selects are equality tests on registered constants. The golden model is unchanged (bit-exact, CYCLES exactly 2x).

All three seeds pass **`--freq 50` without `--timing-allow-fail`: 57.86 / 52.60 / 51.59 MHz**. The pixel rate
is 26.30 Mpixel/s against 25.17 for II=1 (+4.5 %), at the same LUT4 and EBR and +7.3 k FF. The critical path is
still mostly routing. The two-row interleave would keep one pixel per clock at this clock rate (about 2x the
pixels). It needs a raster re-order and is left as future work ([docs/design-decisions.md §9](docs/design-decisions.md)).

Final runs (RTL v1.4) [reports/ppa.md](reports/ppa.md):

| Build | II | LUT4 | FF | DP16KD | MULT18 | post-route Fmax (median / max) | gate | Mpixel/s |
|---|---:|---:|---:|---:|---:|---|---|---:|
| D=64, PATHS=4 | 1 | 19,819 | 8,580 | 71 | 0 | 25.17 / 25.64 MHz | 20 MHz, 3/3 seeds | 25.17 |
| D=64, PATHS=4, II=2 | 2 | 19,653 | 15,861 | 71 | 0 | 52.60 / 57.86 MHz | 50 MHz, 3/3 seeds | 26.30 |
| D=64, PATHS=4, LR + uniqueness + Q4 | 1 | 23,690 | 14,778 | 72 | 10 | 22.27 MHz (1 seed) | report | 22.27 |
| D=64, PATHS=4, census 7x7 | 1 | 24,948 | 10,673 | 73 | 0 | 24.72 MHz (1 seed) | report | 24.72 |
| D=128, PATHS=3 | 1 | 30,855 | 13,854 | 134 | 0 | 31.05 MHz (1 seed) | report | 31.05 |

### Census 7x7, D = 128, folded variant (stretch 5) [reports/stretch5_quality.md](reports/stretch5_quality.md)

`CENSUS_R=3` builds a 7x7 census (48 bits). The cost is `popcount >> 1` (0..24), so every datapath width stays the
same. `D=128` is now built and tested (32 random frames up to d = 127 plus Motorcycle, 0 mismatches, 5x5 and 7x7).
Motorcycle, RTL output, bad-2 %:

| build | x >= 64 | x >= 128 |
|---|---:|---:|
| 5x5, D=64 (default) | 10.30 | 9.82 |
| 7x7, D=64 | 10.14 | 9.61 |
| 5x5, D=128 | 18.58 (x < 128 invalid) | 9.98 |
| 7x7, D=128 | 18.37 (x < 128 invalid) | 9.75 |

D=128 with four paths does not place on the LFE5U-85F (99 % of the logic cells); three paths fit (76 %, 31.05 MHz).
A folded P=16 variant for the LFE5U-25F is **an estimate only, not built**: about 15-17 k slices, about 46 of 56
EBR at W=640, 35-45 MHz, so 9-11 Mpixel/s ([docs/design-decisions.md §10](docs/design-decisions.md)).

### More real pairs (stretch 4) [reports/extra_pairs.md](reports/extra_pairs.md)

Eight Middlebury 2001/2003 pairs from opencv_extra (quarter size, fetched by `make extra`, git-ignored, never
redistributed). RTL output, simulated in Verilator with back-pressure, 24 frames 0 mismatches against the golden.
P1/P2 are still the Motorcycle values. bad-2 %, GT known & x >= 64:

| pair | size | GT>63 % | RTL==golden | RTL bad-2 all | RTL+median | SGBM all / valid (inv %) | RTL gamma | SGBM gamma all / valid |
|---|---|---:|---|---:|---:|---:|---:|---:|
| barn2 | 430x381 | 0.0 | 0 mismatch | 3.14 | 2.35 | 3.77 / 2.48 (1.32) | 3.22 | 25.7 / 11.86 |
| bull | 433x381 | 0.0 | 0 mismatch | 1.62 | 1.13 | 1.77 / 1.71 (0.06) | 1.64 | 15.46 / 6.95 |
| cones | 450x375 | 0.0 | 0 mismatch | 5.9 | 5.44 | 7.83 / 5.84 (2.12) | 5.92 | 40.5 / 23.81 |
| poster | 435x383 | 0.0 | 0 mismatch | 3.83 | 2.81 | 3.91 / 2.37 (1.58) | 3.99 | 21.08 / 11.17 |
| sawtooth | 434x380 | 0.0 | 0 mismatch | 3.17 | 2.85 | 3.79 / 2.7 (1.13) | 3.19 | 23.15 / 12.06 |
| teddy | 450x375 | 0.0 | 0 mismatch | 9.44 | 8.79 | 11.1 / 8.91 (2.41) | 9.7 | 43.2 / 28.74 |
| tsukuba | 384x288 | 0.0 | 0 mismatch | 7.82 | 6.67 | 6.57 / 5.33 (1.3) | 7.86 | 53.94 / 37.0 |
| venus | 434x383 | 0.0 | 0 mismatch | 3.17 | 1.91 | 1.93 / 1.41 (0.52) | 3.23 | 26.27 / 13.24 |
| **mean** | | | | **4.76** | 3.99 | 5.08 / 3.84 | 4.84 | 31.16 / 18.1 |

On clean pairs the RTL is on par with SGBM when invalid pixels are counted (mean 4.76 vs 5.08 %), worse on SGBM's
own valid pixels (SGBM drops 1.3 % as invalid); with gamma 0.5 on the right camera SGBM degrades by 26 points and the
RTL by 0.08.

## Verification

| Check | Result |
|---|---|
| Golden (vectorized NumPy) vs independent Python-int loop, 50 random frames, random P1/P2 | 0 mismatches, 10,270 px compared raw + the same frames invalidated, H 1..15, W 1..39, P1 0..63 [reports/golden_check.json](reports/golden_check.json) |
| Gray formula vs `cv2.cvtColor` / median vs `cv2.medianBlur` | 0 / 0 mismatches (2,000,000 colours) |
| RTL == golden, D=16: 104 random frames 16x8 .. 96x64 plus 1024-wide, random P1/P2 incl. 0/0 and 63/39 | 0 mismatches [reports/sim/random_d16.json](reports/sim/random_d16.json) |
| RTL == golden, D=64: full Motorcycle (median off/on, 4 radiometric variants, back to back) | 0 mismatches [reports/sim/motorcycle_d64.json](reports/sim/motorcycle_d64.json) |
| RTL == golden, D=64: 12 procedural frames at 320x240 and 640x480 | 0 mismatches [reports/sim/procedural_d64.json](reports/sim/procedural_d64.json) |
| Corners: PATHS=3 (D=16 random + full Motorcycle at D=64), D > WIDTH and H = 1..11 at D=64, register writes in mid-frame | 0 mismatches [reports/sim/corners.json](reports/sim/corners.json) |
| TVALID gaps / TREADY profiles | 8 seeded profiles, 30-100 % duty, random and bursty, on every run |
| Row-buffer shadow model (every TL/T/TR read returns row y-1 data, no same-cycle collision) | 0 violations over 46,376,722 reads (all suites) |
| Framing errors: early SOF, short line, long line, data before SOF, SOF+TLAST on the first pixel, two bad frames back to back | 10 cases: sticky bit set, W1C clears, next frame bit-exact [reports/sim/errors_d16.json](reports/sim/errors_d16.json) |
| cocotb unit taps on Icarus: census, cost, L per path, S, WTA, median, output | 5 tests, 0 mismatches, 427 WTA ties checked for the lowest-index rule [reports/cocotb.json](reports/cocotb.json) |
| Formal (SymbiYosys, Yosys 0.33) | 23/23 required proofs OK: bit-width bounds L <= 63 (abc pdr, D=4/8; diagonal step also D=64) and S <= 252; WTA lowest-index miter D=8 (z3 BMC depth 12 + k-induction); AXI4-Stream properties incl. a data-integrity scoreboard by k-induction on the full design; 5/5 negative controls (one per proof family) fail as expected [reports/formal.json](reports/formal.json) |
| verilator -Wall (D=16/32/64, PATHS=3/4), yosys check, no latches | clean [reports/lint.txt](reports/lint.txt) |
| Verilator line coverage (RTL) | 98.59 % [reports/coverage/](reports/coverage/) |
| Functional bins | WTA ties, x < d, P1/P2 extremes, WIDTH 16 and 1024, all 8 back-pressure profiles hit |
| Mutation test: planted RTL bugs that must fail the regression | 38/38 caught [reports/mutation.json](reports/mutation.json) |

The bugs found along the way, and which check caught each, are in [docs/bug_log.md](docs/bug_log.md).

## Limitations

- **The LR check is off in the default build.** Without it, occluded pixels get confident wrong disparities
  (streaks left of foreground edges). The LRU=1 build fixes this at +3.9 k LUT4 and 22.3 MHz.
- **P1/P2 were tuned on Motorcycle**, the only real pair available offline. The sensitivity is small (10.2-10.8 %
  for P1/P2 from 2/16 to 8/39). The synthetic scenes are held out, and on those clean scenes OpenCV SGBM is better
  (mean bad-2 2.6 % vs 4.9 %, [reports/quality.md](reports/quality.md)); the RTL's advantage is robustness, not peak accuracy.
- **Low ECP5 pixel rate.** The single-cycle horizontal recurrence caps the II=1 build at 25.17 MHz on a -6 device
  (741x500 at 67.5 fps, 640x480 at 81.4 fps). II=2 meets 50 MHz on 3/3 seeds, but it halves the pixels per clock,
  so it only reaches 26.3 Mpixel/s (+4.5 %). A real 2x needs the two-row interleave, which is not built.
- Sub-pixel output only in the SUBPIX=1 build. Nine real pairs in total, all from Middlebury and all small; no
  outdoor or automotive data.
- **The v2.0 raw pair is synthetic** (known camera model applied to a rectified pair). No real uncalibrated camera has been
  connected, and calibration itself (finding K, D, R, P) is software, not part of this repo.
- The rectifier accepts the next frame only after its own drain (3.5 % of a 741x500 frame).
- **The default map memory holds 2,048 nodes per camera**: enough for 1024x480, not for 1024x768 (build with NA = 12;
  a frame that needs more sets STATUS[6]).
- The xc7z020 numbers are a Yosys estimate. Vivado has not been run (see below).

## Reproduce the results

Run commands from this core's directory. The smoke test requires Python 3.12 or 3.13,
GNU Make, g++, Verilator 5.020 and Yosys 0.33. See the [recorded versions](reports/versions.txt).

```bash
make verify-reports
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
make smoke
```

`make smoke` preserves the archived reports. It checks both reference models, mutation targets
and lint, then uses Verilator for 104 SGM frames, 58 rectification frames and one register test.

For a complete rebuild, use a fresh checkout on Ubuntu 24.04 with network access and permission
to install system packages. The full flow updates local reports and renders figures locally using
the stereo pair supplied by scikit-image.

```bash
./scripts/setup.sh
make all
```

- `make all PNR=reuse` checks the archived P&R results against the current RTL before reusing them.
- `make extra` downloads eight additional Middlebury pairs. External data, derived scene images and
  point clouds stay local.
- `make dist` archives the committed files of this core from Git HEAD.

The optional [Vivado script](scripts/vivado/impl_xc7z020.tcl) targets xc7z020clg400-1 at 50 and
75 MHz. **Vivado has not been run.**

## References

- R. Zabih, J. Woodfill, "Non-parametric local transforms for computing visual correspondence", ECCV 1994.
- H. Hirschmuller, "Stereo processing by semiglobal matching and mutual information", IEEE TPAMI 30(2), 2008.
- D. Scharstein et al., "High-resolution stereo datasets with subpixel-accurate ground truth", GCPR 2014.
  The Motorcycle pair comes bundled with scikit-image.
- FP-Stereo (HLS stereo on FPGA, GitHub) and Thesis_SGM_FPGA (GitHub): the HLS prior work this RTL contrasts with.
- MathWorks Vision HDL Toolbox, "Stereo Disparity Using Semi-Global Block Matching" (HDL reference design).
- AMD Vitis Vision Library, stereo block matching / SGBM functions.
- NVIDIA VPI, Stereo Disparity Estimator (SGM-based).
- OpenCV `StereoSGBM` / `StereoBM` are used as baselines.

Acknowledgements: no third-party RTL is included. Toolchain: Yosys, nextpnr, Project Trellis, Verilator, Icarus,
cocotb, SymbiYosys.

License: MIT (see [LICENSE](LICENSE)).
