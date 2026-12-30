# RAW camera inspection

[camera_inspection_top.sv](camera_inspection_top.sv) connects the
[camera ISP](../../cores/camera-isp-3a/docs/spec.md) directly to the
[streaming Sobel and connected-component pipeline](../inspection/inspection_top.sv).
All three processing stages run together in RTL on one clock. The host builds
the stimulus, checks captured pixels and components, and draws the preview.

## Run

Use Bash, Python 3.10+, NumPy, OpenCV, Verilator 5, Make and a C++17 compiler.
Run from the repository root. Set `JOBS=1` for one compile job instead of two.

```sh
bash pipelines/camera_inspection/test.sh
# Optional Yosys hierarchy, coarse synthesis, latch and structural checks
CAMERA_INSPECTION_YOSYS=1 bash pipelines/camera_inspection/test.sh
```

The script stages the RTL with [namespace.py](../../common/namespace.py)
and writes all results under `build/camera_inspection/`. See `preview.png`
for the two video taps and the threshold mask with boxes and centroids.
`boxes.csv` lists the seven fields of every decoded component in completion
order. `metrics.json` holds counts and timings. The optional check writes
`yosys.log`.

## Interface and verification

- Drive active-high reset before setup. Hold the 11-bit width and height ports
  equal to the programmed ISP and CCL dimensions throughout the frame.
  The [testbench](sim.cpp) writes both AXI4-Lite banks and checks core IDs,
  response codes, frame counts, peak live labels and error status.
- Each input word contains one RGGB RAW12 sample in bits 11…0. TUSER marks
  frame start and TLAST marks line end. The ISP uses gamma bypass and YCbCr
  4:4:4. Its low byte feeds the Sobel filter. The 32-bit output marks the
  final word of the [CCL footer](../../cores/ccl-blob-dv/docs/spec_rc.md)
  with TLAST. Input must honor backpressure.
- [check.py](check.py) applies three unequal channel gains to
  [board.png](../../examples/board.png) and samples the Bayer mosaic.
  The simulation injects source gaps, holds the output sink closed for the
  first 115,200 streaming clocks and then inserts random stalls. It checks
  held beats on all four links and verifies both intermediate rasters.
- The ISP integer model checks every packed YCbCr word. OpenCV separately
  converts the model's RGB8 output to luma for comparison. OpenCV Sobel on
  captured luma must match the saturated L1 magnitude with a zero border.
  The final check compares components from `connectedComponentsWithStats`
  with every RTL box, area and integer coordinate sum after thresholding at
  >127, using 8-connectivity and a minimum area of ten pixels.

## Measured results

Verilator 5.020 and OpenCV 5.1.0 agreed on **153,600 pixels** at each tap and
**134 components** for one 480×320 frame. Peak occupancy was 41 live labels.
The **351,943 clocks** in `cycles` run from the first accepted RAW pixel
through the accepted result TLAST, inclusive. Gaps, stalls and drain time are
included. Reset, register accesses and host processing are excluded. Stall
counters count VALID without READY at each link and may overlap.

Yosys 0.33 passed coarse synthesis and structural checks. FPGA timing closure
and physical camera operation remain unverified.
