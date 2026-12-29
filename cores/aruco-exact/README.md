# aruco-exact

**A streaming ArUco marker-detector front-end for FPGAs whose candidate quads are bit-identical to
OpenCV 5.1.0 — so RTL + a small CPU driver return exactly the same IDs, float32 corners and rejected
candidates as `cv2.aruco.ArucoDetector().detectMarkers()`.**

![demo](docs/img/demo.gif)
*24-frame moving-marker sequence through the Verilator RTL model (`make demo`): input · adaptive threshold ·
RTL candidate quads · driver result — every frame checked equal to `detectMarkers` (24/24).*

![pipeline](docs/img/pipeline.png)
*Simulated RTL output (Verilator): input → adaptive threshold → border-following contours → RTL candidate
quads (blue/orange/purple = window 3/13/23) → driver result (green), bit-identical to OpenCV.*

| Gate | What was compared | Result |
|------|-------------------|--------|
| G1 golden vs OpenCV | adaptiveThreshold 520 images / 25.7 M px · findContours 600 images / 111 k contours · TRUCO multi-strip 188 images × {2,3,4,8} strips · approxPolyDP 17–37 k calls · fp64 395 k ops · **520 full scenes vs detectMarkers** (1,363 IDs, 5,295 rejected) | **0 mismatch** |
| G2 RTL end-to-end | 120 frames 320×240 × 6 seeds, random back-pressure in and out, mid-frame CSR scribbles | **720/720 frames beat-exact, 720/720 RTL+driver == detectMarkers** (2,206 candidates, 326 IDs, 556 rejected per seed) |
| G3 stress | spiral, nested, comb, checkerboard (37,843 contours), all-black/white, 1×1 … 1×240, edge/occluded/touching markers, config changes, truncated frames, MAX_CONTOURS/MAX_PTS overflow build | **5 seeds × 37 frames beat-exact** (16 compared with detectMarkers, incl. non-default and extreme rates); overflow build (MAX_CONTOURS=200, MAX_PTS=512): flags + truncation exactly as specified |
| G5 formal (SymbiYosys) | ping-pong side safety, tracer address range, m_axis_cand AXI4-Stream stability | **3 proofs PASS** (abc pdr / smtbmc); 5 deliberately broken mutants all **FAIL** (properties are not vacuous) |
| G6 static | `verilator --lint-only -Wall`, `yosys check -assert`, no latches, line coverage | **0 warnings**, no latches, **97.1 %** of Verilator line-coverage points (1,047/1,078; per-window blocks merged over their 3 instances) |
| G7 ECP5-85F | Yosys 0.33 + nextpnr-ecp5, 3 seeds, no `--timing-allow-fail` at the 50 MHz gate | **PASS: 56.5 / 56.0 / 62.0 MHz** @50 · 27.5 k LUT4, 14.2 k FF, 98/208 EBR, 36/156 DSP (75 MHz target: not reached) |
| G8 clean room | v2 release tree unpacked into an empty directory, `make all` (every row above) | **PASS** (40 min 31 s, 4 cores; run before the `demo` target was added); this public tree `git clone`d into an empty directory: **PASS** (49 min 55 s, 4 shared cores), every report identical |
| Why exact? | typical "CCL + 4 extreme points" FPGA candidate generator, same driver, 200 scenes | misses 78 of OpenCV's 655 IDs, 15 extra, 3 wrong IDs, 378 corner mismatches |

## What it is

```
 s_axis_video 8b ──► ae_athresh ──► ae_fbuf ──► ae_tracer ×3 ──► ae_polyfit ×3 ──► ae_candmux ──► m_axis_cand
 (SOF=TUSER0,        3 windows      ping-pong    TRUCO border     approxPolyDP      192-bit beats,
  EOL=TLAST)         box mean,      2-bit state   following,      (exact doubles),  footer w/ TLAST
                     replicate      per pixel     1 word/clk      convex, corners
                     borders        6 banks/plane scan skipping
                                   AXI4-Lite CSR (ae_csr): config shadowed at SOF, status counters
 CPU driver (golden/aexact/driver.py): reverse order → perimeter sort → grouping → border test →
 depth tree → perspective sample + Otsu → dictionary match → (corners, ids, rejected)
```

* **Hardware does the pixel-heavy part** (every pixel, every contour point), the driver only sees
  tens of candidates per frame.
* Default build: 320×240 (`MAX_W/MAX_H` parameters; 640×480 needs ~3.7 Mbit of state, see
  docs/design-decisions.md §5), runtime W/H, three runtime windows (odd 3…23), runtime C, rates as IEEE doubles.
* AXI4-Stream video convention shared with my other projects: TUSER[0]=SOF on the first pixel,
  TLAST=EOL, raster order, TDATA LSB-aligned. Short frames are zero-padded and flagged (CSR 0x64).

## Results

| Metric (320×240, ECP5 LFE5U-85F, worst of 3 seeds = 56.0 MHz) | Value |
|---|---|
| input stage (3 windows, k ≤ 23) | 82,970 cycles/frame (= W·H + R·(W+H) + 10) |
| sustained frame period, median / p90 / max (G2 scenes) | 128,937 / 212,734 / 332,216 cycles |
| throughput, median / worst scene | **434 fps** / 168 fps |
| 640×480 (estimate, ×4 cycles; needs a larger FPGA for state memory) | ≈ 108 fps |
| SOF → footer latency, median | 345 k cycles (≈ 6.2 ms) |
| resources (Yosys `synth_ecp5`) | 27,524 LUT4 · 14,194 FF · 98 DP16KD · 36 MULT18X18D · 276 DPR16X4 |

![cycles](docs/img/cycles.png)

Throughput is data-dependent: the tracers skip background/foreground runs 8 pixels per clock but
walk every contour point (3 clocks per step), and Douglas–Peucker runs once per contour. Noisy
natural images with thousands of small contours set the worst case.

## Why the border following has to be exact

Suzuki–Abe/TRUCO border following is *stateful*: every trace marks pixels (`255 → 100/200` in OpenCV,
2-bit codes here), and those marks decide where later traces start and whether a hole contour is
started at all. A different start point produces the same closed curve but a rotated point
sequence; approxPolyDP starts its farthest-point search from point 0, so a rotated sequence can
yield different vertices — and a different start pixel or a missing mark changes the *order* of all
later contours. OpenCV's candidate order (reverse discovery, then a stable sort by perimeter) feeds
grouping ties, the closeContours fallback and the parent/child tree, so "almost the same contours"
is not "the same markers". Two facts only the source revealed:

1. aruco's `findContours(…, RETR_LIST, CHAIN_APPROX_NONE)` without hierarchy runs OpenCV 5's new
   parallel **TRUCO** tracer, not classic Suzuki–Abe. Its 4 pixel states fit exactly in 2 bits.
2. `minDistanceToBorder` is applied *after* grouping, to the group leader only — so the hardware
   flags `near_border` instead of filtering (a hardware filter would change the result).

## Different from my other work / common FPGA marker detectors

> * **vs my Sobel HLS / rtl-portfolio / pcb-aoi:** those are pixel→pixel filters with a line buffer.
>   Here the core is a *sequential, data-dependent* algorithm (border following with mutable per-pixel
>   state, a recursive Douglas–Peucker with an explicit stack, IEEE-double comparisons) made exact
>   against an external oracle, plus a CPU/FPGA split with a defined contract.
> * **vs published FPGA marker detectors:** single-scan run-length / CCL contour methods
>   (e.g. *Single-scan Run-length Algorithm for Real-time Fiducial Marker Detection Based on FPGA Devices*,
>   ICVIP 2022, doi:10.1145/3579109.3579129) or FAST + segmentation (*A Real-Time Marker-Based Visual
>   Sensor Based on a FPGA and a Soft Core Processor*, Sensors 16(12):2139, 2016) replace OpenCV's
>   candidate stage and therefore can only report detection *rates*; an HLS ArUco port (UnB 2022
>   undergraduate thesis) reported no speed-up over software. aruco-exact reproduces OpenCV's
>   candidate stage itself, so OpenCV is a usable bit-level oracle — the CCL baseline row above
>   shows what is lost otherwise. (No public Verilog ArUco implementation was found to cite a commit of.)

## Verification approach

* **Golden first, from the oracle's source:** OpenCV 5.1.0 (tag `5.1.0` on GitHub) was read, ported
  (golden/aexact), then checked black-box against the pip wheel (tests/g1_oracle.py).
* **Every RTL block vs its golden model** with Verilator C++ harnesses, random valid/ready, ≥5 seeds,
  mutation checks (deliberately broken RTL must fail).
* **System:** the RTL streams `m_axis_cand`; tests/sysvec.py checks every beat against the golden
  front-end *and* runs the driver on the RTL beats against `detectMarkers`.
* **Adversarial review** by an independent agent that only saw code + spec; findings and fixes in
  docs/bug_log.md (e.g. a vacuous formal property, an off-by-one in an early-exit proof, Makefile false passes).

## Reproduce

```
git clone <this repository> aruco-exact && cd aruco-exact
make all        # G1, unit, lint, G2/G3, coverage, formal, synth, 3-seed P&R, perf, CCL baseline, figures, demo GIF
                # every report lands in build/reports/ (summary: build/reports/summary.md)
make all SBY=/path/to/sby    # if SymbiYosys is not on PATH
```
Tool versions used for the published numbers (Linux x86-64, 4 cores; `make all` took 40–55 min):

| Tool | Version |
|---|---|
| Verilator | 5.020 |
| Yosys (+ yosys-abc, yosys-smtbmc) | 0.33 |
| nextpnr-ecp5 | 0.6 |
| SymbiYosys | `yosys-0.33` tag (engine `abc pdr`) |
| Python | 3.13 |
| opencv-python-headless | **5.1.0.95** (the oracle; other versions can legitimately differ) |
| numpy / numba / scikit-image / matplotlib / Pillow | 2.5.3 / 0.68.1 / 0.26.0 / 3.11.2 / 13.0.0 |

Nothing is downloaded during `make all`: test images are generated, the four natural images come with
scikit-image, the ArUco dictionaries come from OpenCV. `make demo` and `make figures` rewrite the images in
docs/img/.
Vivado scripts for a Zynq-7020 run are in vivado/ — **not yet run (尚未執行); they need a Vivado host**.
No Vivado/Vitis result is claimed anywhere.

## Limitations (honest)

* **Never run on physical hardware.** Every result above comes from simulation (Verilator, SymbiYosys) and from
  open-source synthesis / place-and-route timing estimates (Yosys, nextpnr); no bitstream has been loaded on a board.
* **Vivado / Vitis: not yet run (尚未執行).** The Zynq-7020 script in vivado/ is untested.
* 320×240 default on ECP5-85F (memory), not 640×480; the 640×480 fps figure is an estimate.
* 75 MHz target not reached (best seed 62.0 MHz; the 50 MHz gate passes on all 3 seeds).
* Corner refinement = `CORNER_REFINE_NONE` (OpenCV's default); the driver uses OpenCV's own
  warpPerspective/Otsu/pointPolygonTest primitives for bit sampling (CPU side).
* Single-dictionary mode only; `detectInvertedMarker`, ArUco3 mode not supported (not default).
* Bit-exactness is shown against opencv-python-headless 5.1.0.95 on the test sets listed above, not proven
  for every possible input.

## Acknowledgements
OpenCV (Apache-2.0) source was read as the specification and parts of it were ported (see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)); the TRUCO multi-strip model in
tests/truco_multistrip.py came out of the review pass. License: MIT (see LICENSE).
