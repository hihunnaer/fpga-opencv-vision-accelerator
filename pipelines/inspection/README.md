# Streaming edge inspection

`bash pipelines/inspection/test.sh` runs a synthesizable grayscale video pipeline. The [camera variant](../camera_inspection/) adds a RAW12 ISP. The [portable integration test](../../integration/) separately exercises the original HLS C++ kernel and compares its edge map with the same OpenCV oracle.

```text
gray8 → sobel_axis → registered two-entry buffer → ccl_top_rc → five words per box + footer
```

- A single clock and synchronous active-high reset cover the pipeline. The source holds each byte, SOF and EOL steady until VALID and READY. The top propagates backpressure all the way to the source.
- Program the CCL registers with the [C++17 helper](../../drivers/vision.hpp) and drive the same 11-bit width and height into the top. Both dimensions must be 3–1024. Keep them stable through the final footer handshake. Finish configuration before the first pixel. No input timeout is implemented.
- The first pixel sets TUSER. The last pixel of each row sets TLAST. An unexpected marker raises a sticky framing error and stops input. Discard every partial record and reset the pipeline, including its line state and control registers, before retrying.
- The 3×3 filter uses two line stores, one flush column and one flush row. The one-pixel border is zero. The interior is the saturated sum of absolute horizontal and vertical gradients. The output register holds data and all markers through stalls.
- The [recycling label engine](../../cores/ccl-blob-dv/docs/spec_rc.md) applies a strict greater-than threshold, 8-connectivity and a minimum area. The 32-bit output uses TLAST only on the second footer word. The 16-bit footer count saturates at 65,535. Read the full count at register 0x1C and discard frames marked as failed.

The simulator inserts input gaps and random sink stalls, then checks edge values, SOF/EOL, every box, pixel area and both coordinate sums. The default workload includes maximum row/column dimensions, a malformed EOL and 4,096 isolated bright points. The example reports cycles from the first post-configuration drive cycle to the final accepted footer, including all gaps, line drains, CCL initialization and output stalls. It writes the accepted edge pixels, CSV records, overlay and counters under `build/inspection/`.

```sh
python -m sdk inspection --input examples/board.png --threshold 192 --min-area 5
make video-test
```

The additional Icarus test continuously streams four consecutive frames through the Sobel filter. See the [implementation results](../../boards/) for a generic ECP5 route of the full grayscale chain.
