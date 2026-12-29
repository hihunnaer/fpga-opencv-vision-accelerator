# haar-exact

**A streaming Viola-Jones face detector for FPGA whose window classifier accepts exactly the
windows that OpenCV's `cv2.CascadeClassifier` accepts with the stock
`haarcascade_frontalface_default.xml`. Both the raw window list and the grouped boxes equal
`detectMultiScale` bit for bit, in the same order.**

[繁體中文說明 → README.zh-TW.md](README.zh-TW.md)

**Status in one paragraph.** Everything below was measured in simulation and with the
open-source ECP5 tool flow. The design has **not been run on a physical FPGA board**. The Vivado
scripts have **not been run**. At 50 MHz the FPGA design is **slower than OpenCV on one CPU
core** (about 94 ms vs 27–33 ms per 320x240 frame). The fastest simulated configuration
(4 engines × 2 band copies) **does not route on the LFE5U-85F**. The point of the project is
window-level exactness against OpenCV, not speed.

`make figures` renders a pipeline figure (`docs/img/pipeline.png`) from a real RTL simulation:
the input frame, 8 of the 25 INTER_LINEAR_EXACT pyramid levels the hardware builds from the
original frame, the raw windows the engines accepted, and the grouped boxes from the driver
drawn over OpenCV's. The figure is not committed because its synthetic scene contains faces
from scikit-image's `lfw_subset`, which has no explicit license (see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)). The committed demo GIF
(`docs/img/demo.gif`, public-domain/CC0 images) shows the same kind of check.

## Results

| Gate | What | Result |
|---|---|---|
| **G1** golden vs OpenCV 4.14.0.94 | resize: 600 images × all scales (661M px) · raw windows: 644 frames (320x240, 640x480, stress) · groupRectangles: 3,587 cases · end-to-end: 2,300 cases · accept-all grid: 301 cases / 8.99M windows · designed variance windows · **3.58 billion stump decisions** read back from OpenCV | **0 mismatches** everywhere ([report](docs/results/g1_summary.md)) |
| **G2** RTL end-to-end | **302 frames** in 13 runs (seeds) on 3 engine configurations: photos, scenes, flat/noise/low-contrast, 10 at 640x480, scaleFactor/min/max/stage-limit variants, back-to-back streams with reconfiguration between frames; random TVALID and TREADY (5–100 %) | RTL + driver == golden == `detectMultiScale` (12,008 raw windows, 634 final boxes, incl. order; stage-limited frames against OpenCV running the truncated cascade); statistics counters equal: **0 mismatches**, 0 AXI-Stream violations |
| **G3** stress | black/white/flat, checkerboards (8 periods), noise, many faces, a 24x24 frame with exactly one window that is a face, 25x24 / 24x25 / 23x40 frames, output almost always stalled (5 % TREADY), protocol errors and SOF restarts | 0 mismatches |
| **G4** performance (320x240, gate config NENG=2/NCOPY=2) | 4.72M cycles/frame mean over 30 natural frames → **10.6 fps mean at 50 MHz**; worst natural frame 5.3 fps; worst stress frame (many faces) **3.6 fps**. 4x2 config (simulation only): 18.4 fps | FPGA (simulated cycles at 50 MHz): 94.3 ms/frame mean. OpenCV on the 4-core build machine's CPU: 26.7 ms median / 32.7 ms mean (1 thread), 9.3 ms median (4 threads). **The FPGA design is slower** ([perf](docs/results/perf.md)) |
| **G5** formal (SymbiYosys, yosys-0.33) | engine ROM/stage indices in range · output AXI4-Stream stability · window queue conservation / no double dispatch / kill safety | **3 unbounded proofs** (`abc pdr`) + 20 covers + vacuity checks |
| **G6** static | `verilator --lint-only -Wall` (6 parameter sets), Icarus elaboration, yosys `check`, no latches; line coverage | clean; **98.7 % line coverage** |
| **G7** ECP5 LFE5U-85F, nextpnr, 50 MHz gate, no `--timing-allow-fail` | NENG=2, NCOPY=2: 24.7k LUT4 (placed), 16.4k FF, 137/208 EBR, 27 MULT18 | **3/3 seeds PASS, Fmax 56.7 / 58.5 / 58.7 MHz** ([pnr](docs/results/pnr_e2c2.md)); NENG=4/NCOPY=1 also 3/3 (51.4–55.5 MHz) |
| **G8** clean room | release zip unpacked into a fresh `cleanroom/<timestamp>/` directory, `make all` from scratch (≈3 h on 4 cores) | every gate above regenerated and PASS ([summary](docs/results/summary.md)) |

## How this differs from existing work

| | typical FPGA/HLS Viola-Jones (surveyed in [docs/prior_art.md](docs/prior_art.md)) | **haar-exact** |
|---|---|---|
| cascade | OpenCV frontal-face, **re-quantized** (weights ×4096, leaves ×256, stage thresholds ×0.4 "empirically chosen") | stock XML values unchanged (ROM generated from the XML; license header kept) |
| variance normalisation | approximate sqrt (LUT), N=576 or 512, sometimes omitted | OpenCV's exact rule: 22x22 normrect, `nf > 23,425,600` gate (the exact rule is nf > 23,425,601; they are equivalent because nf = 23,425,601 cannot occur, since nf mod 4 is 0 or 3), `vnf = (float)(1/sqrt((double)nf))` reproduced with integer division + integer sqrt + 5-entry exception table (exhaustive over all 3.78e9 nf) |
| pyramid | nearest neighbour / integer steps | OpenCV INTER_LINEAR_EXACT, every scale from the original image, OpenCV's stripe row limit and stage-0 skip rule |
| evaluation | visual, face counts, fps | **window-level equality with `cv2.CascadeClassifier`** (external oracle) plus formal proofs |
| author's earlier projects | Sobel HLS (filter, HLS) · rtl-portfolio · pcb-aoi | this project adds an irregular-workload accelerator (early-exit cascade, speculative MIMD engines, reorder buffer) verified against an external oracle |

Commits of the surveyed repositories are pinned in `docs/prior_art.md` (e.g.
cornell-zhang/facedetect-fpga `515ddd9`, risto97/cascade_classifier `1a2f9d6`,
lulinchen/face_detect_open `0fedcc7`). We found no published FPGA Viola-Jones work that claims
window-level agreement with OpenCV; Brousseau & Rose (FPT 2012) run "OpenCV-compatible"
cascades but we could not verify what level of agreement they mean.

## Why the window decision must match OpenCV exactly

A detector that is "almost OpenCV" is not useful as a drop-in: the boxes it returns depend on
the windows that sit **right at a threshold**, and those are exactly the windows that the usual
approximations flip.

* **The approximations used by public implementations change the output a lot.** Same 600
  images, each variant changing exactly one thing in the bit-exact model
  ([docs/results/fixedpoint.md](docs/results/fixedpoint.md)):

  | variant (one change) | images whose final boxes differ from OpenCV | final boxes +added / −removed |
  |---|---|---|
  | Q12 weights/thresholds, Q8 leaves, `v·4096 < thr·isqrt(nf)` | **345 / 600** | +490 / −481 |
  | same with a 256-entry sqrt LUT | **408 / 600** | +620 / −615 |
  | only the leaves truncated to Q8 | 107 / 600 | +119 / −119 |
  | variance gate `nf > 0` (no std ≥ 10 rule) | 41 / 600 | +43 / −6 |
  | normalise over the whole 24x24 window (N=576) | 466 / 600 | +776 / −780 |
  | nearest-neighbour pyramid | 468 / 600 | +781 / −794 |
  | value in double, or `v < thr·sqrt(nf)` in double | 0 / 600 | 0 |
  | `<=` instead of `<` | 1 / 600 | +1 / −1 |

  So the common shortcuts (quantised cascade, approximate normalisation, nearest-neighbour
  pyramid) change the final detections on most images. The "mathematically equivalent"
  floating-point rewrites are invisible on natural images, but they are still not OpenCV:
  in the G1 adversarial probe (windows built to land on a threshold) they disagree on 20 of
  3.58e9 stump decisions, and `<=` disagrees on 53,693.
* **Stage sums sit near the threshold by design.** AdaBoost places each stage threshold so
  that nearly all faces just pass. A window that OpenCV puts one ulp below the threshold can
  land one ulp above it in another implementation.
* **One flipped window changes the final boxes.** groupRectangles keeps a cluster only if it has
  more than 3 neighbours, and averages the members. Adding or removing a single raw window can
  make a box appear or disappear, or move it by a pixel. The OpenCV rules that look cosmetic
  matter just as much. Clipping before grouping instead of after changes the final list on 42
  of 644 frames.
* Once the hardware is exact, OpenCV becomes a free, trusted **oracle**: every RTL change is
  checked against `detectMultiScale` on hundreds of frames, and a disagreement is a bug, not a
  "tolerance".

## Architecture

```
s_axis ─► frame buffer ─► PRODUCER (one scale at a time, from the ORIGINAL frame)
          (EBR, 1 frame)   resize 2 cyc/px ─► integral row mod 2^18 ─► band RAM (32 rows) ×(NENG·NCOPY)
                                           └► 22x22 box filter ─► nf gate ─► exact rsqrt (45 stages)
                                                                                  │
          window queue / reorder buffer (63) ◄────────────────────────────────────┘
          resolve skip rule ─ speculative dispatch ─ kill ─ in-order retire
                    │ start/kill                ▲ stage-0 / done reports
                    ▼                           │
          ENGINES × NENG  (ROM prefetch ─ 2·NCOPY corner reads/cycle ─ |v|·vnf ─ RNE ─ float compare ─ 48-bit stage sum)
                    │
          m_axis records (scale, x, y) + trailer ─► driver: float32 mapping ─ groupRectangles ─ clip
```

Details and trade-offs: [docs/design-decisions.md](docs/design-decisions.md). Code walkthrough
(Traditional Chinese): [docs/walkthrough.zh-TW.md](docs/walkthrough.zh-TW.md). Bugs found and
which check caught them: [docs/bug_log.md](docs/bug_log.md).

Interfaces: AXI4-Stream video in (8-bit gray, TUSER[0]=SOF, TLAST=EOL), AXI4-Stream detection
records out, AXI4-Lite CSR. Register map: `driver/haar_driver.py`.

**Configuration protocol (atomic).** The driver (1) waits until `CTRL[3]` (commit pending) reads
0, (2) writes the scale table and coefficient table into the bank that is *not* active
(`STATUS[3]`), (3) writes W, H, NSCALES, MAX_STAGES, and (4) writes CTRL with the bank bit and
`commit=1`. The next SOF loads the whole set at once, including an SOF that restarts a partial
frame. Frames never see a half-written configuration or a table bank being rewritten. Min size,
max size and scale factor are applied by the driver when it builds the per-scale table (scaled
size, step, stripe row limit, coefficient offsets); the registers only record them.
**Limits:** `CAPS` (0x2C) reports MAX_W/MAX_H/coefficient depth. The gate build has 320x240,
2×8192 coefficient entries and 64 scales: scaleFactor ≥ 1.1 at 320x240 fits; 1.05 needs 10,626
entries and is rejected by the driver. `NF_THR` is a debug register: any value other than the
default 23,425,600 breaks OpenCV equivalence (values below 2^24 are clamped to 2^24, because the
exact rsqrt needs nf > 2^24). Statistics: cycles, positions, variance passes, passes, kills,
skips, engine stalls, producer stalls, output stalls, sticky error flags (SOF inside a frame,
early/missing EOL, invalid committed configuration, data before SOF), and the per-stage exit
histogram.

## Performance (G4)

`docs/results/perf.md`: 30 natural frames at 320x240 (24 photos + flat/noise/low-contrast/scenes)
plus 6 stress frames (many faces, checkerboards, noise). Cycle counts come from the RTL itself, and
every frame is verified exact:

| NENG | NCOPY | cycles/frame mean (natural) | worst natural | worst incl. stress | fps @50 MHz mean / worst natural / worst stress |
|---|---|---|---|---|---|
| 1 | 1 | 14.81M | 33.10M | 50.02M | 3.4 / 1.5 / 1.0 |
| 1 | 2 | 8.40M | 18.12M | 26.92M | 5.9 / 2.8 / 1.9 |
| **2** | **2** | **4.72M** | **9.46M** | **13.83M** | **10.6 / 5.3 / 3.6** |
| 4 | 1 | 4.41M | 8.92M | 13.08M | 11.3 / 5.6 / 3.8 |
| 4 | 2 | 2.72M | 5.07M | 7.23M | 18.4 / 9.9 / 6.9 (simulation only, does not route) |

The worst frames are tiled faces, blurred noise and checkerboards, where many windows pass many
stages. OpenCV 4.14 on the CPU of the 4-core build machine (a shared container; CPU model not
recorded), same frames, best of 5 runs per frame: 26.7 ms median / 32.7 ms mean / 90.2 ms max
single-threaded, 9.3 ms median with 4 threads. The gate configuration at 50 MHz needs 94.3 ms
per frame on average (4.72M cycles), 189 ms for the worst natural frame and 277 ms for the worst
stress frame. **The FPGA design is therefore about 3× slower than one CPU core** (2.9× mean vs
mean, 3.5× mean vs median) and about 10× slower than 4 CPU threads at 320x240. The FPGA
figures are cycle counts from RTL simulation, not measurements on a board. The point of the
project is exactness and the architecture, not raw speed (see limitations).

## FPGA implementation

LFE5U-85F (CABGA381), Yosys 0.33 `synth_ecp5` + nextpnr-ecp5 0.6, 50 MHz constraint, no
`--timing-allow-fail` (`make synth pnr`, reports `docs/results/synth.md`, `pnr_*.md`):

| config | LUT4 (yosys / placed) | FF | EBR | MULT18 | Fmax seeds 1/2/3 | fps @50 MHz mean / worst stress |
|---|---|---|---|---|---|---|
| **NENG=2, NCOPY=2 (gate config)** | 17,801 / 24,721 | 16,410 | 137 / 208 | 27 | **58.69 / 58.53 / 56.67 MHz** | 10.6 / 3.6 |
| NENG=4, NCOPY=1 | 22,456 / 30,382 | 20,211 | 137 / 208 | 35 | 55.48 / 53.02 / 51.42 MHz | 11.3 / 3.8 |
| NENG=4, NCOPY=2 | 23,758 / – | 20,484 | 181 / 208 | 39 | routing did not converge (congestion) | 18.4 / 6.9 (sim) |

EBR budget (gate config): frame buffer 38, coefficient tables (2 banks) 24, stump ROM 27,
band copies 4 × 11, line buffers ~4. The fps-versus-resources sweep is in
`docs/results/perf_fps_vs_resources.png`.

## Stretch results

* **Demo GIF** (`docs/img/demo.gif`): a programmatic scene sequence (faces moving and scaling,
  brightness ramp) through the RTL; 24/24 frames identical to OpenCV.
* **Other cascades, golden model only** (`docs/stretch_cascades.md`): `frontalface_alt`
  (20x20 stumps), `frontalface_alt2` (2-node trees; the tree semantics were determined by
  black-box experiments over 692M OpenCV decisions) and `haarcascade_eye` inside face crops.
  Raw windows and final boxes are identical to OpenCV on 200 / 200 / 61 inputs (0 mismatches).
  The RTL changes needed are written up there but not implemented.
* **ULX3S DVI demo build** (`board/ulx3s/`): image ROM → detector → overlay → 640x480 DVI.
  It uses 193/208 EBR, and all three clocks meet timing (50 MHz detector at 55.1 MHz). A
  full-chip Verilator simulation decodes the TMDS output into a 640x480 frame with 0 pixel
  mismatches against the expected screen. **The bitstream is built but NOT tested on hardware.**

## Reproduce

Toolchain used for every number in this README (other versions were not tested):

| tool | version |
|---|---|
| OS | Ubuntu 24.04 (x86-64), GNU Make 4.3, gcc 13.3 |
| Verilator | 5.020 |
| Icarus Verilog | 12.0 |
| Yosys | 0.33 |
| nextpnr-ecp5 / prjtrellis `ecppack` | 0.6 / 1.4 (only for `synth`, `pnr`, `ulx3s`) |
| SymbiYosys | built from the `yosys-0.33` tag (only for `formal`) |
| Python | 3.13 with **opencv-python-headless==4.14.0.94** (the reference; must be exactly this version), numpy 2.5, scikit-image 0.26, matplotlib 3.11, imageio 2.38, pillow, cocotb 2.1 |

```
python3 -m venv venv && venv/bin/pip install opencv-python-headless==4.14.0.94 \
    numpy scikit-image matplotlib imageio pillow cocotb==2.1.0
make all PYTHON=$PWD/venv/bin/python          # SBY=/path/to/sby if sby is not on PATH
```

`make all` runs: rom, hwmodel, vnf (exhaustive, ~3 min on 4 cores), lint, G1, sims, G2,
coverage + unit tests, formal, fixed-point baseline, C driver, synth, P&R (3 seeds), perf,
figures, report. It took about 3 hours on 4 cores; reports go to `build/reports/`. The reports
of the v1.0 clean-room run are committed in `docs/results/`.

Quicker subsets (minutes to tens of minutes instead of hours), e.g.:
```
make rom hwmodel lint unit cocotb PYTHON=$PWD/venv/bin/python
make g2quick PYTHON=$PWD/venv/bin/python      # builds the Verilator models, short RTL-vs-OpenCV run
```

## Honest limitations
* **No hardware test.** Nothing in this repository has run on a physical FPGA board. All
  results come from RTL simulation (Verilator/Icarus), formal tools, and synthesis / place and
  route reports. The ULX3S bitstream is built but was never loaded onto a board.
* **Speed:** at 50 MHz the gate configuration runs 10.6 fps mean on 320x240 (94.3 ms per
  frame; 3.6 fps on the worst stress frame). OpenCV on a single CPU core of the build machine
  needs 26.7 ms median / 32.7 ms mean per frame, so one CPU core is about 3× faster than this
  FPGA design (about 10× with 4 threads). More engines need more band-memory bandwidth (EBR)
  than the 85F has left.
* The frame buffer is on-chip EBR (one frame), so the input stream is back-pressured while a
  frame is processed. 640x480 is verified in RTL simulation but does not fit the 85F EBR
  budget (the frame buffer alone is 152 EBR); it would need external memory.
* OpenCV's multi-threaded output order is nondeterministic; equality is defined against
  `cv2.setNumThreads(1)` (the set is equal for any thread count).
* Only `haarcascade_frontalface_default.xml` (24x24 stumps) is supported in RTL; tree cascades
  (alt2) and LBP are not.
* The Vivado scripts in `vivado/` have **not been run** (no Vivado was available); there are no
  Vivado results.
* OpenCV 4.14.0.94 is the reference; other versions were not tested.
* Formal verification (G5) proves the window-queue properties for QD=8 / 2 engines and
  *assumes* the producer's credit contract (no push into a full queue). The credit logic itself is
  checked by a simulation assertion in every regression, not by a proof. There is no liveness
  proof (that every frame finishes); every simulated frame did finish.
* The fastest simulated configuration (4 engines, 2 band copies, 18 fps) **does not route** on
  the LFE5U-85F in v1.0 (routing congestion with 181/208 EBR used). Its 18.4 fps is a
  simulation-only number. The numbers in the results table are for the configuration that
  closes timing (2 engines, 2 band copies).

## Acknowledgements
Public implementations surveyed in `docs/prior_art.md` (cornell-zhang/facedetect-fpga and
Rosetta, risto97/cascade_classifier, lulinchen/face_detect_open, Irgens et al.). The cascade is
OpenCV's (Rainer Lienhart, Intel License Agreement); the ULX3S pin data is from the ULX3S project
(EMARD). See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). MIT license (`LICENSE`) for
everything else.
