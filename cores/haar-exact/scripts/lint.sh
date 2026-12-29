#!/bin/bash
# G6 static checks: verilator --lint-only -Wall on several parameter sets (must be silent),
# Icarus elaboration, and (in syn/) yosys `check -assert` + latch scan.
set -e
cd "$(dirname "$0")/.."
mkdir -p build/reports
RTL="rtl/haar_ram.sv rtl/haar_rsqrt.sv rtl/haar_engine.sv rtl/haar_rom.sv rtl/haar_wq.sv rtl/haar_producer.sv rtl/haar_csr.sv rtl/haar_top.sv"
OUT=build/reports/lint.txt
: > $OUT
fail=0
for cfg in "4 2 320 240 13" "2 2 320 240 13" "1 2 320 240 13" "4 1 320 240 13" "1 1 320 240 13" "4 2 640 480 14"; do
  set -- $cfg
  if verilator --lint-only -Wall -Irtl -Irtl/gen --top-module haar_top \
      -GNENG=$1 -GNCOPY=$2 -GMAX_W=$3 -GMAX_H=$4 -GCOEF_AW=$5 $RTL > build/lint_tmp.txt 2>&1 \
      && [ ! -s build/lint_tmp.txt ]; then
    echo "verilator -Wall NENG=$1 NCOPY=$2 MAX=$3x$4: clean" >> $OUT
  else
    echo "verilator -Wall NENG=$1 NCOPY=$2 MAX=$3x$4: WARNINGS" >> $OUT
    cat build/lint_tmp.txt >> $OUT
    fail=1
  fi
done
if iverilog -g2012 -o build/iv_elab -Irtl -Irtl/gen -s haar_top $RTL > build/lint_tmp.txt 2>&1; then
  echo "iverilog -g2012 elaboration: clean" >> $OUT
else
  echo "iverilog -g2012 elaboration: FAILED" >> $OUT; cat build/lint_tmp.txt >> $OUT; fail=1
fi
cat $OUT
exit $fail
