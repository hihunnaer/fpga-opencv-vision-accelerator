# StreamDet

[繁體中文](README.zh-TW.md) · [Verification status](PUBLIC_STATUS.md) · [Interface and arithmetic contract](docs/contract.md)

StreamDet is a SystemVerilog CNN object detector for AXI4-Stream video. A five-layer integer pipeline consumes grayscale pixels in raster order, keeps line buffers on chip and emits one 64-bit packet per detection plus a frame footer. The 14-channel head predicts class, box size and sub-cell center offsets. AXI4-Lite registers control the dimensions and score threshold.

![Example detections decoded from a simulated video stream](docs/img/demo_frame.png)

The simulation above uses synthetic scenes containing MNIST digits. The model results describe that task only. The [verification record](PUBLIC_STATUS.md) distinguishes simulations, equivalence checks and FPGA implementation results.

## Try the hardware checks

Run all commands from this directory. The two head configurations can be verified without a Python environment, model downloads or an FPGA board. Use Bash, GNU Make, Yosys and Icarus Verilog.

```sh
make test-requant
make test-requant-exhaustive
```

The second command also sweeps every accumulator code against every multiplier in the nano head ROM. With Verilator installed, run `make static static-ovl` for the base and overlay top-level checks.

## Reproduce the model and system tests

Use Python 3.12 on Linux. The system simulation requires Verilator, GNU Make and a C++17 compiler. The model weights and generated RTL are included. Run in a disposable copy if you want to keep the bundled reports unchanged.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
make test-py
make fetch-mnist
make FAST=1 data onnx eval gen
make test-sys J=2
make demo
```

`make fetch-mnist` uses npm once, checks the image and label arrays against fixed SHA-256 digests, and keeps them outside version control. See [data sources and terms](THIRD_PARTY_NOTICES.md). The digit model uses 8,000 digit instances for training and a disjoint set of 2,000 for test scenes. To retrain, install CPU PyTorch separately and run `make train export`.

## Designs

| Top under [rtl/generated](rtl/generated) | Inputs and implementation | Reproduction |
|---|---|---|
| F16, F4 | 128×128 digit scenes, 16 or 4 clocks per input pixel | `make gen test-sys` |
| F2, F8 | Additional folding factors | `make gen FS="2 8"` |
| F4_ovl, F16_ovl | Video overlay with an additional annotated RGB stream | [Overlay](docs/overlay.md) |
| F4_320 | 320×240 geometric shapes | `make data-shapes gen-shapes test-shapes` |
| F4_pcb | Paired 256×256 reference and inspection images | [PCB inspection](reports/pcb.md) |
| nano | Four layers, one MAC per layer, shared detection format | [iCE40 variant](docs/nano.md) |

The standard design folds the dot products within each layer. Three pooling stages reduce the downstream pixel rate by a factor of 64. See the [convolution design](docs/conv_engine.md), [FIFO sizing](docs/fifo_sizing.md), [system test matrix](docs/verification.md) and [formal properties](docs/formal.md).

[MIT license](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)
