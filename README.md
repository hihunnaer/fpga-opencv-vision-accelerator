# fpga-opencv-vision-accelerator

[繁體中文](README.zh-TW.md)

A streaming 3x3 Sobel edge detector written in C++ for Vitis HLS 2024.1, with AXI4-Stream video ports and an AXI4-Lite control interface. The RTL is verified bit-exact against a NumPy golden model, which is itself cross-checked against OpenCV.

## What it does

```
            AXI4-Lite (width, height, start/done)
                        |
 AXI4-Stream  +---------v----------+  AXI4-Stream
 8-bit gray ->| line buf (row y-2) |-> 8-bit edge magnitude
 TUSER=SOF    | line buf (row y-1) |   TUSER=SOF, TLAST=EOL
 TLAST=EOL    | 3x3 window -> |Gx|+|Gy|, saturate to 255
              +--------------------+
```

- `out = min(255, |Gx| + |Gy|)` on interior pixels; the one-pixel frame border is 0.
- One pixel per clock (`PIPELINE II=1`), two line buffers sized for up to 1920x1080, frame size set at run time.
- The loop runs `(height+1) x (width+1)` iterations so the last row and column flush without a separate drain stage; the output frame has the same size as the input.

## Verification

| Step | Tool | Result |
|---|---|---|
| Golden model vs OpenCV `cv2.Sobel` (interior pixels), border, saturation, input checks | pytest | 16 passed |
| C simulation, 7 synthetic frames, pixel data + TUSER/TLAST | Vitis HLS csim | 0 mismatches |
| C/RTL co-simulation, same 7 frames | Vitis HLS cosim (xsim, Verilog) | Pass, 0 mismatches |

Test frames are generated from fixed seeds (`python/golden.py`): gradient 64x48, checkerboard 32x32, noise 61x37, shapes 80x60, 3x3, 3x17, and a 0/255 frame that exercises saturation.

## Synthesis estimates

Vitis HLS 2024.1, `xc7z020clg400-1`, 10 ns target clock. Full reports are in [`reports/`](reports).

| Metric | Value |
|---|---|
| Estimated clock period | 6.508 ns (target 10 ns, 2.70 ns uncertainty) |
| LUT / FF | 1194 / 936 (2% / <1% of the device) |
| BRAM_18K / DSP | 2 / 1 |
| Throughput | 1 pixel per cycle |
| Latency for 1920x1080 | 2,076,610 cycles = 20.77 ms at 100 MHz |
| Co-simulated latency, 80x60 frame | 4983 cycles |

## Reproduce

Requires Vitis HLS 2024.1 and Python 3.10+. On Windows:

```powershell
.\scripts\run_all.ps1
```

This creates `.venv`, regenerates `data/`, runs pytest, then runs csim, csynth and cosim. To run only part of the HLS flow: `vitis_hls -f scripts/run_hls.tcl csim` (or `synth`, `cosim`). Keep the repository in a path without spaces; the Xilinx tools do not handle them.

## Layout

`src/` HLS source · `tb/` self-checking testbench · `python/` golden model and vector generator · `tests/` pytest · `scripts/` Tcl and PowerShell · `data/` generated test vectors · `reports/` tool reports

## Limitations

- The resource and timing numbers are HLS estimates. Vivado place-and-route has not been run, so post-implementation timing and utilisation are unknown.
- Nothing has been run on a physical board. There is no Vivado block design, video source/sink, or driver.
- The one DSP comes from the loop-bound multiply for the flattened loop; it has not been optimised away.
- Back-pressure and input stalls are only exercised as far as the HLS co-simulation harness does by default; there is no randomised stall test.
- A frame shorter than the configured `width x height` blocks the core waiting for input; there is no timeout or resynchronisation on TUSER.
- Grayscale only. Dimensions below 3 are clamped to 3.

## License

MIT, see [LICENSE](LICENSE). The Xilinx HLS headers are not redistributed here.
