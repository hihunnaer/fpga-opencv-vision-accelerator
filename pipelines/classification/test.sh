#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
export PYTHONDONTWRITEBYTECODE=1 NPU_COLS=8 NPU_VARIANT=A
out="$PWD/build/classification"
mkdir -p "$out"
make -f cores/tflite-exact-npu/mk/rtl.mk sim-build VBUILD="$out/vnpu" VARIANT=A COLS=8 \
    VFLAGS='--cc --exe --build -O3 --x-assign fast --x-initial fast -j 2 -CFLAGS "-O2 -std=c++17" --top-module npu_top' \
    > "$out/npu-build.log" 2>&1 || { tail -40 "$out/npu-build.log" >&2; exit 1; }
bash cores/haar-exact/sim/build.sh "$out/vhaar" 2 2 320 240 13
python3 pipelines/classification/verify.py
