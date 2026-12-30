# Camera compression

[isp_jpeg_top.sv](isp_jpeg_top.sv) connects [isp_top](../../cores/camera-isp-3a/docs/spec.md) to [jpeg_enc_top](../../cores/jpeg-exact/docs/spec.md) on a single clock. A separate [software bridge](h264_bridge.py) encodes the same captured RGB pixels using the repository's H.264 integer model. The RTL data path ends at the JPEG byte stream.

## Run

From the repository root with Bash, Python 3.10+, NumPy, OpenCV, Verilator 5 with a C++20 toolchain, Make, FFmpeg and FFprobe on PATH, run

```sh
bash pipelines/compression/test.sh
```

The script builds in `build/compression/` using two compile jobs by default. Set `JOBS=1` to use one. [namespace.py](../../common/namespace.py) stages source files there to disambiguate shared module names. The first run also generates the ignored H.264 CAVLC tables and verifies their hashes. For offline operation, set `FFMPEG_H264_CAVLC_C` to the pinned source described in [the third-party notices](../../cores/h264-intra-rtl/THIRD_PARTY_NOTICES.md). No tracked files in the cores change.

| Output under `build/compression/` | Contents |
|---|---|
| `image.jpg`, `texture.jpg` | Complete RTL JPEG packets, 161×97, baseline 4:4:4, quality 82 |
| `isp.rgb` | Two consecutive accepted ISP frames unpacked into RGB24 |
| `isp.h264` | Two software-encoded Baseline IDR pictures, Annex B, CAVLC, QP 28 |
| `isp.recon.yuv` | Software encoder's displayed, deblocked YUV420P reconstruction |
| `metrics.json` | RTL simulation counts, sizes and separate H.264 verification results |

## RTL contract and test

- Assert synchronous `rst` for at least four rising edges. Keep video idle through setup. Configure both independent AXI4-Lite banks with the same width and height, each in 2…2048.
- The test uses RGGB RAW12 in `s_axis_tdata[11:0]`, SOF on `TUSER` and EOL on `TLAST`. It loads the three 4096-entry sRGB LUTs, writes ISP `CSC_MODE=1`, loads both JPEG quantization tables, then enables JPEG with `CTRL=5` and ISP with `CTRL=1`. Keep both configurations stable until the last file drains.
- Both cores use UG934 RGB with R in bits 23…16, B in 15…8 and G in 7…0. The ISP output skid buffer holds data and sidebands when the JPEG input stalls. The camera source must honor backpressure. The final `m_axis_tlast` marks byte 0xD9 of EOI.
- The [testbench](tb_compression.sv) streams a color chart and a seeded texture without resetting. It injects input gaps, output stalls, a 16,384-cycle hold during the second header and a hold on each final byte. It checks stable stalled beats, framing, AXI-Lite responses and counters, every RGB word and every JPEG byte against [integer model results](vectors.py). OpenCV independently decodes both JPEGs.
- The host reads the actual RGB24 capture, extends odd edges to 162×98, uses the [H.264 frontend model](../../cores/h264-intra-rtl/golden/frontend_model.py) for full-range BT.601 and horizontal subsampling, and the [integer encoder](../../cores/h264-intra-rtl/golden/h264_golden.py) for vertical subsampling, macroblock padding, SPS cropping and encoding. FFprobe checks dimensions, pixel format and key I pictures. Strict FFmpeg decode must equal every displayed Y, Cb and Cr reconstruction sample.

## Measured results

Verilator 5.020 checked 31,234 RGB words and 24,043 JPEG bytes (8,134 + 15,909) with zero mismatches. The 116,906 clocks reported in `cycles` span the first accepted RAW pixel through the second accepted JPEG EOI, inclusive. This includes all injected stalls and excludes setup, final register reads and software processing. Stalls count clocks with VALID high and READY low at each interface and can overlap. FFmpeg 7.1.5 matched all 47,628 samples in the 13,547-byte H.264 stream.

To repeat the Yosys 0.33 hierarchy and structural checks after the test, run

```sh
cd build/compression
yosys -p 'read_verilog -sv -Isrc/camera-isp-3a -Isrc/jpeg-exact src/camera-isp-3a/*.sv src/jpeg-exact/*.sv ../../pipelines/compression/isp_jpeg_top.sv; hierarchy -check -top isp_jpeg_top; proc; opt_clean; check -assert'
```

The tests establish RTL behavior on these two frames and an independent software decode. Board operation, clock closure, H.264 RTL integration and other encoding modes remain unverified here.
