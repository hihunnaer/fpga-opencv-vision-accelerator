#!/usr/bin/env bash
# 2 px/clk stripe wrapper (stretch goal): yosys synth_ecp5 of pnr_wrapper2 +
# nextpnr-ecp5 (LFE5U-85F, CABGA381, speed 6) at 74.25 MHz = 1080p60 at
# 2 px/clk (148.5 Mpx/s), 3 seeds, WITHOUT --timing-allow-fail (gate), then
# report Fmax per seed.  Logs: build/pnr2/.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
OUT=build/pnr2
mkdir -p "$OUT"
SRCS=$(ls rtl/*.sv | grep -v -E "pnr_wrapper\.sv$" | tr "\n" " ")
nice -n 10 yosys -q -l "$OUT/synth.log" -p "read_verilog -sv -Irtl $SRCS; synth_ecp5 -top pnr_wrapper2 -json $OUT/pnr_wrapper2.json; tee -o $OUT/stat.txt stat" || exit 1
run_one() {
    local seed="$1"
    nice -n 10 nextpnr-ecp5 --85k --package CABGA381 --speed 6 --json "$OUT/pnr_wrapper2.json" \
        --freq 74.25 --seed "$seed" --log "$OUT/f74_s$seed.log" -q > "$OUT/f74_s$seed.stdout" 2>&1
    echo $? > "$OUT/f74_s$seed.rc"
    echo "[pnr2] seed $seed rc=$(cat $OUT/f74_s$seed.rc)"
}
export -f run_one
export OUT
printf '%s\n' 1 2 3 | xargs -P "${PNR_JOBS:-2}" -I{} bash -c 'run_one {}'
"$ROOT/.venv/bin/python" "$ROOT/scripts/pnr/ppc2_report.py"
