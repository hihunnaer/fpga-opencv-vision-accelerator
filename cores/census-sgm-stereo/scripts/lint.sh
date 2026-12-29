#!/usr/bin/env bash
# verilator -Wall (6 D/PATHS configurations + II=2, 7x7, D=128, LR/sub-pixel) + yosys check -assert + no-latch check.
set -uo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd); cd "$ROOT"
RTL="rtl/sdp_ram.sv rtl/sdp_banked.sv rtl/min_tree.sv rtl/argmin_tree.sv rtl/census5x5.sv rtl/census_win.sv rtl/cost_unit.sv rtl/path_h.sv rtl/path_diag.sv rtl/post_wta.sv rtl/sgm_core.sv rtl/median3x3.sv rtl/axil_regs.sv rtl/frame_guard.sv rtl/sgm_top.sv"
mkdir -p build reports
OUT=reports/lint.txt; : > $OUT; FAIL=0
for D in 16 32 64; do for P in 3 4; do
  if verilator --lint-only -Wall -Irtl -GD=$D -GPATHS=$P --top-module sgm_top rtl/lint_waivers.vlt $RTL >> $OUT 2>&1; then
    echo "verilator -Wall D=$D PATHS=$P: clean" | tee -a $OUT
  else echo "verilator -Wall D=$D PATHS=$P: WARNINGS" | tee -a $OUT; FAIL=1; fi
done; done
for X in "-GII=2" "-GCENSUS_R=3" "-GCENSUS_R=3 -GD=128" "-GD=128" "-GLRU=1 -GSUBPIX=1"; do
  if verilator --lint-only -Wall -Irtl $X --top-module sgm_top rtl/lint_waivers.vlt $RTL >> $OUT 2>&1; then
    echo "verilator -Wall $X: clean" | tee -a $OUT
  else echo "verilator -Wall $X: WARNINGS" | tee -a $OUT; FAIL=1; fi
done
if verilator --lint-only -Wall -Irtl --top-module pnr_wrapper rtl/lint_waivers.vlt $RTL rtl/pnr_wrapper.sv >> $OUT 2>&1; then
  echo "verilator -Wall pnr_wrapper: clean" | tee -a $OUT; else echo "verilator -Wall pnr_wrapper: WARNINGS" | tee -a $OUT; FAIL=1; fi
# v2.0: rectification front end + full pipeline
RTL2="$RTL rtl/axis_fifo2.sv rtl/rect_line_buf.sv rtl/rect_mapgen.sv rtl/rect_core.sv rtl/rect_regs.sv rtl/stereo_top.sv"
for X in "-GD=64" "-GRECT_ONLY=1" "-GRECT_ONLY=1 -GG=5" "-GRECT_ONLY=1 -GLOGN=6" "-GII=2"; do
  if verilator --lint-only -Wall -Irtl $X --top-module stereo_top rtl/lint_waivers.vlt $RTL2 >> $OUT 2>&1; then
    echo "verilator -Wall stereo_top $X: clean" | tee -a $OUT
  else echo "verilator -Wall stereo_top $X: WARNINGS" | tee -a $OUT; FAIL=1; fi
done
if verilator --lint-only -Wall -Irtl --top-module pnr_wrapper_v2 rtl/lint_waivers.vlt $RTL2 rtl/pnr_wrapper_v2.sv >> $OUT 2>&1; then
  echo "verilator -Wall pnr_wrapper_v2: clean" | tee -a $OUT; else echo "verilator -Wall pnr_wrapper_v2: WARNINGS" | tee -a $OUT; FAIL=1; fi
if yosys -q -l build/yosys_check_rect.log -p "read_verilog -sv -Irtl $RTL2; chparam -set RECT_ONLY 1 stereo_top; hierarchy -check -top stereo_top; proc; check -assert; select -assert-none t:\$dlatch t:\$adlatch t:\$dlatchsr t:\$_DLATCH*; opt; check -assert" > /dev/null 2>&1; then
  echo "yosys check -assert + no latches stereo_top RECT_ONLY: clean" | tee -a $OUT
else echo "yosys check stereo_top: FAILED (see build/yosys_check_rect.log)" | tee -a $OUT; FAIL=1; fi
for D in 16 64; do
  if yosys -q -l build/yosys_check_D$D.log -p "read_verilog -sv -Irtl $RTL; chparam -set D $D sgm_top; hierarchy -check -top sgm_top; proc; check -assert; select -assert-none t:\$dlatch t:\$adlatch t:\$dlatchsr t:\$_DLATCH*; opt; check -assert" > /dev/null 2>&1; then
    echo "yosys check -assert + no latches D=$D: clean" | tee -a $OUT
  else echo "yosys check D=$D: FAILED (see build/yosys_check_D$D.log)" | tee -a $OUT; FAIL=1; fi
done
exit $FAIL
