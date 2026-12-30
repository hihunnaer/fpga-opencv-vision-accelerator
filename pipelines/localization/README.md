# Camera localization

[localization_top.sv](localization_top.sv) streams the luma byte from
[isp_top](../../cores/camera-isp-3a/docs/spec.md) into
[fbe_top_v3](../../cores/fast-brief-engine/docs/spec_v3.md) on one clock.
The RTL detects FAST corners on two scales, computes steered BRIEF descriptors
and matches them to the preceding frame. The host estimates image displacement
and independently locates an ArUco marker from captured ISP pixels.

## Run

From the repository root use Python 3.10+, NumPy, OpenCV with the ArUco API,
Verilator 5, Make and a C++17 compiler. The optional synthesis check needs Yosys.

```sh
bash pipelines/localization/test.sh
# Optional hierarchy, coarse synthesis, latch and structural checks
LOCALIZATION_YOSYS=1 bash pipelines/localization/test.sh
```

[The build](test.sh) stages source files with [namespace.py](../../common/namespace.py).
Set `JOBS=1` for one compile job. The default is two. Results under
`build/localization/` include `metrics.json`, `matches.csv` (input-grid coordinates
and Hamming distance), `preview.png`, RAW data, captured YCbCr and feature words,
and optionally `yosys.log`. The preview shows a sample of matched points and
their displacement vectors in green, with host marker corners in amber.

## Interfaces and test

- Drive active-high reset and complete setup before streaming. The two AXI4-Lite
  banks need matching dimensions. The [testbench](sim.cpp) selects RGGB RAW12,
  gamma bypass, YCbCr 4:4:4, FAST threshold 14, non-maximum suppression and
  cross-checked Hamming matches. It acknowledges ISP statistics between frames
  without resetting the matcher.
- Video uses SOF on TUSER and EOL on TLAST. RAW12 occupies bits 11…0.
  The passive `tap_*` pins expose accepted 24-bit ISP words. Their low byte
  feeds the feature engine. A stalled feature input can stall the RAW source.
  The 64-bit result stream marks the final matcher footer with TLAST.
- [check.py](check.py) generates two noisy Bayer frames from
  [board.png](../../examples/board.png) with marker 23 from DICT_4X4_50.
  A circular shift by six pixels right and four down preserves Bayer phase.
  Verilator checks stream stability, framing, counters and interrupts with
  deterministic source gaps and output stalls. The first train set is empty.
- The integer ISP model checks all three color channels. The feature model checks
  every result word, using observed level interleaving and masking only the
  matcher footer's 21-bit cycle field. OpenCV independently checks FAST locations
  and scores on both levels and every cross-checked match. At least 500 matches,
  the correct median displacement and 95% exact translations are required.
- The [ArUco host model and driver](../../cores/aruco-exact/golden/aexact)
  consume the captured luma. Both IDs and all accepted corners must match
  OpenCV and the known scene. ArUco RTL and camera pose estimation are outside
  this test.

## Measured results

Verilator 5.020 and OpenCV 5.1.0 checked **49,152 pixels** in two 192×128
frames. The detector returned 1,279 and 1,286 keypoints, including 815 and 834
valid descriptors. All **749 matches** recovered (+6, +4) pixels. Both frames
returned marker 23 with exact corners.

`cycles` sums two inclusive intervals from first accepted RAW pixel to accepted
matcher TLAST in each frame. The 107,576 and 181,020 clocks include source gaps,
backpressure and drain time. The total of **288,596** excludes reset, setup,
between-frame register transactions and host work. Stall counters count VALID
without READY and can overlap. Yosys 0.33 passed coarse synthesis and structural
checks. This run provides no device utilization, timing closure or board measurements.
