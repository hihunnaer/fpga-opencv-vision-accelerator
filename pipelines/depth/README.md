# Stereo depth and near-object boxes

The [RTL wrapper](depth_boxes.sv) connects two independent SystemVerilog cores on
one clock. It streams pixels directly between them. A separate Python example
combines the measured disparity with simulated dToF returns for one frame.

```text
{right, left} --> stereo_top --> valid and d > 4 --> ccl_top_rc --> boxes + footer
                       |                                  |
                 disparity tap                      8-connected blobs
                       |
                       +--> host fusion <-- dToF reference model <-- photon events
```

## Run

From the repository root, use Python 3.10+, NumPy 2+, OpenCV, GNU Make, a C++
compiler and Verilator 5. The optional structural checks also require Yosys.
Keep the checkout path free of spaces.

```sh
python3 -m pip install 'numpy>=2' opencv-python-headless
bash pipelines/depth/test.sh
# Optional structural check before simulation
DEPTH_YOSYS=1 bash pipelines/depth/test.sh
```

The script creates `build/depth/metrics.json` and `build/depth/preview.png`.
The preview shows the disparity tap, dToF radial range and fused optical-axis
depth. Black pixels have no usable result in that view. The final panel overlays
the RTL boxes with the median nonzero fused depth **inside each box**. Fusion
runs after the simulation and does not change the detections.

The optional Yosys run checks the hierarchy, lowers processes, rejects latches
and runs `check -assert` before and after optimization. See `build/depth/yosys.log`.
The results here come from simulation and software checks. Board timing, sensor
calibration, physical range accuracy and deployment throughput remain untested.

## Hardware interface

- Input is AXI4-Stream video with two grayscale pixels per beat, left in bits
  7–0 and right in 15–8. TUSER marks the first pixel and TLAST ends a row.
  TREADY propagates back through both cores. Hold the beat stable while stalled.
- [Stereo](../../cores/census-sgm-stereo/docs/spec.md) uses 16 disparities,
  four paths, a 3×3 median and invalidates the first 16 columns in this run.
  The wrapper compares each unsigned disparity to the `THRESHOLD` parameter.
  Invalid `0xff` always maps to background. All pixel positions are preserved.
  The `tap_*` signals observe disparity, mask and handshake without driving them.
- [CCL](../../cores/ccl-blob-dv/docs/spec_rc.md) consumes the mask on bit 0.
  Its [registers](../../cores/ccl-blob-dv/docs/spec.md) select mask mode and
  area ≥ 32. The four-word FIFO carries five-word records in completion order,
  followed by a two-word frame footer. TLAST ends the footer. Check its
  framing and overflow bits and both stereo status banks before using a frame.

The `st_*` (9-bit byte addresses) and `cc_*` (8-bit) AXI4-Lite ports are
independent. Configure them while the pipeline is idle. [sim.cpp](sim.cpp)
writes the same width and height to SGM, rectification and CCL, then loads
the two node maps. For this build use width 16–1024, height 1–1024, at most
2,048 nodes per camera and a map that fits the 32-line window. Set CCL
`MASK_MODE` to 1 at 0x08. Set `MIN_AREA` at 0x10. Keep morphology off for
the supplied checks. The reset signal is synchronous, active high.

For a separate build, [namespace.py](../../common/namespace.py) stages a copy
of the RTL and prefixes shared module identifiers. Use the source list and
stereo include directory from [test.sh](test.sh). The two original libraries
contain different definitions of `frame_guard`, `sdp_ram` and `axil_regs`.
[morph.vlt](../../common/morph.vlt) scopes one Verilator warning waiver to the two-stage
morphology block, where a single process assigns both ready and valid.

## What is checked

[check.py](check.py) creates four 128×96 scenes. Uniform shifts of 0, 4
and 9 pixels test background, exact equality at the threshold and foreground.
The last scene places panels at 7, 10 and 12 pixels of disparity over a
two-pixel background. A one-row offset in the right camera requires the
rectifier to use a non-identity map. The checker validates the shifts in
panel interiors. It compares **every** disparity and mask bit to OpenCV
remapping and the [NumPy SGM model](../../cores/census-sgm-stereo/golden/sgm_ref.py).
OpenCV independently measures the connected components. Each JSON box is
`[x, y, width, height, area, sum_x, sum_y]`, sorted for comparison.

Each scene runs with an always-ready sink, a stalled sink, then a stalled sink
plus random input gaps. A stalled sink holds the first output for 8,192 clocks
then accepts beats pseudorandomly. The panel case must show more stalls at
**both** the disparity tap and the raw input than its always-ready counterpart.
The driver checks stalled beat stability, framing, record sizes, frame counters
and status. A single hardware reset precedes all 12 frames.

`cycles` sums clock edges from the **first offered input beat through acceptance
of the second footer word, inclusive**, for each frame. Reset, register writes,
map loading, between-frame checks and host fusion are excluded. Stall counters
count cycles with VALID high and READY low on the named interface. They can
overlap. The deterministic run checks 147,456 disparity/mask pairs and 12
component records, including 18,432 invalid disparity positions across frames.

## Co-registered depth fusion

[fusion.py](fusion.py) assumes simultaneous, aligned pinhole views sharing the
left camera center, square pixels, focal length 126 px, baseline 100 mm and
a centered principal point. Depth is limited to 400–8,000 mm. For each pixel:

1. Stereo contributes `Zs = f B / d` when `0 < d < 16` and Zs is in range.
2. A primary dToF word must be valid with confidence ≥ 16. Convert radial
   distance R to `Zt = R / sqrt(1 + ((x-cx)^2 + (y-cy)^2) / f^2)`.
3. Use the sole usable estimate when available. When both are usable, compare
   `f B / Zt` with d. A difference above 0.75 px marks a conflict. Otherwise
   the example returns the rounded millimeter value of `(Zs + 3 Zt) / 4`.
   Conflicts and missing depth return zero with distinct reason codes.

[check_fusion.py](check_fusion.py) passes deterministic photon events through
[the dToF integer reference](../../cores/dtof-depth-engine/golden/dtof_ref.py)
with 256 bins of 40 mm each. It checks all 12,288 word fields and SOF/EOL
flags, then pairs those words with the RTL tap from the stalled panel case.
Directed cases cover the 1.05 m, 1.26 m and 1.80 m surfaces, off-axis rays,
weak or absent returns, contradictory ranges and malformed inputs. The
confidence threshold, tolerance and weights are illustrative. Real sensors
need synchronization, calibration and reprojection to the same grid.
