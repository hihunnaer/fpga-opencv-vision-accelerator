#!/usr/bin/env bash
# Unit tests for the window path (rtl/win5.sv, rtl/dpc.sv, rtl/demosaic.sv):
# lint (Verilator -Wall, Yosys check, Icarus parse), Verilator harness build,
# randomized bit-exact checks vs numpy / golden/isp_ref.py.
# Writes reports/gates/unit_window.json. Exits non-zero on any failure.
# usage: tb/unit/run_unit_window.sh [--quick]
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
PY="${PY:-$ROOT/.venv/bin/python}"
B="$ROOT/build/unit_window"
mkdir -p "$B"

echo "== lint"
for m in win5 dpc demosaic; do
  verilator --lint-only -Wall "rtl/$m.sv"
  yosys -q -p "read_verilog -sv rtl/$m.sv; hierarchy -top $m; proc; check -assert" > "$B/yosys_$m.log"
  iverilog -g2012 -o /dev/null "rtl/$m.sv" 2> "$B/iverilog_$m.log" || { cat "$B/iverilog_$m.log"; exit 1; }
done

echo "== build"
verilator --cc --exe --build -j 2 -O2 --assert -Wno-fatal --x-assign unique --x-initial unique \
  -Mdir "$B/obj" --top-module tb_window_top \
  tb/unit/tb_window_top.sv rtl/win5.sv rtl/dpc.sv rtl/demosaic.sv "$ROOT/tb/unit/tb_window.cpp" \
  -CFLAGS "-O2" > "$B/build.log" 2>&1 || { tail -40 "$B/build.log"; exit 1; }

echo "== run"
"$PY" tb/unit/run_window.py "$B/obj/Vtb_window_top" "$B/run" "$@"
