"""One-shot ML pipeline: data -> train -> export -> onnx_check -> evaluate.

  PYTHONPATH=python python3 -m streamdet.pipeline            # full (trains, ~15-20 min on 4 CPUs)
  FAST=1 PYTHONPATH=python python3 -m streamdet.pipeline     # no training / export: uses the
                                                              # committed model/streamdet_int.{npz,json}
Extra args after `--` are not supported; run the single steps for options.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time


def step(name, args):
    t = time.time()
    print(f"== {name}: {' '.join(args)}", flush=True)
    subprocess.run([sys.executable, "-m"] + args, check=True)
    print(f"== {name} done in {time.time() - t:.1f}s", flush=True)


def main():
    fast = os.environ.get("FAST", "0") not in ("", "0")
    step("data", ["streamdet.data"])
    step("data-sizes", ["streamdet.data", "--sizes", "16x16,128x64", "--count", "32"])
    if not fast:
        step("train", ["streamdet.train"])
        step("export", ["streamdet.export"])
    step("onnx_check", ["streamdet.onnx_check"])
    try:
        import torch  # noqa: F401
        ev = ["streamdet.evaluate"]
    except ImportError:
        ev = ["streamdet.evaluate", "--no-torch"]
    step("evaluate", ev)


if __name__ == "__main__":
    main()
