# Verification record · 驗證紀錄

The [platform report](platform.md) covers the new end-to-end simulations, the VGA board flow and the ECP5 timing runs. The per-core sections below preserve the scope of the initial integration.

## Reproduce the suite checks

Run [the setup steps](../README.md#run-the-example) from a fresh checkout. The suite was checked with Python 3.12, GCC 14, GNU Make, Verilator 5.020, Icarus 12 and Yosys 0.33. The root environment uses OpenCV 5.1.0.95. Run `make verify` from the root. For the additional hardware and video checks, install Yosys, Icarus Verilog and FFmpeg, then run

```sh
make -C cores/streamdet test-requant
bash cores/h264-intra-rtl/scripts/host_verify_samples.sh
make -C cores/census-sgm-stereo verify-reports
```

The suite compiles one top at a time. Verilator's `--lint-only` resolves module connections and widths. It does not simulate input sequences or establish a maximum clock frequency. In the Sobel to CCL example the host simulation also runs the RTL with randomized stalls and compares complete records, independent of their output ordering.

The platform release passed **104 root tests** and **12 integration tests**. The additional video and DMA fixtures checked 7,844 and 8,270 pixels respectively. The platform now includes the recycling top for a total of **15 tops across 11 RTL cores**. The 480×320 example produced 114 records and the bounding-box image matched the checked-in example byte for byte.

## Scope of the checks

The following commands run **inside the named core directory** with that core's prerequisites. Use an isolated checkout and follow its README. Several native Makefiles rewrite reports, and the projects require different Python packages. The suite archive preserves release reports separately from integration test output.

| Core | Checks used for integration | Archived measurements and limits |
|---|---|---|
| Sobel | Host testbench, seven fixed vectors, malformed frames, random inputs through 1080p and the circuit-board demo | [HLS estimates and original co-simulation](sobel.md#hardware-results-and-limits) |
| CCL | [Cross-core simulation](../integration/) with five threshold/area cases. Checked frame markers, overflow handling and both versions with `make lint v2_lint` | [v2.1](../cores/ccl-blob-dv/STATUS.md) has one unmet toggle-coverage target |
| Camera ISP | `make regmap lint unit` and CSI-2 top elaboration. The image window test covered 837 frames and the ISP top matched on both frames | [v2.6](../cores/camera-isp-3a/STATUS.md). Optional VCX bits are inferred and remain disabled by default |
| Stereo | `make verify-reports smoke` checks archived evidence, then runs reference models, lint and 163 RTL frames. With the additional error, register, miss, fuzz and full suites, 1,277 frames and 1,990,216 pixels matched | [v2.0](../cores/census-sgm-stereo/STATUS.md). Two of three II=2 placement seeds met 50 MHz |
| dToF | Top-level lint and `make data golden_selftest cocotb_top verilator_regress`. The 552 runs compared 814,863 depth words with zero mismatches | [v1.4](../cores/dtof-depth-engine/STATUS.md) |
| FAST and BRIEF | Golden-model self-check, quick FAST and four-lane matcher tests and lint of the integrated v3 top | [v3.0](../cores/fast-brief-engine/STATUS.md). Two-bit indices use explicit zero extension in this tree |
| ArUco | `make lint athresh-test fp64-test` includes six thresholding seeds, 1,533,276 FP64 multiplies and 300,390 conversions | [v2](../cores/aruco-exact/STATUS.md) |
| Haar | `make rom hwmodel lint` with OpenCV 4.14.0.94 | [v1.0](../cores/haar-exact/STATUS.md) |
| TFLite NPU | `make data lint-ok unit-log` with a separate virtual environment. Six unit tests and all 73 packed-tap cases passed on variant B | [v2.2](../cores/tflite-exact-npu/STATUS.md) |
| StreamDet | Signed saturation proofs and pre/post-synthesis simulation, ONNX cross-check and detection scoring. All 62 system simulations passed across F16 and F4 | [Corrected design](../cores/streamdet/PUBLIC_STATUS.md). Use fresh implementation results for the corrected output stage |
| JPEG | `make data golden lint unit`, checked every build status file for zero. 307 image comparisons and 110 additional 4:2:0 comparisons passed | [v4.2](../cores/jpeg-exact/STATUS.md) |
| H.264 | `make lint unit-cavlc unit-tq` and native FFmpeg 7.1.5 reconstruction of 23 frames in five streams | [v2.1](../cores/h264-intra-rtl/STATUS.md). The optional JM decoder was not run |

## How to interpret results

The release reports describe specific source revisions, tool versions, devices, clocks and seeds. The integration pass does not repeat every core's complete synthesis, formal proof and place-and-route campaign. To regenerate those measurements, follow the per-core instructions, use the same seeds and compare all runs, including missed timing targets. Vivado, Vitis HLS and physical-board execution were not part of this integration pass.

本次整合測試涵蓋個別 RTL 頂層檢查、功能測試及 Sobel 與 CCL 的軟體串接模擬。各核心的歷史報告對應當時的版本、工具、目標晶片與亂數種子，仍保留未達標項目。若需重新產生整套時序、合成與形式驗證報告，請依各目錄的說明使用獨立環境。這次沒有執行 Vivado、Vitis HLS 或實體開發板測試。
