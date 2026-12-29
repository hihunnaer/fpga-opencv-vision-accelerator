#!/usr/bin/env bash
# Periphery regression: lint (Verilator -Wall, Yosys check -assert), cocotb/Icarus tests,
# Verilator SVA bench. Run from anywhere; exits non-zero on any failure.
#   tb/cocotb/periph/run_all.sh          unit benches (~30 s)
#   tb/cocotb/periph/run_all.sh --all    + generated-top smoke tests F16/F4 (~5 min)
set -uo pipefail
cd "$(dirname "$0")/../../.."
mkdir -p build          # review round 2, N6: logs go to build/ (clean checkout has none)
fail=0
MODS="sd_fifo sd_in_stage sd_maxpool2 sd_peak sd_det_fmt sd_axil_csr"

echo "=== verilator --lint-only -Wall"
for m in $MODS; do
  if verilator --lint-only -Wall -Irtl "rtl/$m.sv" --top-module "$m" > "build/lint_$m.log" 2>&1; then
    echo "  $m: clean"
  else
    echo "  $m: FAIL"; cat "build/lint_$m.log"; fail=1
  fi
done

echo "=== yosys proc; check -assert"
for m in $MODS; do
  srcs="rtl/$m.sv"; [ "$m" = sd_det_fmt ] && srcs="rtl/sd_fifo.sv $srcs"
  if yosys -q -p "read_verilog -sv $srcs; hierarchy -check -top $m; proc; check -assert" > "build/yosys_$m.log" 2>&1; then
    echo "  $m: clean"
  else
    echo "  $m: FAIL"; cat "build/yosys_$m.log"; fail=1
  fi
done

echo "=== generated tops (lint/check; conv-engine warnings belong to RTL-A and are only listed)"
for g in rtl/generated/*/streamdet_top.sv; do
  [ -f "$g" ] || continue
  verilator --lint-only -Wall -Irtl "$g" rtl/sd_*.sv --top-module streamdet_top > build/lint_top.log 2>&1
  own=$(grep -E "^%(Warning|Error)-" build/lint_top.log | grep -vE "rtl/sd_conv|rtl/sd_ram_sdp|rtl/sd_rom" || true)
  other=$(grep -cE "^%Warning-.*rtl/sd_(conv|ram_sdp|rom)" build/lint_top.log || true)
  if [ -n "$own" ]; then echo "  $g: FAIL"; echo "$own"; fail=1; else echo "  $g: verilator clean (conv-engine warnings: $other)"; fi
  if yosys -q -p "read_verilog -sv $(ls rtl/sd_*.sv | tr '\n' ' ') $g; hierarchy -check -top streamdet_top; proc; check -assert" > build/yosys_top.log 2>&1; then
    echo "  $g: yosys check clean"
  else
    echo "  $g: yosys FAIL"; tail -5 build/yosys_top.log; fail=1
  fi
done

echo "=== cocotb (Icarus)"
python3 tb/cocotb/periph/run_periph.py "$@" || fail=1
grep -h "RESULT" build/periph/*/sim.log 2>/dev/null | sed 's/.*RESULT/  /'

echo "=== Verilator SVA bench"
if tb/sva/run_sva.sh > build/sva_run.log 2>&1; then
  echo "  $(grep 'SVA PASS' build/sva_run.log)"
else
  echo "  SVA FAIL"; tail -20 build/sva_run.log; fail=1
fi

[ $fail -eq 0 ] && echo "ALL PERIPHERY CHECKS PASSED" || echo "PERIPHERY CHECKS FAILED"
exit $fail
