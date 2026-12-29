# FPGA Vision Accelerators

[繁體中文](README.zh-TW.md) · [Verification record](docs/verification.md) · [GitHub Actions](https://github.com/hihunnaer/fpga-opencv-vision-accelerator/actions)

**12 FPGA vision cores** spanning image capture, feature extraction, depth, inference and compression. Each design has its own RTL or HLS source, reference model, tests and build instructions. The root build checks the collection and runs an end-to-end example on a Linux host.

| Circuit board input | Sobel magnitude | Connected components |
|:---:|:---:|:---:|
| ![Synthetic gray circuit board](examples/board.png) | ![Sobel edges](examples/edges.png) | ![Component boxes and centroids](examples/blobs.png) |

The example sends the Sobel C++ output into a Verilator simulation of the SystemVerilog component detector. OpenCV independently checks **153,600 pixel values and 114 component records**. The frame crosses between kernels in software. The CCL simulation exercises AXI4-Stream input gaps and back-pressure.

## Run the example

Use Linux with Python 3.10+, a C++17 compiler, GNU Make and Verilator 5. The commands below use the Ubuntu 24.04 packages. Keep the checkout path free of spaces.

```sh
sudo apt-get install build-essential python3-venv verilator
git clone https://github.com/hihunnaer/fpga-opencv-vision-accelerator.git
cd fpga-opencv-vision-accelerator
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
make demo
```

Open `build/integration/blobs.png` and `blobs.csv` to inspect the boxes, areas and centroid sums. The default mask keeps edge values above 127 and components of at least 10 pixels. Try a different image with `python integration/sobel_ccl.py image.png --threshold 192 --min-area 5`. See [the pipeline guide](integration/) for limits, error handling and output formats.

Without Verilator, run `make test` or follow the [portable C++ and Windows guide](docs/sobel.md).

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
| `make list` | Show the 14 RTL top modules and their owning cores |
| `make test` | Check catalog links and file sets, then run the portable Sobel tests |
| `make rtl` | Elaborate 11 isolated RTL libraries with Verilator. Select one with `python scripts/check_rtl.py jpeg-exact` |
| `make integration` | Exercise the Sobel to CCL pipeline with several thresholds, area filters and error cases |
| `make verify` | Run the tests, RTL checks, integration suite and default demo |
| `make dist` | Export committed sources from Git HEAD to `dist/fpga-opencv-vision-accelerator.zip` |

Install `tcl` to exercise the Sobel build-script tests. The first H.264 lint run fetches a pinned FFmpeg source file and verifies its digest. Set `FFMPEG_H264_CAVLC_C` to the matching local file for offline use. See [H.264 notices](cores/h264-intra-rtl/THIRD_PARTY_NOTICES.md).

Each RTL design has a separate namespace and tool environment. Run its Makefile inside the indicated directory. Never feed the entire tree into a single compiler invocation. Haar requires OpenCV 4.14, while ArUco targets 5.1. Use separate virtual environments. Long formal, synthesis and place-and-route runs are described in the [verification record](docs/verification.md). No physical board results are claimed.

## License and provenance

Original project code uses the [MIT license](LICENSE). Each core retains its own license and third-party notices covering models, inputs, diagrams and dependencies. See [the notices index](THIRD_PARTY_NOTICES.md). AI assistants contributed to implementation, verification and documentation.
