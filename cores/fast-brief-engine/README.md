# fast-brief-engine

**A streaming FAST-9/16 + NMS + BRIEF-256 feature engine in synthesizable SystemVerilog whose keypoints are bit-exact to OpenCV 5.1.0 `cv2.FastFeatureDetector`. It was compared directly against OpenCV on 3,600 frames at 9 thresholds with NMS on and off: 0 mismatching keypoints. Its descriptors are bit-exact to a golden model, and their Hamming distances equal `cv2.BFMatcher(NORM_HAMMING)`.**

**v2 (`fbe_top_v2`)** adds scale and rotation: a 3-level pyramid bit-exact to `cv2.pyrDown`, FAST/NMS on every level,
ORB intensity-centroid orientation in 32 integer bins (no atan), and BRIEF-256 steered per bin. Every level's keypoints
equal cv2 FAST on the `cv2.pyrDown` image, and every record equals the v2 golden (0 mismatches). See [v2](#v2-multi-scale-rotation-aware-engine-fbe_top_v2) below.

**v3.0 (`fbe_top_v3`)** adds feature matching: a brute-force Hamming matcher `fbe_bfm` whose match, knn2 and
crossCheck results equal `cv2.BFMatcher(NORM_HAMMING)` record for record, ties included, placed behind the unchanged
v2 front end. Each frame is matched against the previous one in hardware. Gates G1–G5 pass with 0 mismatches; see
[v3.0](#v30-feature-matching-fbe_top_v3-fbe_bfm) below.

[繁體中文說明](README.zh-TW.md) · MIT license

## Release v3.0: limits, results, reproduction

**Limits**
- **Never run on a physical board.** Every result comes from simulation, formal proofs and P&R timing estimates.
- **The Vivado scripts and the Vitis comparison plan in `vivado/` have not been run,** so there are no Xilinx figures.
- **The integrated top `fbe_top_v3` at speed grade -6 is placed and routed for 50 MHz** (Fmax over 3 seeds: 56.66 / 74.37 / 52.80 MHz). It does not reach the 75 MHz used for the other builds.
- Builds with less than 3 % timing margin: `fbe_top_v2`, NLEV=2 -6 (+0.8 %), `fbe_top_v2`, NLEV=3 -6 (+1.4 %), `fbe_top_v3`, NLEV=2, P=4 (integrated top) -8 (+1.2 %).
- Fmax is nextpnr's estimate and moves from run to run with small netlist changes. The full v1 builds (PATCH 25 and 31) are run with `--timing-allow-fail`, so for them the table reports a measurement, not a gate.

**Results.** One `make all` on a fresh copy of this release: 58 / 58 checks PASS. All checks with their numbers are in
[docs/cleanroom_v3.0.md](docs/cleanroom_v3.0.md). Place and route on an ECP5-85F:

| build | speed | LUT4 | FF | DP16KD | target (MHz) | Fmax (MHz) | seeds | meets target |
|---|---:|---:|---:|---:|---:|---|---|---|
| `fbe_top`, FAST only | -6 | 2,702 | 2,285 | 10 | 75 | 93.83 | 1 | 1 / 1 |
| `fbe_top`, FAST only | -8 | 2,702 | 2,285 | 10 | 75 | 120.41 | 1 | 1 / 1 |
| `fbe_top`, PATCH 25 | -6 | 5,508 | 8,670 | 39 | 75 | 79.93 | 1 | 1 / 1 |
| `fbe_top`, PATCH 25 | -8 | 5,508 | 8,670 | 39 | 75 | 110.00 | 1 | 1 / 1 |
| `fbe_top`, PATCH 31 | -6 | 5,773 | 11,006 | 43 | 75 | 86.60 | 1 | 1 / 1 |
| `fbe_top`, PATCH 31 | -8 | 5,773 | 11,006 | 43 | 75 | 111.01 | 1 | 1 / 1 |
| `fbe_match` (standalone) | -6 | 8,640 | 4,062 | 64 | 75 | 84.93 | 1 | 1 / 1 |
| `fbe_match` (standalone) | -8 | 8,640 | 4,062 | 64 | 75 | 117.70 | 1 | 1 / 1 |
| `fbe_top_v2`, NLEV=2 | -6 | 17,376 | 25,299 | 95 | 75 | 75.60 | 1 | 1 / 1 |
| `fbe_top_v2`, NLEV=2 | -8 | 17,376 | 25,299 | 95 | 75 | 104.77 | 1 | 1 / 1 |
| `fbe_top_v2`, NLEV=3 | -6 | 27,517 | 37,058 | 123 | 75 | 76.03 | 3 | 1 / 1 |
| `fbe_top_v2`, NLEV=3 | -8 | 27,517 | 37,058 | 123 | 75 | 90.83 | 1 | 1 / 1 |
| `fbe_bfm`, P=16 (standalone) | -6 | 21,437 | 13,709 | 131 | 75 | 86.38 / 91.10 / 86.69 | 1, 2, 3 | 3 / 3 |
| `fbe_bfm`, P=16 (standalone) | -8 | 21,437 | 13,709 | 131 | 75 | 112.61 / 114.90 / 117.43 | 1, 2, 3 | 3 / 3 |
| `fbe_top_v3`, NLEV=2, P=4 (integrated top) | -6 | 26,059 | 32,169 | 138 | 50 | 56.66 / 74.37 / 52.80 | 1, 2, 3 | 3 / 3 |
| `fbe_top_v3`, NLEV=2, P=4 (integrated top) | -8 | 26,059 | 32,169 | 138 | 75 | 79.05 / 96.91 / 75.87 | 1, 2, 3 | 3 / 3 |

The other documents (`STATUS.md`, `docs/`) are working notes. They quote the run that was current when each part was written, and
commit hashes from a development history that is not published. Where a number differs, the table above is the one for this release.

**Reproduction** (Ubuntu 24.04; about 161 minutes on 4 vCPU, mostly place and route):
```bash
make deps    # installs the tools: apt, pip, and SymbiYosys from its git tag into ~/.local
make all     # every check, place and route, figures; ends with the PASS/FAIL list in build/reports/summary.md
```
Ubuntu's own Python refuses system-wide `pip install`. In that case create and activate a virtual environment first
(`python3 -m venv .venv`). The recorded run used a separately installed Python, so the virtual-environment route is untested.

Versions used: Verilator 5.020, Icarus Verilog 12.0, Yosys 0.33, nextpnr-ecp5 0.6, SymbiYosys tag yosys-0.33, Python 3.13.18. Python packages: opencv-python-headless 5.1.0.95, numpy 2.5.3, scipy 1.18.1, scikit-image 0.26.0, scikit-learn 1.9.1, matplotlib 3.11.2, pillow 13.0.0.post1, imageio 2.38.2, cocotb 2.1.0. Only OpenCV and cocotb are pinned by `make deps`.

Third-party material and licences: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

![tracking](docs/img/tracking.gif)

*RTL keypoints and BRIEF matches on a synthetic homography sequence (Verilator model of the RTL). Green = correct match per ground truth, red = wrong. 7,229 matches over 23 frame pairs, precision 0.954.*

v1 gates: re-verified, together with all v2 and v3 gates, in the v3.0 clean-room `make all` (58 / 58 checks PASS). The numbers below are from that run.

| v1 result (`fbe_top`, all reproduced by `make all`) | Number |
|---|---|
| RTL keypoints (x, y, score) vs `cv2.FastFeatureDetector` TYPE_9_16 | **3,600 frames vs cv2 (18 settings: t ∈ {0,1,5,10,20,40,80,254,255} × NMS on/off), 0 mismatches**; plus 720 DESC_EN=1 re-runs beat-exact vs golden |
| Golden model vs OpenCV (IPP on and off, up to 1280×1024) | 7,208 combinations, 7.9 M keypoints, 0 mismatches |
| RTL BRIEF-256 descriptors vs golden (PATCH 25 and 31) | 127,992 descriptors (unit) + 17,301 (system), 0 mismatches |
| Hamming distances from RTL descriptors via `cv2.BFMatcher` vs golden | 6,111 matches, 0 differences |
| Keypoint-FIFO / MAX_KP drop counters vs golden | 93.6 k drops in 71 frames, 0 differences |
| Random TVALID/TREADY, error injection + resync, mid-frame reset | 280 + 756 + 270 frames, 0 mismatches; 252 frames after errors resynced bit-exact |
| Formal (SymbiYosys, `abc pdr`) | optimized FAST score tree ≡ naive 16-arc × 9-pixel reference for all inputs (8 lemmas chained by hand; pipeline equivalence by BMC depth 10 + hold proof) |
| Verilator coverage | 99.2 % line+branch, 97.8 % toggle |
| ECP5-85F, FAST-only `fbe_top` (BRIEF_EN=0) | **93.8 MHz @ -6, 120.4 MHz @ -8** (75 MHz gate passes), 2.7 k LUT4, 2.3 k FF, 10 EBR |
| ECP5-85F, full build FAST + BRIEF-256 | **P25: 79.9 MHz @ -6** / 110.0 @ -8, 5.5 k LUT4, 8.7 k FF, 39 EBR, 0 DSP; **P31: 86.6 MHz @ -6** / 111.0 @ -8, 5.8 k LUT4, 11.0 k FF, 43 EBR |
| Stretch: hardware Hamming matcher (512 × 256 b, 8 lanes, ratio test) | 38,368 queries == golden == `cv2.BFMatcher.knnMatch(k=2)` distances; 84.9 MHz @ -6, 8.6 k LUT4, 64 EBR |

## v2: multi-scale, rotation-aware engine (`fbe_top_v2`)
Contract: [docs/spec_v2.md](docs/spec_v2.md). v1 `fbe_top` is unchanged; v2 is a new top with the same AXI4-Stream /
AXI4-Lite ports and a parameter `NLEV` (2 or 3). Each output record is {level, x, y, score, valid, bin, 256-bit
descriptor}, followed at frame end by one footer per level.

**Architecture.**
- **Pyramid.** Level 0 is the input frame. `fbe_pyrdown` runs the 5×5 `[1 4 6 4 1]²` kernel on the level-l pin stream: a 4-line buffer, separable full-precision sums and one rounding. The REFLECT_101 border taps are selected from pin coordinates. `fbe_lvl_raster` buffers the level-(l+1) pixels in a 1024-entry FIFO and rebuilds a padded raster, so the next level sees exactly the v1 pin-bus contract.
- **One back end per level** (`fbe_v2_level`, sized `MAX_W >> l`): v1 `fbe_fast_nms` plus `fbe_orb_desc`. `fbe_orb_desc` admits keypoints exactly like v1 (MAX_KP, keypoint FIFO, PATCH-31 timing). At a keypoint's capture pin it stalls its level for 36 cycles while it reads 35 raw columns from a 35-line buffer. The rest runs in the background while the stream continues:
  - `fbe_orb_colproc`: moments m10/m01 over the ORB radius-15 disk, plus the 5×5 binomial-smoothed 31×31 patch;
  - `fbe_orb_bin`: the 32-bin angle from integer compares against 3 Q16 tan constants (one multiplier, no atan);
  - `fbe_orb_steer`: the 256 comparisons, with rotated pair coordinates from a per-bin schedule ROM (bins 16–31 reuse bins 0–15 mirrored by 180°).
- **Coupling.** Levels interact only through registered stall signals in the pin domain, so a stall changes throughput, never a result. A round-robin arbiter merges the records of all levels into one output FIFO.

**Verification (0 mismatches everywhere).**
| check | numbers (`build/reports/`) |
|---|---|
| v2 goldens vs OpenCV | `pyr_down` == `cv2.pyrDown`: 668 cases. FAST on golden levels == cv2 FAST on `cv2.pyrDown`: 966 cases, 557,025 keypoints (`golden_v2.json`) |
| integer angle bin (no atan) | equals the floor(atan2) bin on 299,998 of 300,000 random moment pairs; the 2 others lie at a bin edge, where the Q16 tan constants decide. Against cv2.ORB angles: 99.97 % same bin, 100 % within ±1 bin (14,567 keypoints). It is an integer rule, **not** a bit-exact atan2 |
| pyramid RTL unit | 834 frame runs = 417 frames × 2 builds (32-entry FIFO; 5-entry stress FIFO with 3 cycles of stall lag), 35 aborted per build; 1,116,714 level-1 + 281,273 level-2 pixels == `cv2.pyrDown`; the negative build trips the overflow assertion (`pyr_unit.json`) |
| orientation + steered BRIEF unit | 195 frames, 199,597 records, 159,165 valid descriptors; bins, descriptors and counters == golden; 33,067 directed bin vectors (`orb_unit.json`) |
| system parity | 310 frames (t ∈ {5,10,20,40,80} × NMS on/off, 7×7..480×640): every level == cv2 FAST on the `cv2.pyrDown` image; all records and footers == `golden_frame_v2`; records per level 284,621 / 84,157 / 22,499 (`v2_parity.json`) |
| rotation | 144 frames (6 images × 24 angles), all 32 bins hit on every level; RTL bin vs cv2.ORB on 87,421 co-located keypoints: 99.97 % same, 100 % within ±1 (`v2_rotation.json`) |
| drops | 72 frames, 57 with drops, 820,882 drops including 70,961 natural FIFO overflows at limit 1024; per-level counters == golden (`v2_drops.json`). Most of the drops come from one 1280×1024 frame that saturates the 18-bit `drop_fifo` footer field at 262,143 |
| stalls / errors / tiny | 192 frames (4 seeds × 6 in/out stall probabilities); 624 frames of error injection, including 48 mid-frame resets and 192 resync frames bit-exact; 412 tiny/boundary frames (all 7..20 squared, 1280×16, 16×1024, 1280×1024, NLEV=2 build) |
| coverage | line+branch 97.39 % of the `fbe_top_v2` hierarchy (1,007 / 1,034 points) (`v2_coverage.json`) |
| adversarial review | no functional RTL bug found. Extra ad-hoc checks: Yosys netlist vs RTL in lock-step for `fbe_orb_steer` / `fbe_orb_bin`, heavy stall stress, footer saturation. Its findings on tests and docs are in [docs/bug_log.md](docs/bug_log.md) |

**ECP5-85F P&R** (`syn/synth_v2.sh`, nextpnr `--freq 75` without `--timing-allow-fail`, one seed per run, `synth_v2.md`):
| build | LUT4 | FF | DP16KD | MULT18X18D | TRELLIS_COMB | Fmax -6 | Fmax -8 |
|---|---:|---:|---:|---:|---:|---:|---:|
| NLEV=2 | 17,376 | 25,299 | 95 | 4 | 53 % | 75.60 PASS (seed 1) | 104.77 PASS (seed 1) |
| NLEV=3 | 27,517 | 37,058 | 123 | 6 | 81 % | 76.03 PASS (seed 3) | 90.83 PASS (seed 1) |

At -6 both builds pass with about 1 % of margin, so treat -6 as marginal; NLEV=3 at -6 uses a chosen seed (in the
v2.0 run seed 3 gave 75.51 MHz while seeds 1, 2 and 4 missed 75 MHz). At -8 both have clear margin. The first full netlists reached
46.7 / 57.4 MHz at -6; 11 timing fixes are listed in [docs/design-decisions.md](docs/design-decisions.md) §11.

**Throughput.** The orientation/steered-BRIEF engine is the bottleneck. It is busy about 114 cycles per valid keypoint
(mean 114.18, max 115). In the unit test the level's pin bus stalled 101.9 cycles per valid keypoint on average; 36
cycles is only the floor, reached when the engine is idle. On the 640×480 parity frames the whole design needs
1.00 / 2.65 / 11.55 cycles per level-0 pin (min / median / max; the max is t=5 with NMS off). At 75 MHz that is
about 6.5 to 75 M pins/s, depending on keypoint density.

**Evaluation** (`build/reports/eval_v2.md`, v2 features from the RTL, 10 bundled images, 340 synthetic pairs, FAST t=20,
ratio test 0.8). Each cell is matching precision, with correct matches per pair in brackets:

| condition | v1 | v2 | ORB 3 levels ×2 | ORB 8 levels ×1.2 |
|---|---:|---:|---:|---:|
| rotation 30° | 0.080 (2) | 0.965 (640) | 0.960 (645) | 0.970 (1,308) |
| rotation 90° | 0.000 (0) | 0.987 (902) | 0.988 (850) | 0.991 (1,696) |
| scale 0.5 | 0.239 (9) | 0.861 (236) | 0.917 (280) | 0.862 (377) |
| scale 2.0 | 0.260 (5) | 0.930 (163) | 0.925 (154) | 0.928 (239) |
| scale 0.63 (between octaves) | 0.545 (38) | 0.577 (62) | 0.596 (52) | 0.904 (544) |
| scale 1.59 (between octaves) | 0.600 (29) | 0.731 (58) | 0.672 (47) | 0.928 (411) |
| scale 0.79 (no rotation) | 0.910 (306) | 0.781 (173) | 0.784 (141) | 0.954 (1,048) |
| all 340 pairs | 0.831 (127) | 0.962 (614) | 0.960 (609) | 0.972 (1,287) |

![v2 rotation](docs/img/v2_rotation.png)
![v2 scale](docs/img/v2_scale.png)

- **Rotation is fixed.** v1 collapses beyond about 15°; v2 keeps 0.957–0.993 precision at every angle. Over the full rotation sweep its precision is 0.970, close to cv2 ORB (0.966 / 0.975).
- **Whole octaves work, between-octave scales do not.** At 0.5× and 2× the pyramid does its job. At 0.63× and 1.59×, ORB 8×1.2 is far better, because a ×1.2 pyramid always has a level within about 10 % of the true scale. ORB 3×2 has the same holes, so the cause is the level spacing, not the implementation.
- **ORB 8×1.2 finds about 2× more correct matches** (1,287 vs 614 per pair overall), and its recall under rotation is higher than v2's. The main identified cause is steering by the bin centre (up to ±5.6° error, and bin flips near edges). A level-0 side experiment that steered with the float angle raised recall from 0.685 to 0.740.
- **Steering costs something when nothing rotates.** At 0.79× scale, un-steered v1 beats v2 (precision 0.910 vs 0.781). With mild perspective, v1 recall is 0.751 against v2's 0.541. A wrong bin rotates the whole pattern. An upright mode (bin forced to 0) would recover v1 behaviour; it is not implemented.

![v2 tracking](docs/img/v2_tracking.gif)

*Camera rotating 0–180° while zooming 1 → 1.6 → 1; every frame matched to frame 0; v2 top, v1 bottom; blue = correct,
orange = wrong. Drawn from golden-model features, which the RTL matches bit-exactly in the gates.*

## v3.0: feature matching (`fbe_top_v3`, `fbe_bfm`)
Contract: [docs/spec_v3.md](docs/spec_v3.md). v1 and v2 RTL are unchanged; `fbe_top_v3` instantiates `fbe_top_v2` as
is and keeps its ports (8-bit AXIS video in, 64-bit AXIS out, AXI4-Lite, `irq_frame_done`).

![v3 architecture](docs/img/v3_arch.png)

**What it computes.** Descriptors are 256 bits; d(i, j) = popcount(Q_i xor T_j). Three modes, all defined by what
`cv2.BFMatcher(NORM_HAMMING)` returns (measured on opencv-python-headless 5.1.0):
- **match:** for each query i, the train j with the smallest distance; ties go to the smallest j.
- **knn2:** the two smallest (d, j) pairs in lexicographic order (a stable sort).
- **crossCheck:** keep i only if its best train j also has i as *its* best query (ties: smallest i).
- **ratio test** (optional, any mode): pass iff a second neighbour exists and `den*d1 < num*d2` (8-bit num/den,
  default 4/5), the integer form of the usual `m[0].distance < r*m[1].distance`.

**Architecture.**
- **Sequence mode.** `fbe_v3_adapter` takes the descriptor words of every *valid* v2 record and feeds them to both
  matcher inputs in lockstep. Frame k is the query set against frame k-1's train bank, and is written at the same time
  into the other bank as the train set for frame k+1 (two ping-pong banks). Index i (query) and j (train) are the rank
  of a valid record in that frame's v2 stream, so the host maps them back to (level, x, y).
- **`fbe_bfm` datapath.** P lanes (`LANES`), train j stored in lane j % P. Each clock it compares one query with P
  train descriptors: XOR, a 4-stage popcount adder tree, then a registered top-2 tree with strict `<` in which the
  lower index wins ties. A query takes max(4, ceil(M/P)) clocks, and queries run back to back.
- **Single-pass crossCheck.** While queries stream, a per-train table bq[j] = (best distance, query index) is updated
  with strict `<`. Forward results are buffered and replayed after the last query; a record is kept iff
  bq[f(i)].idx == i. No second pass over the descriptors and no N × M matrix
  ([design-decisions §14](docs/design-decisions.md)).
- **Output per frame (one TLAST).** The v2 beats unchanged (TLAST cleared), then the match records (tag 3:
  i, j1, d1, j2, d2, valid2, pass) and the matcher footer (tag F: mode, counts, overflow flags, cycles) with TLAST.
  Matches wait in a 1024 × 65 match FIFO while the v2 frame is forwarded, which makes the top deadlock-free.
- **Registers** at 0x80–0x9C (0x00–0x7F stay the v2 map): MCTRL (mode, ratio enable, RESTART, ABORT_FLUSH), RATIO,
  MINFO, last matcher footer, frame counter, status. The configuration is captured per frame at its SOF.
- **Builds.** The integrated top uses **P = 4**. P = 16 needs 128 DP16KD for the train store alone and does not fit
  next to v2 (95 DP16KD at NLEV=2, 208 on the device). P = 8 fits (174 DP16KD) but reached only 54.81–68.93 MHz at -6.
  The P = 16 numbers below come from the standalone `fbe_bfm` build.

![v3 matches](docs/img/v3_matches.png)

*`fbe_top_v3` RTL (Verilator) in crossCheck mode on one end-to-end frame pair: frame 0 is the train set, frame 1
the query set. Green = correct under the known homography (< 3 px), red = wrong.*

**Gates** (`build/reports/`, 0 mismatches everywhere):
| gate | what was checked | result |
|---|---|---|
| G1 golden vs `cv2.BFMatcher` | `model/bfm_golden.py` on 1,240 cases: 1,200 random (uniform, low-entropy, small pool, duplicates; heavy ties; N or M = 1; up to N = 1,097, M = 1,099) and 40 real pairs (v2 golden and cv2.ORB descriptors); match, knn2, crossCheck, decoded record stream | **0 mismatches**; 68,068 tied-best results. Integer ratio form vs the float form: all 66,049 (d1, d2) pairs × 8 ratios, 0 mismatches (`bfm_golden.json`) |
| G2 RTL `fbe_bfm` vs golden | Verilator, 1,467 cases at P = 1 / 4 / 16 (357 / 415 / 695), N up to 1,024, M up to 1,100, 5 back-pressure profiles, overflow, reset, manual swaps, crossCheck hazard sweep M = 1..2·P·depth; 1,431 cases also decoded and compared directly with `cv2.BFMatcher` | **0 mismatches**, 0 vs cv2; 15.98 pairs per clock at P = 16 (`bfm_unit.json`) |
| G3 formal (SymbiYosys) | 2 unbounded lemmas (top-2 merge = lexicographic top-2; bq update = argmin with smallest-index ties) + 11 end-to-end BMC miters of the real `fbe_bfm` against the two-pass crossCheck definition (P = 1 / 2 / 4, N ≤ 3, M ≤ 6, 2–3 free bits per descriptor so ties dominate; all modes, symbolic ratio, overflow, stalls) | **13 / 13 PASS**; 3 mutants (`<` → `<=` at each tie point) all caught (`bfm_formal.json`). Re-run on the current `fbe_bfm` (after timing fix 37767ab): 13 / 13 PASS; the summary gate fails unless the proved copy equals `rtl/` (bug log #29) |
| G4 end-to-end `fbe_top_v3` | e2e: 245 frames, 84,116 match records; stalls: 192 frames (4 seeds × 6 in/out stall settings); errors: 750 frames (11 injection types, mid-frame resets, 234 resync frames); capacity: 24 frames, 13 of them over 1,024 valid descriptors (max 2,829) | **0 mismatches** vs `golden_frame_v3` and vs `cv2.BFMatcher` on the RTL descriptors (`v3_*.json`) |
| G5 ECP5-85F P&R, 3 seeds | standalone `fbe_bfm` P = 16; integrated `fbe_top_v3` P = 4; nextpnr without `--timing-allow-fail` | all 12 gated runs rc 0; **`fbe_top_v3` at -6 is gated at a declared 50 MHz**, see below (`synth_v3.md`) |

**P&R** (`syn/synth_v3.sh`, Yosys 0.33 + nextpnr-ecp5 0.6, LFE5U-85F, seeds 1 / 2 / 3, `synth_v3.md`):
| build | LUT4 | FF | DP16KD | TRELLIS_COMB | target | Fmax -6 (seeds 1/2/3) | Fmax -8 (seeds 1/2/3) |
|---|---:|---:|---:|---:|---|---|---|
| `fbe_bfm` P = 16 (standalone) | 21,437 | 13,709 | 131 | 33.6 % | 75 MHz | **86.38 / 91.10 / 86.69** | 112.61 / 114.90 / 117.43 |
| `fbe_top_v3` P = 4 (NLEV=2) | 26,059 | 32,169 | 138 | 65.4 % | 75 MHz at -8, **50 MHz at -6** | 56.66 / 74.37 / 52.80 | **79.05 / 96.91 / 75.87** |

The integrated top **misses 75 MHz at -6 on all three seeds** (52.80–74.37 MHz). Its critical paths are
routing-dominated (10–17 ns of routing over 2–4 LUT levels) and land in a different module on each seed (the v2
output arbiter, the matcher's issue/credit logic, the adapter FIFO). After 75 MHz failed, the -6 runs were re-gated
at a declared 50 MHz, still without `--timing-allow-fail`. The margin over 50 MHz is thin on the worst seed: 52.80 MHz
on seed 3, about 5.6 %. At -8 it closes 75 MHz on all three seeds. The v3 timing fixes and this
deviation are in [docs/bug_log.md](docs/bug_log.md) #21–#25 and [docs/design-decisions.md](docs/design-decisions.md) §13.

**Throughput.** Matcher cycles per query set = N × max(4, ceil(M/P)) + 15 + log2(P), plus N + 6 for the crossCheck
replay. This formula reproduces the `tb/bfm_unit` measurements exactly. At N = M = 500 descriptors:
| build | clock | pairs/s | frame pairs/s, match / crossCheck |
|---|---:|---:|---|
| `fbe_bfm` P = 16 | 75 MHz | 1.20 G | 4,681.9 / 4,538.6 |
| `fbe_top_v3` P = 4, -8 | 75 MHz | 0.30 G | 1,199.7 / 1,190.0 |
| `fbe_top_v3` P = 4, -6 | 50 MHz | 0.20 G | 799.8 / 793.4 |

End to end at 640×480, the v2 front end is the limit, not the matcher: about 366 k cycles per frame back to back
(4 frames, 361,101–366,095 cycles). That is about 205 frames/s at 75 MHz, which only the -8 build reaches; the -6
build at its gated 50 MHz gives about 137 frames/s. Those frames had 1,168–1,273 valid descriptors, more than
MAX_Q = 1,024, so their sets overflowed and only the first 1,024 were matched.

**Correct-match rate** under the known homography (G4 e2e, 320×240 synthetic rotation / scale / homography sequences,
error < 3 px, RTL records):
| mode | correct / records | rate |
|---|---:|---:|
| match (and knn2 best) | 14,516 / 19,832 | 0.732 |
| crossCheck | 16,540 / 17,478 | 0.946 |
| knn2 + ratio 0.8 | 13,138 / 13,870 | 0.947 |
| crossCheck + ratio 0.8 | 12,762 / 13,104 | 0.974 |

**Run it.**
```bash
make bfm_golden   # G1: golden vs cv2.BFMatcher (53 s)
make bfm_unit     # G2: fbe_bfm RTL vs golden, P = 1/4/16 (Verilator)
make formal_bfm   # G3: 13 sby tasks (~45 min with JOBS=3)
make system_v3    # G4: fbe_top_v3 e2e / stalls / errors / capacity
make synth_v3     # G5: fbe_top_v3 and fbe_bfm P=16, -6/-8 x seeds 1..3 (hours of P&R)
make v3           # engine only: bfm_golden + bfm_unit + bfm_synth + formal_bfm
```
`make all` runs all of these. Like `synth_v2`, `synth_v3` never stops `make`; `scripts/summary.py` gates every run's
nextpnr return code. Design notes: [docs/design-decisions.md](docs/design-decisions.md) §13–16.

**v3.0 status.** G1–G7 pass. G6 + G7: a clean-room `make all` on a fresh export of the tree (rc 0, 161 min) ends
with `summary.py` 58 / 58 PASS, including every v1/v2 gate and the report-freshness check. The v2 NLEV=2 build reached
75.60 MHz at -6 (0.8 % margin; 80.15 MHz in the v2.0 run), so v2 -6 timing is marginal.

## What makes it different
> **Versus my other repos.** Sobel HLS and the rtl-portfolio 3×3 filter are windowed filters checked against their own
> models; pcb-aoi is a classical CV pipeline in software. This repo adds three things:
> 1. **An external oracle as the spec.** Every keypoint is checked against OpenCV itself, not only my own golden, and the golden itself is checked against OpenCV first. That keeps the RTL and the golden from being wrong in the same way.
> 2. **Data-dependent, variable-rate output.** Keypoint bursts, a keypoint→descriptor FIFO bridging 10 (P25) / 13 (P31) rows of lag, deterministic and specified drop accounting that the golden reproduces exactly, and back-pressure from a 5-beats-per-keypoint output.
> 3. **A formal equivalence proof** of the optimized datapath against a naive reference, plus a mutation-tested regression and an independent adversarial review (see [docs/bug_log.md](docs/bug_log.md)).
>
> Versus existing FPGA FAST cores (e.g. Vitis Vision `xf::cv::fast`, ORB_FPGA): I did not run those. The claim here is
> not "first FAST on FPGA" but "provably identical to OpenCV's keypoints, with descriptors and matching verified end to end".

## Architecture (v1)
![architecture](docs/img/architecture.png)

- **Ingress** checks the AXI4-Stream video protocol: `tuser[0]`=SOF, `tlast`=EOL, 8-bit gray. It also builds a *padded raster* (W+16)×(H+1) and drives one strobe, `adv`. Every datapath register advances only on `adv`, so results depend only on pixel position, never on AXI stalls.
- **FAST-9/16**: 6 line buffers + 7×7 window. Arc minima come from a sliding-window decomposition and feed max trees, in 5 pipeline stages. **NMS**: 2 score line buffers and a strict 3×3 compare. **LAT = 7 pins**.
- **Admission**: MAX_KP limit, then a 1024-deep keypoint FIFO. The FIFO holds each keypoint until the BRIEF window centre reaches it. A keypoint that arrives at a full FIFO is dropped and counted; the golden reproduces the drop count exactly.
- **BRIEF-256**: exact 5×5 binomial smoothing (`(Σ+128)>>8`), (PATCH−1) smoothed line buffers, and 256 comparators per clock from a committed Gaussian pair table. PATCH is 25 or 31.
- **Output**: AXI4-Stream, 64-bit beats.
  - Header `{x[10:0], y[10:0], score[7:0], desc_valid}`.
  - 4 descriptor words (when descriptors are enabled).
  - A per-frame footer with emitted/drop counters and TLAST.
  - Output back-pressure stalls the input; no data is lost.
- **AXI4-Lite**: threshold, NMS on/off, DESC_EN, W/H up to 1280×1024, MAX_KP, FIFO limit, counters, sticky W1C error bits.

The full contract is in [docs/spec.md](docs/spec.md); trade-offs are in [docs/design-decisions.md](docs/design-decisions.md).

## How it is verified (v1; v2 follows the same pattern)
```
OpenCV 5.1.0 (oracle) ──┬── model/fast_golden.py  (FAST+NMS, == cv2 on 7.9 M keypoints)
cv2.filter2D ───────────┼── model/brief_golden.py (smoothing == cv2; BRIEF == scalar re-implementation)
cycle-level re-sim ─────┼── model/fbe_golden.py   (full output stream; drop model == per-pin FIFO simulation)
                        │
 unit:  tb/fast_unit (Verilator, 5,440 frame-runs, 370 k kps)  tb/brief_unit (every valid centre)
 system: tb/sys/regress.py — parity · descriptors · drops · stalls · errors · reset · tiny · coverage
 DV:    tb/cocotb (Icarus) registers, ingress errors, W1C priority
 formal: formal/ score-tree miter (8 chained lemmas, abc pdr / bmc3)

 v2:    model/check_v2_golden.py (pyrDown, FAST-on-pyramid vs cv2) · tb/pyr_unit · tb/orb_unit
        tb/sys_v2/regress_v2.py — parity · rotation · drops · stalls · errors · tiny · coverage

 v3:    model/check_bfm_golden.py (bfm_golden == cv2.BFMatcher) · tb/bfm_unit · formal/run_formal_bfm.sh
        tb/sys_v3/regress_v3.py — e2e (records == golden == cv2.BFMatcher) · stalls · errors · capacity
```
Each gate prints PASS/FAIL and writes `build/reports/<gate>.json`. `scripts/summary.py` fails if any report is missing,
failing, or older than the sources.

![parity](docs/img/parity.png)

## v1 feature quality vs ORB (synthetic homographies, 10 bundled images)
Ratio-test matching precision (fraction of matches within 3 px of ground truth), from `build/reports/quality.md`:

| transform | this engine P25 | this engine P31 | ORB 8-level | ORB 1-level |
|---|---:|---:|---:|---:|
| rotation 5° | 0.966 | 0.969 | 0.967 | 0.968 |
| rotation 15° | 0.869 | 0.880 | 0.960 | 0.969 |
| rotation 30° | **0.055** | 0.065 | 0.959 | 0.971 |
| scale 0.7 | 0.702 | 0.740 | 0.955 | 0.430 |
| scale 1.3 | 0.904 | 0.904 | 0.896 | 0.658 |
| perspective | 0.960 | 0.966 | 0.958 | 0.959 |
| brightness | 0.982 | 0.985 | 0.990 | 0.989 |
| noise σ=8 | 0.983 | 0.988 | 0.988 | 0.987 |

Without orientation, BRIEF collapses at large rotations; that is the expected cost of skipping oriented FAST/steered
BRIEF, which were out of v1's scope (v2 adds them, see above). For small motion (the frame-to-frame tracking case) it matches ORB, and with no pyramid
it still beats single-level ORB under scale change.

## Run it
```bash
make deps       # apt/pip tools + SymbiYosys (yosys-0.33 tag) into ~/.local
make all        # v1 + v2 + v3: golden checks (incl. v2 goldens vs cv2), unit (incl. pyramid and orb), system,
                # system_v2, cocotb, formal, synth, synth_v2 (≈2 h of P&R), quality, eval_v2,
                # v3 (bfm_golden, bfm_unit, bfm_synth, formal_bfm), system_v3, synth_v3, figures, summary
make system     # only the v1 system gates (~1.5 min on 4 vCPU)
make system_v2  # only the v2 system gates (423 s on one core in the last run)
make v2         # system_v2 + synth_v2 + eval_v2
make system_v3  # only the v3 system gates (G4)
```
The v3 targets are listed in the [v3.0 section](#v30-feature-matching-fbe_top_v3-fbe_bfm).
`synth_v2` never stops `make`: `scripts/summary.py` gates each build's and speed grade's nextpnr return code. `eval_v2`
runs `scripts/eval_v2.py --source rtl`, so the v2 evaluation uses RTL features.
Toolchain: Verilator 5.020, Icarus 12, Yosys 0.33, nextpnr-ecp5 0.6, OpenCV `opencv-python-headless==5.1.0.95` (pinned), cocotb 2.1.0.
Data: scikit-image / sklearn bundled images and procedural images only, no downloads.

**Vivado (xc7z020, 150 MHz OOC):** scripts in [vivado/](vivado/). **NOT RUN — they must be executed on the Vivado host
(Vivado 2024.1); no Vivado results are claimed.**

## Honest limitations
- **Timing:** every v1/v2 gated Fmax comes from one nextpnr seed (seed 1, except v2 NLEV=3 at -6; the v3 builds are gated on seeds 1–3); the v1 full builds have about 5 MHz (P25) and 12 MHz (P31) of margin over 75 MHz at -6. Both v2 builds only just close at -6: NLEV=2 75.60 MHz, NLEV=3 76.03 MHz with the chosen nextpnr seed 3 (in the v2.0 run seed 3 gave 75.51 MHz and seeds 1/2/4 failed with 74.96/74.92/74.65 MHz). A small RTL or tool change can push them back under 75 MHz. At -8, NLEV=2 has about 30 MHz and NLEV=3 about 16 MHz of margin.
- **No real hardware:** simulation and P&R only. No board run, no DVI overlay.
- **v1 has no rotation or scale invariance.** v2 adds both, with the limits measured above: a factor-2 pyramid has holes between octaves, 32-bin steering loses recall against cv2 ORB, and there is no upright mode.
- **v2 throughput depends on keypoint density:** about 114 engine cycles per valid keypoint; 1.00 to 11.55 cycles per level-0 pin on the 640×480 parity frames.
- **NMS-off score:** with NMS off the RTL reports the true FAST score, while cv2 reports `response = 0`. Parity in that mode compares (x, y) against cv2 and the score against the golden.
- **Hamming check:** the `cv2.BFMatcher` check proves the distances; it cannot detect a bit permutation applied to every descriptor alike. The bit layout is proven by the direct word compare against the golden.
- **Matcher integration:** the v1 stretch matcher is standalone and is not inside `fbe_top`. v3's `fbe_bfm` is integrated in `fbe_top_v3`, but only with P = 4: P = 16 does not fit next to v2, and the P = 16 throughput is from the standalone engine.
- **v3 timing at -6:** `fbe_top_v3` misses 75 MHz at speed -6 on all three seeds (52.80 / 56.66 / 74.37 MHz) and is gated at a declared 50 MHz there, chosen after 75 MHz failed (worst-seed margin about 5.6 %); 75 MHz needs a -8 part (75.87–96.91 MHz).
- **v3 capacity:** at most 1,024 train and 1,024 query descriptors per frame; the rest are counted in the footer (`t_ovf` / `q_ovf`) and not matched. Matching is frame to frame only (no map, no geometric verification).
- **v2 timing at -6 is marginal:** the v2 NLEV=2 build reached 75.60 MHz at -6 in the v3.0 clean-room run (0.8 % margin; 80.15 MHz in the v2.0 run). The same source gives different results from run to run, because the netlist changes slightly when other RTL files are added.
- **Untested saturation (v1):** v1's 20-bit footer counters' saturation is not exercised; it would need more than 1 M corners in a single frame. v2's 18-bit `drop_fifo` footer field is checked at saturation by one 1280×1024 frame in the v2 drops gate.
- **Synthetic quality data:** the quality numbers come from synthetic warps of bundled images, not from EuRoC/TUM.

## Acknowledgements and references
- E. Rosten, T. Drummond, *Machine learning for high-speed corner detection*, ECCV 2006 (FAST).
- M. Calonder et al., *BRIEF: Binary Robust Independent Elementary Features*, ECCV 2010.
- E. Rublee et al., *ORB: an efficient alternative to SIFT or SURF*, ICCV 2011.
- OpenCV `modules/features2d/src/fast.cpp` defined the exact FAST semantics; OpenCV is used only as a test oracle.
- YosysHQ SymbiYosys, Yosys, nextpnr and Project Trellis; Verilator; Icarus Verilog; cocotb.
