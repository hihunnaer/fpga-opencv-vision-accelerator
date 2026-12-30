# FPGA Vision Computing Platform

[繁體中文](README.zh-TW.md) · [Engineering report](docs/platform.md) · [Host SDK](sdk/) · [Board guide](boards/) · [Releases](https://github.com/hihunnaer/fpga-opencv-vision-accelerator/releases) · [CI](https://github.com/hihunnaer/fpga-opencv-vision-accelerator/actions)

Build and verify **five vision applications from 12 FPGA cores**. Stream RAW pixels from an ISP to edge detection and measurement, track matching features, locate near objects, run quantized inference or encode video. The examples use synthesizable Verilog and SystemVerilog, a portable Sobel HLS kernel, and independent software references.

![Camera pixels, Sobel edges and connected components on the simulated board](docs/assets/camera.png)

The RAW12 camera example checks all 153,600 pixels and 134 objects through an ISP, Sobel and label-recycling CCL in a single simulation. The grayscale example skips the ISP and detects 114 objects on its own test image.

## Run the example

Use Ubuntu 24.04 with Python 3.12, a C++17 compiler and a path without spaces. No physical FPGA is required. For a quick look, download `vision-platform.html` from the [release page](https://github.com/hihunnaer/fpga-opencv-vision-accelerator/releases/latest) and open it offline.

```sh
sudo apt-get update
sudo apt-get install git build-essential python3-venv verilator iverilog yosys tcl ffmpeg
git clone https://github.com/hihunnaer/fpga-opencv-vision-accelerator.git
cd fpga-opencv-vision-accelerator
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-verified.txt
python -m sdk inspection
```

Inspect `build/inspection/preview.png` and `boxes.csv`. To process your own 8-bit image, run `python -m sdk inspection --input image.png --threshold 192 --min-area 5`. Either dimension can be 3–1024 pixels. Use `make camera-inspection` for the full RAW12 route.

## Applications

| Command | Hardware path | Additional check |
|---|---|---|
| [`python -m sdk inspection`](pipelines/inspection/) | Gray8 → Sobel → CCL | [Camera input](pipelines/camera_inspection/) and [DMA framing](drivers/) |
| [`python -m sdk localization`](pipelines/localization/) | ISP → FAST → rotated BRIEF → matching | 749 matches, host ArUco ID 23 |
| [`python -m sdk depth`](pipelines/depth/) | Rectification → stereo → mask → boxes | Host fusion with simulated dToF samples |
| [`python -m sdk detection`](pipelines/detection/) | StreamDet PCB inference | [NPU and Haar RTL](pipelines/classification/) with `make classification` |
| [`python -m sdk compression`](pipelines/compression/) | ISP → JPEG | H.264 host reference and FFmpeg reconstruction |

Run `make platform` for the complete application regression including cycle counts. The applications are separately selectable. Each pipeline has its own topology, pixel format and resource budget. The [source staging tool](common/) isolates conflicting RTL names. For the original HLS C++ to CCL simulation run [`make demo`](integration/). The [Sobel guide](docs/sobel.md) also covers Windows.

## Pick a core

| Core | Design | Open this directory for |
|---|---|---|
| [Camera ISP](cores/camera-isp-3a/) | v2.6 | MIPI CSI-2, Bayer processing, automatic exposure, white balance and focus |
| [Sobel](docs/sobel.md) | HLS | 3×3 grayscale edge detection, C++ host runner and Vivado IP export scripts |
| [Connected components](cores/ccl-blob-dv/) | v2.1 | Streaming blob statistics, run-length engine and LiDAR range-image front end |
| [Stereo depth](cores/census-sgm-stereo/) | v2.0 | Rectification, Census transform, semi-global matching and disparity |
| [dToF depth](cores/dtof-depth-engine/) | v1.4 | Photon histograms, peak detection, depth and confidence |
| [FAST + BRIEF](cores/fast-brief-engine/) | v3.0 | Multiscale keypoints, steered descriptors and Hamming-distance matching |
| [ArUco](cores/aruco-exact/) | v2 | Marker candidate extraction and CPU decoding |
| [Haar](cores/haar-exact/) | v1.0 | Sliding-window Haar cascade and OpenCV cross-checks |
| [TFLite NPU](cores/tflite-exact-npu/) | v2.2 | INT8 compiler, systolic array and layer-level cycle model |
| [StreamDet](cores/streamdet/) | Corrected head | Streaming CNN detection, quantized inference and saturation proofs |
| [JPEG](cores/jpeg-exact/) | v4.2 | Baseline and progressive encoding, baseline decoding and byte comparisons |
| [H.264](cores/h264-intra-rtl/) | v2.1 | I/P pictures, motion estimation, CAVLC/CABAC and FFmpeg reconstruction checks |

## Verify or package

| From the repository root | Purpose |
|---|---|
| `make platform` | Verify the cores, five applications, extended classifiers and camera path |
| `make benchmark` | Run five workloads and report cycles, CSV and frequency projections |
| `make hardware` | [Independent board simulation and routing](boards/) with additional tools |
| `make showcase` | Create the offline viewer in `dist/vision-platform.html` |
| `make list` | Show the 15 RTL top modules and their owning cores |
| `make test` | Check catalog links and file sets, then run the portable Sobel tests |
| `make rtl` | Elaborate 11 isolated RTL libraries with Verilator. Select one with `python scripts/check_rtl.py jpeg-exact` |
| `make integration` | Exercise the Sobel to CCL pipeline with several thresholds, area filters and error cases |
| `make verify` | Run the tests, RTL checks, integration suite and default demo |
| `make dist` | Export committed sources from Git HEAD to `dist/fpga-opencv-vision-accelerator.zip` |

Install `tcl` to exercise the Sobel build-script tests. The first H.264 lint run fetches a pinned FFmpeg source file and verifies its digest. Set `FFMPEG_H264_CAVLC_C` to the matching local file for offline use. See [H.264 notices](cores/h264-intra-rtl/THIRD_PARTY_NOTICES.md).

Each RTL design has a separate namespace and tool environment. Run its Makefile inside the indicated directory. Never feed the entire tree into a single compiler invocation. Haar requires OpenCV 4.14, while ArUco targets 5.1. Use separate virtual environments. Long formal, synthesis and place-and-route runs are described in the [verification record](docs/verification.md). No physical board results are claimed.

## License and provenance

Original project code uses the [MIT license](LICENSE). Each core retains its own license and third-party notices covering models, inputs, diagrams and dependencies. See [the notices index](THIRD_PARTY_NOTICES.md). AI assistants contributed to implementation, verification and documentation.
