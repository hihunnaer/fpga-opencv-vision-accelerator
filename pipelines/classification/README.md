# Classification and detection with RTL

Run two independent Verilator examples from the repository root. [Net-W](../../cores/tflite-exact-npu/README.md) classifies a wafer map. [Haar](../../cores/haar-exact/README.md) locates faces and returns bounding boxes. Each example uses its original core, driver and test harness.

```sh
bash pipelines/classification/test.sh
```

The normal run uses Python 3.10+, NumPy, OpenCV, GNU Make, Verilator 5 and a C++17 compiler. It runs offline and writes results to `build/classification/metrics.json`. Both RTL builds use up to two compile jobs. The examples are deterministic smoke tests. They do not establish general accuracy, throughput or board timing.

## What gets checked

**Wafer defects.** The [core's generator](../../cores/tflite-exact-npu/golden/wafer_gen.py) produces nine 28×28 inputs, one per class, using each class index as the seed. The test checks the model and input hashes, reads weights and biases from the original `net_w.tflite` using a frozen tensor layout, and compiles the five layers into the accelerator's descriptor and memory files. It compares both the integer model and the variant A RTL to TensorFlow Lite `BUILTIN_REF` outputs in [npu.json](npu.json). The Verilator driver injects input gaps and output stalls. It reads the five performance counters after the last image.

**Face detection.** The 2-engine, 2-copy RTL processes the repository's [96×72 grayscale board example](../../cores/haar-exact/board/ulx3s/gen/img_96x72.hex) and a constant 127 image of the same size. See [image and cascade notices](../../cores/haar-exact/THIRD_PARTY_NOTICES.md). The driver checks AXI framing and compares ordered raw rectangles and grouped boxes against [haar.json](haar.json), generated with OpenCV `detectMultiScale` at scale factor 1.1 and minNeighbors 0 and 3. If the installed OpenCV includes the matching cascade XML and API, the test also checks live OpenCV results, the Python window model and hardware statistics. The `live_opencv` field indicates which path ran. OpenCV 5.1.0 in the tested environment lacked the legacy classifier.

| Verilator 5.020 run | Result |
|---|---|
| Net-W | All 81 signed logits and 9 classes matched. The five layer counters summed to 7,979 clocks. The nine-image simulation took 88,002 clocks including stream gaps, stalls and performance reads. |
| Haar | 17 accepted windows grouped to one box at (29, 16), size 55×55. The flat negative produced no detections. The simulation took 509,460 clocks including configuration. Both the fixture-only and live checks passed. |

The counters belong to separate simulations. The NPU harness also runs register and framing checks outside the measured nine-image interval.

## Regenerate references

Only refresh a reference when intentionally changing its inputs or oracle. Each command rewrites one JSON file. The files record SHA-256 digests for the original model or XML and each input set. They contain no photos, cascade XML or copies of model weights.

- With Python 3.12 and `tensorflow-cpu==2.22.0`, run `python3 pipelines/classification/fixtures.py npu`. This uses the core's parser to locate unique tensor payloads and its TensorFlow Lite reference runner to compute the expected logits.
- With Python 3.12 and `opencv-python-headless==4.14.0.94`, run `python3 pipelines/classification/fixtures.py haar`. This uses the package's `haarcascade_frontalface_default.xml` in a single OpenCV thread.

Review the fixture changes and rerun the RTL test. The offsets in `npu.json` apply only to the exact binary identified by its model hash.
