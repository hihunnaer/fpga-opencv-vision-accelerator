# FPGA Vision Computing Platform · Engineering report

[Guide](../README.md) · [繁體中文](../README.zh-TW.md) · [Core validation](verification.md) · [Board procedure](../boards/) · [Cycle data](../benchmarks/reference.json) · [Implementation data](../benchmarks/hardware.json)

## System boundaries

The platform is a set of independently buildable hardware pipelines, checked workloads and host interfaces. Pick a top for the intended use. Each top has one processing clock and local register banks. Independent AXI4-Lite ports need an address decoder in a system with a single host bus. Keep frame configuration stable until the last accepted output beat. The selected designs share ready/valid flow control and carry SOF on TUSER and EOL on TLAST at video boundaries. Packet outputs use TLAST for the end of the complete packet or frame. A downstream stall must hold data and sidebands stable.

[Namespace staging](../common/namespace.py) prefixes duplicate module names in generated source sets while leaving the individual cores unchanged. It preserves file paths, string literals and comments. Include one generated StreamDet variant at a time. The camera, stereo, grayscale inspection and codec examples use separate source manifests. Use the compiler flags in their test scripts. The designs have different pixel formats and rates.

| Workload | Executed in RTL | Host processing and checks |
|---|---|---|
| [Inspection](../pipelines/inspection/) | Sobel, elastic buffer, threshold, label recycling and statistics | OpenCV checks every pixel and sorted record. The [RAW12 variant](../pipelines/camera_inspection/) also executes the ISP in RTL |
| [Localization](../pipelines/localization/) | ISP, FAST points, rotated BRIEF descriptors, Hamming matcher | ArUco front-end model and driver, OpenCV marker and matching checks |
| [Depth](../pipelines/depth/) | Stereo rectification, 16 disparities, foreground mask, component statistics | dToF reference, calibration assumptions and confidence-gated fusion on synthetic data |
| [Detection](../pipelines/detection/) | StreamDet F4 PCB detector | Exact integer packet comparison and defect overlay. [Additional models](../pipelines/classification/) run the Net-W NPU and Haar RTL independently |
| [Compression](../pipelines/compression/) | Camera ISP and streaming baseline JPEG | RGB tap to H.264 reference encoder, then FFmpeg decode against reconstructed samples |

## Measured workloads

The counts below include stalls present in the respective simulations. The elapsed times in the last column are **projections** at an assumed 50 MHz, computed as cycles divided by frame count and frequency. They exclude host-only stages and do not imply that all circuits meet the selected frequency. These are different test patterns and workloads. Do not rank algorithms by comparing the rows.

| Path | Size | Frames | Total clocks | Clocks / pixel | Projected ms / frame |
|---|---:|---:|---:|---:|---:|
| Gray inspection | 480×320 | 1 | 244,897 | 1.5944 | 4.8979 |
| Localization | 192×128 | 2 | 288,596 | 5.8715 | 2.8860 |
| Stereo boxes | 128×96 | 12 | 247,235 | 1.6767 | 0.4121 |
| PCB detection | 256×256 | 1 | 287,536 | 4.3875 | 5.7507 |
| JPEG | 161×97 | 2 | 116,906 | 3.7429 | 1.1691 |

The inspection measurement begins on the first post-configuration drive cycle. Localization sums the two first-input to final-output intervals. Stereo begins at the first offered input in each flow profile. The detector includes programming, reset, final reads and a drain. JPEG covers both images from the first accepted input to the last EOI. The separate RAW inspection run includes a deliberate 115,200-clock sink hold. See the individual guides for stimulus details.

Run `make benchmark` to regenerate all five workloads and write CSV and JSON into `build/benchmarks/`. To change the projection use `python benchmarks/report.py --mhz 40` after the run. The same script times one OpenCV thread on the saved inspection input, after two warmups, excluding file I/O and visualization. The observed median was 1.5575 ms over 31 runs. Host scheduling and load affect this number. The CPU timing and hardware estimate have different measurement boundaries. No physical speedup, power or end-to-end camera frame rate is claimed.

## Functional results

- The 480×320 board image yielded 114 boxes on the direct grayscale path. The separate RAW fixture yielded 134 after Bayer processing. For the 4,096-component stress case the recycling implementation used 64 live labels at peak. A separate 65,536-component test checked count saturation in the footer and the full 32-bit register.
- All 749 matches recovered the exact (+6, +4) translation. The marker ID was 23 in both frames. These controlled motions do not establish general navigation accuracy.
- The stereo runs checked 147,456 disparity and mask pairs, excluded 18,432 invalid samples and matched all 12 box records. The co-registered fusion example checked 12,288 generated dToF words. The assumptions are documented in the [depth notes](../pipelines/depth/).
- Each of four synthetic defects matched the class and center-distance test. Every StreamDet packet matched the quantized model. The NPU matched 81 signed logits on nine wafer fixtures. Haar reported 17 accepted windows forming one box and zero windows on the flat negative.
- Both JPEG files matched the integer encoder byte for byte across 24,043 bytes. The H.264 bridge verified 47,628 decoded samples on two padded 162×98 frames.

## Synthesis and timing

Yosys 0.33 and nextpnr 0.6 targeted two different devices. Full reports can be regenerated with `make hardware`. Both flows fail if a required seed misses the configured clock. Raw per-core reports remain tied to the source and seeds described in their own folders.

| Design | Target | Resource use | Routed MHz by seed |
|---|---|---|---|
| Gray inspection, LFE5U-85F-6 | 50 MHz | 4,546 TRELLIS_COMB, 1,594 FF, 15 DP16KD, 0 multipliers | 79.71, 78.03, 78.75 |
| VGA label overlay, iCE40 UP5K | 25.125 MHz | 3,159 LUT4, 1,288 FF, 29 RAM blocks, 4 SPRAMs, 0 DSPs | 29.11, 29.35, 29.68, 29.95, 29.50 |

The first ECP5 design had a long RAM-to-gradient path. Seed 1 missed the target at 48.83 MHz. Registering the sums and absolute differences fixed that path in the repeated three-seed run. This experiment uses automatic IO placement. The VGA example has a specific connector map, generates an IceStorm image, and passed an independent 29.27 MHz icetime check on seed 4. The 300-period moving-shapes run reported zero drops or late overlays. Dense stripes, blocks and lattice patterns exceeded the FIFO budget and triggered the documented drop behavior. The display design is a separate board example. Do not use its timing for the five workloads.

No physical FPGA was connected. Sensor synchronization, electrical behavior, power and board timing require on-device checks. There was no Vivado or Vitis execution in this release.

## Reproducibility

Use the [tested dependency set](../requirements-verified.txt) and the Linux commands in the root README. `make platform` runs core checks and simulations. `make hardware` is the longer implementation pass. The [SDK](../sdk/) can also run one workload at a time. The static [interactive demo](index.html) uses recorded results. Its threshold and area controls recompute eight-connected regions in JavaScript using the measured edge map. They never start a remote synthesis job.

The default demo can be exported with `make showcase`. For a publication refresh after a default `make benchmark`, run `python demos/export.py --refresh` and review the staged images and metrics. With the Playwright Node package and Chromium installed, `node verification/viewer.cjs` tests both desktop and mobile widths. GitHub Pages can serve this directory from the main branch under /docs. The self-contained release HTML works offline.
