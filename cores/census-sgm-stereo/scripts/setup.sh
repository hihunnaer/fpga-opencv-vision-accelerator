#!/usr/bin/env bash
# Toolchain setup (Ubuntu 24.04). Only system packages need elevated privileges.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd); cd "$ROOT"
if ! command -v yosys >/dev/null || ! command -v nextpnr-ecp5 >/dev/null; then
  apt=()
  if (( EUID != 0 )); then apt=(sudo); fi
  "${apt[@]}" apt-get update
  "${apt[@]}" apt-get install -y yosys iverilog verilator nextpnr-ecp5 fpga-trellis z3 git make g++ python3-venv python3-dev
fi
[ -d .venv ] || python3 -m venv .venv
. .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt matplotlib imageio cocotb==2.1.0 cocotb-test yowasp-yosys
if [ ! -x tools/sby/bin/sby ]; then
  mkdir -p tools/src
  [ -d tools/src/sby ] || git clone --depth 1 -b yosys-0.33 https://github.com/YosysHQ/sby tools/src/sby
  make -C tools/src/sby install PREFIX="$ROOT/tools/sby"
fi
