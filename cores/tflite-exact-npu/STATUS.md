# TFLite INT8 NPU v2.2

The default design uses an 8×8 weight-stationary systolic array (variant B). Six programs share one simulated hardware configuration, including MobileNetV2 and MobileNetV3-Small. Variant A uses a broadcast array.

## Archived v2.2 results

- The [release summary](reports/summary.json) records 68 of 68 checks passing. The run resumed twice. After compiler and test updates, the compile and simulation steps retained their earlier results. The model descriptors were byte-identical across those updates.
- MobileNetV3-Small produced 800 logits over 200 images with zero differences from TFLite BUILTIN_REF. [Performance measurements](reports/mbv3_perf.md) show 684,990 cycles per inference for variant B.
- Three ECP5 routing seeds reached 53.78, 53.14 and 56.56 MHz, all above the 50 MHz target.

These results describe the archived release. The checks use simulated memory and RTL. Physical FPGA and Vivado implementation results remain unverified.
