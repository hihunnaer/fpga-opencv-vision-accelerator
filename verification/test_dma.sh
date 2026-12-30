#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
iverilog -g2012 -s tb_dma -o "$work/dma" drivers/dma_to_video.sv verification/tb_dma.sv
vvp "$work/dma"
