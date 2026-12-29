# STATUS — aruco-exact

## Releases
- v1 (2026-12-08): MVP
- v2 (2026-12-08): review #2 fixes + demo GIF (this tree)

## Done (all numbers from build/reports/ of a clean-room `make all`)
- **G1** golden vs OpenCV 5.1.0: PASS, 0 mismatch — athresh 520 images / 25,654,980 px; findContours 600 images /
  111,058 contours / 1,102,137 points; TRUCO multi-strip 188 images × {2,3,4,8}; approxPolyDP 17,310 calls (36,837 in an
  earlier run); fp64 394,985 ops; e2e 520 scenes (1,363 detections, 5,295 rejected).
- **G2** 6 seeds × 120 frames 320×240, random back-pressure both ends, mid-frame CSR scribbles: 720/720 beat-exact,
  720/720 RTL+driver == detectMarkers (2,206 candidates, 326 IDs, 556 rejected per seed).
- **G3** 5 seeds × 37 stress frames (spiral, nested, comb, checkerboard, all black/white, 1×1…1×240, edge/occluded markers,
  config changes, truncated frames, long size-rejected contours, extreme rates, non-default parameters): all beat-exact,
  E2E 16/16 per seed (incl. non-default parameters), err_short 2/2, overflow exactly on the 1 expected frame.
  Overflow build (MAX_CONTOURS=200, MAX_PTS=512), seeds 0 and 3: beat-exact, 23/37 frames flagged, E2E 4/4 on the rest.
- **G4** perf (scripts/perf.py): median 128,937 cycles/frame (p90 212,734, max 332,216); input stage 82,970;
  434 fps median / 168 fps worst at 56.0 MHz (320×240); 640×480 ≈ 108 fps estimate.
- **G5** formal: candmux AXIS stability, fbuf side safety, tracer address range — 3 PASS; 5 mutants all FAIL.
- **G6** verilator -Wall clean, yosys check -assert clean, no latches, Verilator line-coverage points 97.1 % (1,047/1,078).
- **G7** ECP5 LFE5U-85F CABGA381 @50 MHz, no timing-allow-fail: 56.54 / 55.95 / 61.98 MHz (seeds 1/2/3).
  27,524 LUT4, 14,194 FF, 98/208 EBR, 36/156 DSP, 276 DPR16X4. 75 MHz run (v1 RTL, seed 1): 61.56 MHz — target NOT reached.
  (v1 before the fp64 saturation fix: 61.56 / 59.56 / 65.68 MHz.)
- CCL + extreme-points baseline (200 scenes): misses 78 / 655 IDs, 15 extra, 3 wrong, 378 corner mismatches.
- Docs: README.md, README.zh-TW.md, docs/architecture.md, spec.md, design-decisions.md, bug_log.md (#1–#24),
  walkthrough.zh-TW.md; vivado/ scripts (not yet run / 尚未執行, need a machine with
  Vivado); MIT LICENSE.

## History
- G8 clean room, v1 (release archive unpacked into an empty directory): `make all` rc=0, 54 min 55 s.
- Adversarial review #2: 1 major + 7 minor findings, no bit-exactness bug at defaults. Fixed: ovf_points
  only for size-valid contours (#20), saturating fp64 multiply (#21), lint for 3 parameter sets (#22), simulation
  ERROR checks fail the build + AXIS-correct testbench source (#23), coverage wording (#24); E2E now also for
  non-default parameters with an OpenCV equivalent; G3 grew to 37 frames (serpentine, extreme rates, full cfg).
  Documented instead of changed: ovf_contours "may be incomplete" semantics, non-atomic config writes,
  window sizes > 23 clamped. After the fixes: G2 6 seeds 720/720 exact, G3 37 frames exact (16 E2E), fp64 saturation 20,032 vectors.
- G8 clean room, v2 (commit with all review #2 fixes, before the demo GIF target was added): `make all` rc=0, 40 min 31 s.
- Demo GIF (`make demo`, docs/img/demo.gif): 24-frame moving-marker sequence through the RTL model, 24/24 == detectMarkers.
- Public-tree check: this tree cloned into an empty directory, `make all` — see the G8 row in README.md.

## Not done
- Stretch goals: HW bit sampling, subpixel corners, ULX3S DVI build, sby equivalence of the tracer on small frames.
- 75 MHz target.
- Nothing has been run on physical hardware; the Vivado scripts in vivado/ have not been run.

## Defaults chosen
- Default MAX_W × MAX_H = 320×240: 640×480 state needs ~204 of 208 EBR on ECP5-85F.
- minDistanceToBorder is NOT a hardware filter (OpenCV applies it after grouping); hardware only flags `near_border`.
- 75 MHz not reached (best 62.0 MHz); 50 MHz gate passes. Further pipelining of the tracer decide stage would be next.
