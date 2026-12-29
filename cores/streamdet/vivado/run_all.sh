#!/usr/bin/env bash
# *** 尚未執行 / NOT YET RUN — run on a Vivado host with Vivado 2024.1 in PATH. ***
# Compares DSP48 vs LUT multipliers at F=2 and F=4 on xc7z020clg400-1.
# (The spec asked for F=1, but F=1 gives L1 fold=1, which sd_conv_core rejects at
#  elaboration; F=2 is the most parallel supported point. See STATUS.md 待決定.)
set -euo pipefail
cd "$(dirname "$0")/.."
make gen GEN_FS=2      # F=4/F=16 tops are committed; F=2 must be generated first
for F in 4 2; do
  for MUL in lut dsp; do
    vivado -mode batch -nojournal -nolog -source vivado/build.tcl -tclargs $F $MUL
  done
done
cat build/vivado_F*_*/summary.csv | sort -u
