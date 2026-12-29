#!/usr/bin/env bash
# Build the Verilator full-frame harness.
#   tb/verilator/build.sh [obj_dir] [extra verilator args...]
# e.g. tb/verilator/build.sh build/verilator/obj_cov --coverage-line
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
OBJ="${1:-$ROOT/build/verilator/obj}"; shift || true
mkdir -p "$OBJ"
cd "$ROOT"
verilator --cc --exe --build -O3 --x-assign fast --x-initial unique --assert \
  -Wno-fatal -Wno-lint -Wno-style -I$ROOT/rtl --top-module isp_top \
  -Mdir "$OBJ" -o Visp_top -j 2 \
  -CFLAGS "-O2 -std=c++17" "$@" \
  $ROOT/rtl/*.sv $ROOT/tb/verilator/harness.cpp > "$OBJ/build.log" 2>&1 || { tail -40 "$OBJ/build.log"; exit 1; }
echo "built $OBJ/Visp_top"
