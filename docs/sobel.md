# Streaming Sobel for FPGA

[繁體中文](sobel.zh-TW.md) · [Test runs](https://github.com/hihunnaer/fpga-opencv-vision-accelerator/actions/workflows/ci.yml) · [HLS reports](../reports/)

A 3×3 Sobel edge detector for Vitis HLS. Run the streaming C++ kernel on a laptop, compare every output pixel with NumPy and OpenCV, or package the kernel for Vivado. The FPGA design accepts 8-bit grayscale video up to **1920×1080** through AXI4-Stream.

| Synthetic input · 480×320 | Verified C++ output |
|:---:|:---:|
| ![Grayscale circuit board with chip leads and traces](../examples/board.png) | ![Detected edges of the chip, traces and plated holes](../examples/edges.png) |

## Try it without an FPGA

Use Python 3.10+ and a C++17 compiler (GCC, Clang or MSVC). Run these commands in the repository root.

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python scripts/build_host.py
python python/demo.py examples/board.png build/edges.png --host build/sobel_host
python -m pytest -q -ra tests
```

On Windows, use a Visual Studio Developer PowerShell, activate with `./.venv/Scripts/Activate.ps1` and pass `--host build/sobel_host.exe`. Use `--cxx` on the build script to select a compiler. Without a compiler, skip the build and omit `--host` to compare NumPy with OpenCV.

The demo reports **0 pixel mismatches** before saving the result. Substitute an 8-bit grayscale or color image. Color is converted to grayscale, alpha is ignored and frames are never resized. Output is lossless PNG or PGM. Use `--force` to replace an existing result. A mismatch reports its first coordinate and leaves the previous output intact.

## Frame contract

- Program width (3–1920) and height (3–1080) over AXI4-Lite before starting a frame. The core clamps register values to its supported range. The host tools reject invalid dimensions.
- Send exactly `width × height` grayscale bytes in row-major order. The output has the same size. The one-pixel border is zero. Each interior pixel is `min(255, |Gx| + |Gy|)` using the standard 3×3 Sobel gradients.
- The core uses the configured dimensions to count input pixels. It generates output `TUSER` on the first pixel of each frame and `TLAST` on the last pixel of **each line**. It drives `TKEEP=TSTRB=1` and `TID=TDEST=0`. Use a video-aware stream endpoint or adapt line markers for a packet DMA.
- Two line buffers and a sliding window process the frame in `(height + 1) × (width + 1)` loop iterations, including the final row and column flush. The pipeline targets one pixel per clock during active processing.
- The host executable accepts one raw grayscale frame on stdin and returns the raw edge map on stdout. Close stdin after the last byte. For example, `build/sobel_host 640 480 < gray.raw > edges.raw` in a POSIX shell.

## Verification

| Check | What it covers |
|---|---|
| `python -m pytest -q -ra tests` | NumPy vs OpenCV, color conversion, invalid inputs, the C++ runner through 1080p, consecutive frame-size changes, all six AXI sidebands and Tcl stage selection |
| `python python/golden.py` followed by `git diff --exit-code -- data` | Regeneration of the seven fixed test frames and reference PGM files |
| `(cd data && ../build/sobel_tb)` | Standalone C++ self-check of all seven frames including missing, extra and unread pixels |
| [Original Vitis co-simulation](../reports/sobel_accel_cosim.rpt) | Verilog with xsim passed the original seven-vector run. The original bench checked pixel values, TUSER and TLAST. |

The [workflow](../.github/workflows/ci.yml) regenerates vectors and runs pytest. Compiler-dependent tests skip if no compiler is found. Tcl tests use stub commands and require `tclsh`. The host build compiles [the same kernel](../src/sobel.cpp) with `SOBEL_HOST`, a small FIFO and native integer operations for this design. It checks frame contents and stream fields. It does not model clock timing, arbitrary-width HLS arithmetic in general or AXI back-pressure.

## Build the FPGA IP

Use Vitis HLS 2024.1 in a path without spaces. On Linux, source the Xilinx settings first or set `VITIS_HLS` to the executable.

```sh
bash scripts/run_hls.sh export
```

On Windows, the wrapper also sets up Python, regenerates vectors and runs pytest. Override the default installation path using `-VitisHls` if needed.

```powershell
.\scripts\run_all.ps1 -Mode export
```

| Mode | Last stage executed |
|---|---|
| `csim` | C simulation |
| `synth` | HLS synthesis |
| `cosim` | Verilog co-simulation |
| `export` | Vivado IP packaging after successful co-simulation |

Each mode includes the preceding stages. Both wrappers default to `cosim`. Direct invocation with `vitis_hls -f scripts/run_hls.tcl` defaults to `synth`. Each run resets `build/hls_prj`. The wrappers write `build/hls_run.log`. Find new reports under `build/hls_prj/sol1/{syn,sim}/report`.

A successful export writes **`build/sobel_accel.zip`**. Check the exit status before using it. A failed run can leave an earlier package in place. Extract the archive, add the extracted directory to Vivado's IP repositories and connect the video streams, AXI4-Lite control, clock and reset. Use the register map generated for that build. Arm the downstream receiver before starting the source.

## Hardware results and limits

The [checked-in synthesis report](../reports/sobel_accel_csynth.rpt) is from Vitis HLS 2024.1 targeting `xc7z020clg400-1`. These are HLS estimates from the original run.

| Metric | Result |
|---|---|
| Estimated clock period | 6.508 ns for a 10 ns target with 2.70 ns uncertainty |
| LUT / FF | 1,194 / 936 |
| BRAM_18K / DSP | 2 / 1 |
| 1920×1080 latency | 2,076,610 clocks, about 20.77 ms at 100 MHz |
| Maximum latency in the original co-simulation | 4,983 clocks for the 80×60 frame |

The hardware waits indefinitely on short input. It has no timeout or TUSER resynchronization. Randomized back-pressure, Vivado place-and-route and physical board operation remain unverified. Board-specific block designs and drivers are outside this IP package. Re-run `export` with Vitis to validate the expanded bench and generate a fresh IP archive.

[MIT license](../LICENSE). Xilinx headers are supplied by Vitis HLS.
