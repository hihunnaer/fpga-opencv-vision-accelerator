#!/bin/bash
# Yosys synthesis of haar_top for ECP5.
# usage: syn/synth.sh <outdir> [NENG] [NCOPY] [MAX_W] [MAX_H] [COEF_AW]
set -e
cd "$(dirname "$0")/.."
OUT=${1:-build/syn_e4c2}
NENG=${2:-4}
NCOPY=${3:-2}
MW=${4:-320}
MH=${5:-240}
CAW=${6:-13}
mkdir -p "$OUT"
ROM="$(pwd)/rtl/gen/cascade_rom.hex"
RTL="rtl/haar_ram.sv rtl/haar_rsqrt.sv rtl/haar_engine.sv rtl/haar_rom.sv rtl/haar_wq.sv rtl/haar_producer.sv rtl/haar_csr.sv rtl/haar_top.sv"
cat > "$OUT/synth.ys" <<EOF
read_verilog -defer -sv -DSYNTHESIS -Irtl -Irtl/gen $RTL
hierarchy -top haar_top -chparam NENG $NENG -chparam NCOPY $NCOPY -chparam MAX_W $MW -chparam MAX_H $MH -chparam COEF_AW $CAW
synth_ecp5 -top haar_top -json $OUT/haar_top.json
tee -o $OUT/stat.txt stat
tee -o $OUT/check.txt check -assert
EOF
yosys -q -l "$OUT/yosys.log" "$OUT/synth.ys" > /dev/null
grep -E "LUT4|TRELLIS_FF|DP16KD|MULT18X18D|TRELLIS_DPR16X4|CCU2C|Number of cells" "$OUT/stat.txt" | tail -8
