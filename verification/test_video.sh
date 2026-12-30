#!/usr/bin/env bash
# A standalone, multi-frame AXI video check. Only Icarus Verilog is required.
set -euo pipefail
cd "$(dirname "$0")/.."
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
iverilog -g2012 -s tb_video -o "$work/video" pipelines/inspection/sobel_axis.sv verification/tb_video.sv
vvp "$work/video"
