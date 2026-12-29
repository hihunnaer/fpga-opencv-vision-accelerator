#!/usr/bin/env bash
# Out-of-context Yosys synth_ecp5 of fbe_brief (MAX_W=1280) for PATCH=25 and 31.
# usage: syn/brief_only.sh [patch ...]     logs/netlists in build/syn/
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/build/syn"
mkdir -p "$OUT"
PATCHES="${*:-25 31}"
for P in $PATCHES; do
  yosys -q -l "$OUT/brief_p${P}.log" -p "
    read_verilog -sv -I$ROOT/rtl $ROOT/rtl/fbe_brief_linebuf.sv $ROOT/rtl/fbe_brief.sv
    chparam -set PATCH $P -set MAX_W 1280 fbe_brief
    synth_ecp5 -top fbe_brief -json $OUT/brief_p${P}.json
    tee -o $OUT/brief_p${P}_stat.txt stat
  "
  echo "== PATCH=$P =="
  grep -E 'Number of cells|LUT4|TRELLIS_FF|DP16KD|MULT18X18D|CCU2C|PFUMX|L6MUX21|TRELLIS_DPR16X4' "$OUT/brief_p${P}_stat.txt" || true
done
