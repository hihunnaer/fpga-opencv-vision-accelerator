# Quantized PCB defect detection

Run `python -m sdk detection` to generate a synthetic board pair (seed 524), transmit one 16-bit pixel pair every four clocks and compare every output word and TLAST with the integer model. The [F4 PCB detector](../../cores/streamdet/rtl/generated/F4_pcb/) consumes reference pixels in bits 7–0 and inspected pixels in bits 15–8. It uses the shipped network and threshold. No training or external dataset is required.

```sh
python -m sdk detection --pair reference.png test.png
```

Provide two registered 256×256 images. The reader converts each to 8-bit grayscale. The application writes the two inputs, an overlay, signed scores, box coordinates and metrics in `build/detection/`. Scores are integer logits. The default example checks the class and center-distance metric on the synthetic pair. For custom inputs the reference check verifies computation only. It cannot determine the correct defects without annotations.

The reported clock interval includes reset, register programming, all transfers, a 2,000-cycle drain and the final status reads in the existing capture driver. Its output is always ready. Separate [StreamDet regressions](../../cores/streamdet/PUBLIC_STATUS.md) exercise stalled traffic. This measurement is specific to the F4 PCB variant.

[Net-W and Haar](../classification/) run as separate alternatives with their own reference fixtures.
