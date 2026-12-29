#!/usr/bin/env bash
# Quick ECP5 synthesis of one conv engine config (default: L3 @ F=4: CIN16 COUT32 SIMD8 PE1).
# usage: tb/cocotb/conv/synth_conv.sh [CIN COUT SIMD PE TOP KK] ; env PNR=1 also runs nextpnr-ecp5 --85k
set -euo pipefail
cd "$(dirname "$0")/../../.."
CIN=${1:-16}; COUT=${2:-32}; SIMD=${3:-8}; PE=${4:-1}; TOP=${5:-sd_conv3x3}; K=${6:-3}
OUT=build/conv_synth/${TOP}_ci${CIN}_co${COUT}_s${SIMD}_p${PE}
mkdir -p "$OUT"
python3 - "$OUT" "$CIN" "$COUT" "$SIMD" "$PE" "$K" <<'PY'
import sys, numpy as np
sys.path.insert(0, "python"); sys.path.insert(0, "tb/cocotb/conv")
import conv_ref
d, cin, cout, simd, pe, k = sys.argv[1], *map(int, sys.argv[2:])
w, b, m, s = conv_ref.random_params(7, cin, cout, k, 0)
conv_ref.write_roms(d, w, b, m, s, simd, pe)
PY
cat > "$OUT/syn.ys" <<YS
read_verilog -sv rtl/sd_ram_sdp.sv rtl/sd_rom.sv rtl/sd_conv_mul4x8.sv rtl/sd_conv_dot.sv rtl/sd_conv_requant.sv rtl/sd_conv_core.sv rtl/sd_conv3x3.sv rtl/sd_conv1x1.sv
chparam -set CIN $CIN -set COUT $COUT -set SIMD $SIMD -set PE $PE -set MAX_W 128 -set W_FILE "$OUT/w.hex" -set Q_FILE "$OUT/q.hex" $TOP
hierarchy -top $TOP
proc
check -assert
synth_ecp5 -json $OUT/syn.json
tee -o $OUT/stat.txt stat
YS
yosys -q -l "$OUT/yosys.log" -s "$OUT/syn.ys" >/dev/null
grep -E "Number of cells|LUT4|TRELLIS_FF|CCU2C|MULT18X18D|DP16KD|TRELLIS_DPR16X4|PFUMX|L6MUX21" "$OUT/stat.txt" | tail -12
if [ "${PNR:-0}" = 1 ]; then
  # P&R through a small-IO wrapper (the engine alone has more ports than the package has pins)
  cat > "$OUT/pnr.ys" <<YS
read_verilog -sv tb/cocotb/conv/sd_conv_pnr_wrap.sv rtl/sd_ram_sdp.sv rtl/sd_rom.sv rtl/sd_conv_mul4x8.sv rtl/sd_conv_dot.sv rtl/sd_conv_requant.sv rtl/sd_conv_core.sv rtl/sd_conv3x3.sv
chparam -set CIN $CIN -set COUT $COUT -set SIMD $SIMD -set PE $PE -set W_FILE "$OUT/w.hex" -set Q_FILE "$OUT/q.hex" sd_conv_pnr_wrap
hierarchy -top sd_conv_pnr_wrap
synth_ecp5 -json $OUT/pnr_in.json
YS
  yosys -q -l "$OUT/yosys_pnr.log" -s "$OUT/pnr.ys" >/dev/null
  nextpnr-ecp5 --85k --package CABGA381 --json "$OUT/pnr_in.json" --freq 60 --timing-allow-fail \
    --log "$OUT/pnr.log" -q || true
  grep -E "Max frequency|Info: +(TRELLIS_SLICE|DP16KD|MULT18X18D)" "$OUT/pnr.log" | tail -6
fi
