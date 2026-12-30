# Host SDK

Run from the repository root in an activated Python environment. The SDK builds Verilator models and runs the same checked workloads used in CI. It has no dependency on a live FPGA. Keep one job per workload in a checkout because a new run replaces that workload's outputs.

```python
from sdk import WORKLOADS, run, metrics

print(list(WORKLOADS))
result = run("inspection", image="examples/board.png", threshold=127, min_area=10)
print(result["blobs"], result["peak_live"])
print(metrics("inspection")["cycles"])
```

`run("detection", pair=("ref.png", "test.png"))` accepts two aligned 256×256 images. The localization, stereo and codec simulations use deterministic built-in test vectors. The CLI accepts the same five workload names as the Python API. Use `python -m sdk list` to see them or `python -m sdk all` for one verified run of each.

Each command validates the output before returning. A nonzero exit status indicates a build, simulation or reference failure. The API raises `ValueError` for invalid options and `subprocess.CalledProcessError` for a failed job. `metrics(name)` loads the last available JSON. A file left by an older run is never evidence that a new run passed.

All pipelines report positive integer width, height, frames and cycles. See [measurement scope](../docs/platform.md) for clock boundaries. The [C++17 control adapter](../drivers/vision.hpp) accepts a register-write callback, as demonstrated in the [inspection simulator](../pipelines/inspection/sim.cpp).
