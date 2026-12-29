#!/usr/bin/env bash
# Static checks of the --overlay top (docs/overlay.md): verilator --lint-only -Wall on
# rtl/generated/F<F>_ovl/streamdet_top.sv (and its synthesis wrapper syn/streamdet_ovl_syn_top.sv),
# the overlay modules on their own, and yosys hierarchy -check; proc; check -assert.
#   syn/static_checks_ovl.sh [F...]   (default: every rtl/generated/F*_ovl). Exit != 0 if not clean.
set -uo pipefail
cd "$(dirname "$0")/.."
mkdir -p build/static
fail=0
RTL=$(ls rtl/sd_*.sv | tr '\n' ' ')
FS=${*:-$(ls -d rtl/generated/F*_ovl 2>/dev/null | sed -E 's#.*/F([0-9]+)_ovl#\1#')}
chk() {   # name, log, command...
  local name=$1 log=$2; shift 2
  "$@" > "$log" 2>&1; local rc=$?
  local n; n=$(grep -ciE "^%(Warning|Error)|warning|error" "$log")
  if [ $rc -eq 0 ] && [ "$n" = 0 ]; then echo "| $name | clean (0 warnings) | $log |"; else echo "| $name | **FAIL** (rc=$rc, $n messages) | $log |"; fail=1; fi
}
echo "| check | result | log |"
echo "|---|---|---|"
chk "verilator -Wall sd_overlay" build/static/lint_sd_overlay.log \
  verilator --lint-only -Wall -Irtl rtl/sd_overlay.sv rtl/sd_fifo.sv rtl/sd_ram_sdp.sv --top-module sd_overlay
chk "verilator -Wall sd_ovl_progress" build/static/lint_sd_ovl_progress.log \
  verilator --lint-only -Wall rtl/sd_ovl_progress.sv --top-module sd_ovl_progress
for F in $FS; do
  G=rtl/generated/F${F}_ovl/streamdet_top.sv
  for top in streamdet_top streamdet_ovl_syn_top; do
    chk "verilator -Wall F=${F}_ovl $top" build/static/lint_F${F}_ovl_$top.log \
      verilator --lint-only -Wall -Irtl tb/cocotb/conv/conv_lint.vlt $G $RTL syn/streamdet_ovl_syn_top.sv --top-module $top
  done
  chk "yosys hierarchy -check; proc; check -assert F=${F}_ovl" build/static/yosys_F${F}_ovl.log \
    yosys -q -p "read_verilog -sv $RTL $G syn/streamdet_ovl_syn_top.sv; hierarchy -check -top streamdet_ovl_syn_top; proc; check -assert"
done
exit $fail
