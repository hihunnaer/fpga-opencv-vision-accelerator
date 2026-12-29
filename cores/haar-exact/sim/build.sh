#!/bin/bash
# Build the Verilator model of haar_top.
# usage: sim/build.sh <outdir> [NENG] [NCOPY] [MAX_W] [MAX_H] [COEF_AW] [extra verilator flags...]
set -e
cd "$(dirname "$0")/.."
OUT=${1:-build/vl_default}
NENG=${2:-4}
NCOPY=${3:-2}
MW=${4:-320}
MH=${5:-240}
CAW=${6:-13}
shift 6 2>/dev/null || shift $#
RTL="rtl/haar_ram.sv rtl/haar_rsqrt.sv rtl/haar_engine.sv rtl/haar_rom.sv rtl/haar_wq.sv rtl/haar_producer.sv rtl/haar_csr.sv rtl/haar_top.sv"
mkdir -p "$OUT"
verilator --cc --exe --build -j 2 -O3 --x-assign fast --x-initial fast \
  -Wno-fatal -Wno-WIDTHEXPAND -Wno-WIDTHTRUNC -Wno-UNUSEDSIGNAL -Wno-UNUSEDPARAM \
  -Irtl -Irtl/gen --top-module haar_top -Mdir "$OUT" \
  -GNENG=$NENG -GNCOPY=$NCOPY -GMAX_W=$MW -GMAX_H=$MH -GCOEF_AW=$CAW \
  -GROM_FILE="\"$(pwd)/rtl/gen/cascade_rom.hex\"" \
  "$@" $RTL $(pwd)/sim/tb_top.cpp -o Vhaar_top > "$OUT/build.log" 2>&1 || { tail -30 "$OUT/build.log"; exit 1; }
echo "built $OUT/Vhaar_top"
