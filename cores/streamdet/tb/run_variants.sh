#!/usr/bin/env bash
# v2.3: unit-test level of the variant tops rtl/generated/F4_320, F4_pcb and nano (docs/verification.md).
#   tb/run_variants.sh [--quick]     (J=<n> parallel benches, default 4; --quick = make all FAST=1 subset:
#                                    conv / nano-conv matrices with 1 seed and the short frame groups)
# 1. verilator --lint-only -Wall + yosys check -assert of every module in the variant parameterisation
# 2. cocotb/Icarus periphery benches of the variant parameter sets + the three variant top smoke tests
#    (tb/cocotb/periph/run_periph.py --variants --all)
# 3. conv-engine matrix of the F4_320 / F4_pcb instances (tb/cocotb/conv/run_conv.py --variants)
# 4. sd_nano_conv matrix: the four nano layers as generated + extras (tb/cocotb/conv/run_nano_conv.py)
# Exit status != 0 on any failure.
set -uo pipefail
cd "$(dirname "$0")/.."
mkdir -p build/variants
J=${J:-4}
Q=()
[ "${1:-}" = "--quick" ] && Q=(--quick --seeds 1)
fail=0
NC="rtl/sd_ram_sdp.sv rtl/sd_rom.sv rtl/sd_conv_mul4x8.sv rtl/sd_conv_requant.sv rtl/sd_nano_conv.sv"

echo "=== lint (verilator -Wall) / yosys check -assert, variant parameterisations"
while IFS="|" read -r top srcs params; do
  [ -z "$top" ] && continue
  if verilator --lint-only -Wall -Irtl $srcs --top-module "$top" $params > build/variants/lint.log 2>&1; then
    echo "  lint ok    $top $params"
  else
    echo "  LINT FAIL  $top $params"; head -20 build/variants/lint.log; fail=1
  fi
  ys="read_verilog -sv $srcs; chparam"
  for p in $params; do ys="$ys -set ${p#-G}"; done
  ys="$(echo "$ys" | sed 's/=/ /g') $top; hierarchy -check -top $top; proc; check -assert"
  if yosys -q -p "$ys" > build/variants/yosys.log 2>&1; then echo "  yosys ok   $top"; else
    echo "  YOSYS FAIL $top"; tail -5 build/variants/yosys.log; fail=1; fi
done <<EOF
sd_in_stage|rtl/sd_in_stage.sv|-GPXW=16
sd_peak|rtl/sd_peak.sv|-GMAX_WG=40 -GNCH=14 -GWH_MAX=511
sd_peak|rtl/sd_peak.sv|-GMAX_WG=32 -GNCH=14 -GWH_MAX=511
sd_maxpool2|rtl/sd_maxpool2.sv|-GC=8 -GMAX_W=320
sd_nano_peak|rtl/sd_nano_peak.sv|-GMAX_WG=16 -GNCH=14 -GWH_MAX=511
sd_nano_peak|rtl/sd_nano_peak.sv|-GMAX_WG=16
sd_nano_conv|$NC|-GK=3 -GCIN=1 -GCOUT=8 -GPOOL=2 -GMAX_W=128 -GBIASW=16 -GRQ_LOW=16 -GRQ_SHIFT=18
sd_nano_conv|$NC|-GK=3 -GCIN=8 -GCOUT=16 -GPOOL=1 -GMAX_W=32 -GBIASW=16 -GRQ_LOW=16 -GRQ_SHIFT=19
sd_nano_conv|$NC|-GK=3 -GCIN=16 -GCOUT=16 -GPOOL=0 -GMAX_W=16 -GBIASW=16 -GRQ_LOW=16 -GRQ_SHIFT=20
sd_nano_conv|$NC|-GK=1 -GCIN=16 -GCOUT=14 -GPOOL=0 -GMAX_W=16 -GOUT_KIND=1 -GBIASW=16 -GRQ_LOW=16 -GRQ_SHIFT=15
EOF

echo "=== cocotb periphery benches (variant parameter sets + variant top smoke tests)"
python3 tb/cocotb/periph/run_periph.py --variants --all -j "$J" || fail=1

echo "=== cocotb conv matrix (F4_320 / F4_pcb instances)"
python3 tb/cocotb/conv/run_conv.py --variants -j "$J" "${Q[@]}" > build/variants/conv.log 2>&1 || fail=1
tail -n 12 build/variants/conv.log

echo "=== cocotb sd_nano_conv matrix"
python3 tb/cocotb/conv/run_nano_conv.py -j "$J" "${Q[@]}" > build/variants/nano_conv.log 2>&1 || fail=1
tail -n 20 build/variants/nano_conv.log

if [ $fail -eq 0 ]; then echo "VARIANT UNIT TESTS: PASS"; else echo "VARIANT UNIT TESTS: FAIL"; fi
exit $fail
