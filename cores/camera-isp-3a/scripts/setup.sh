#!/bin/bash
# One-time toolchain + data setup (see README "Reproduce").
set -e
cd "$(dirname "$0")/.."
if [ "$(id -u)" = 0 ]; then
  apt-get update && apt-get install -y yosys iverilog verilator nextpnr-ecp5 fpga-trellis z3 gtkwave git make g++ python3-venv python3-dev
fi
[ -d .venv ] || python3 -m venv .venv
. .venv/bin/activate
pip install --upgrade pip
pip install numpy scipy opencv-python-headless==5.1.0.95 scikit-image scikit-learn matplotlib imageio pyyaml cocotb==2.1.0 cocotb-test yowasp-yosys
pip install colour-demosaicing || echo "colour-demosaicing optional, skipped"
if [ ! -x tools/sby/bin/sby ]; then
  git clone --depth 1 -b yosys-0.33 https://github.com/YosysHQ/sby tools/src/sby
  make -C tools/src/sby install PREFIX=$PWD/tools/sby
fi
if [ ! -d data/ext/Infinite-ISP ]; then
  git clone --depth 1 --filter=blob:none --sparse https://github.com/10x-Engineers/Infinite-ISP data/ext/Infinite-ISP \
   && git -C data/ext/Infinite-ISP sparse-checkout set in_frames/normal config \
   || echo 'WARNING: real RAW clone failed: run "make all SYNTHETIC_ONLY=1" for an explicitly synthetic-only run'
fi
