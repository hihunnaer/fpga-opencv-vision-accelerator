#!/usr/bin/env bash
# Conv-engine regression, run from anywhere: lint (Verilator -Wall), Yosys proc/check, exhaustive
# multiplier check (LUT and SD_MUL_DSP forms), then the cocotb/Icarus matrix (run_conv.py).
# Exit status != 0 on any failure.   usage: tb/cocotb/conv/run_all.sh [-j N] [--quick]
set -uo pipefail
cd "$(dirname "$0")/../../.."
HERE=tb/cocotb/conv
SCR=build/conv_tests/_chk
mkdir -p "$SCR"
fail=0
CORE="rtl/sd_ram_sdp.sv rtl/sd_rom.sv rtl/sd_conv_mul4x8.sv rtl/sd_conv_dot.sv rtl/sd_conv_requant.sv rtl/sd_conv_core.sv"

echo "== verilator --lint-only -Wall"
while read -r top params; do
  for def in "" "-DSD_MUL_DSP"; do
    out=$(verilator --lint-only -Wall $def $HERE/conv_lint.vlt $CORE rtl/$top.sv --top-module $top $params 2>&1)
    if [ -n "$out" ]; then echo "LINT FAIL $top $params $def"; echo "$out" | head -20; fail=1;
    else echo "lint ok   $top $params $def"; fi
  done
done <<'EOF'
sd_conv3x3 -GCIN=1 -GCOUT=8 -GSIMD=1 -GPE=4
sd_conv3x3 -GCIN=8 -GCOUT=16 -GSIMD=8 -GPE=2
sd_conv3x3 -GCIN=16 -GCOUT=32 -GSIMD=8 -GPE=1
sd_conv3x3 -GCIN=32 -GCOUT=32 -GSIMD=1 -GPE=1
sd_conv1x1 -GCIN=32 -GCOUT=12 -GSIMD=1 -GPE=1 -GOUT_KIND=1
sd_conv1x1 -GCIN=32 -GCOUT=12 -GSIMD=4 -GPE=1 -GOUT_KIND=1
sd_conv1x1 -GCIN=32 -GCOUT=14 -GSIMD=2 -GPE=1 -GOUT_KIND=1
sd_conv1x1 -GCIN=32 -GCOUT=14 -GSIMD=1 -GPE=1 -GOUT_KIND=1
EOF

echo "== yosys proc; check -assert"
python3 - "$SCR" <<'PY'
import sys; sys.path.insert(0, "tb/cocotb/conv")
import conv_ref
for k, ci, co in ((3, 16, 32), (1, 32, 12)):
    w, b, m, s = conv_ref.random_params(1, ci, co, k, 0)
    conv_ref.write_roms(f"{sys.argv[1]}/k{k}", w, b, m, s, 1, 1)
PY
while read -r top k ci co simd pe; do
  cat > "$SCR/chk.ys" <<YS
read_verilog -sv $CORE rtl/sd_conv3x3.sv rtl/sd_conv1x1.sv
chparam -set CIN $ci -set COUT $co -set SIMD $simd -set PE $pe -set W_FILE "$SCR/k$k/w.hex" -set Q_FILE "$SCR/k$k/q.hex" $top
hierarchy -top $top
proc
check -assert
YS
  if yosys -q -s "$SCR/chk.ys" > "$SCR/yosys_$top.log" 2>&1; then echo "yosys ok  $top $ci $co $simd $pe";
  else echo "YOSYS FAIL $top"; tail -5 "$SCR/yosys_$top.log"; fail=1; fi
done <<'EOF'
sd_conv3x3 3 16 32 8 1
sd_conv3x3 3 16 32 16 1
sd_conv1x1 1 32 12 2 1
EOF

echo "== exhaustive sd_conv_mul4x8"
for def in "" "-DSD_MUL_DSP"; do
  iverilog -g2012 $def -o "$SCR/mul.vvp" $HERE/tb_mul4x8.sv rtl/sd_conv_mul4x8.sv && r=$(vvp -n "$SCR/mul.vvp" | head -1)
  echo "$r $def"; [[ "$r" == PASS* ]] || fail=1
done

echo "== cocotb matrix"
python3 $HERE/run_conv.py "$@" || fail=1

if [ $fail -ne 0 ]; then echo "CONV REGRESSION: FAIL"; exit 1; fi
echo "CONV REGRESSION: PASS"
