#!/usr/bin/env bash
# Icarus run of tb/nano/tb_nano_wrap.sv (iCE40 pin wrapper around the generated nano top).
#   tb/nano/run_wrap.sh [gen_dir]     (default rtl/generated/nano) -> build/nano_wrap/
set -euo pipefail
cd "$(dirname "$0")/../.."
GEN=${1:-rtl/generated/nano}
OUT=build/nano_wrap
mkdir -p "$OUT"
F=$(python3 -c "import json; print(json.load(open('$GEN/params.json'))['F'])")
SRCS="$(ls rtl/sd_*.sv | grep -v overlay | grep -v ovl_progress | tr '\n' ' ')"
iverilog -g2012 -o "$OUT/sim" -s tb_nano_wrap tb/nano/tb_nano_wrap.sv syn/nano_ice40_top.sv "$GEN/streamdet_top.sv" $SRCS
vvp -n "$OUT/sim" +F=$F | tee "$OUT/run.log" | tail -20
grep -q "WRAP TEST PASS" "$OUT/run.log"
