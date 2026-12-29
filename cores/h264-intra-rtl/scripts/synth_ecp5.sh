#!/usr/bin/env bash
# Yosys synth_ecp5 + nextpnr-ecp5 (LFE5U-85F, CABGA381) for h264_enc_top.
# usage: scripts/synth_ecp5.sh [freq_MHz=50] [seed=1] [extra nextpnr args]
# Gate runs do NOT pass --timing-allow-fail: nextpnr exits 1 if timing fails.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ "${1:-}" = "--yosys-only" ]; then YOSYS_ONLY=1; shift; fi
FREQ=${1:-50}
SEED=${2:-1}
shift $(( $# > 2 ? 2 : $# )) || true
OUT=${SYNTH_OUT:-build/synth}
mkdir -p "$OUT" reports
if [ ! -f "$OUT/h264_enc_top.json" ] || [ -n "$(find rtl -newer "$OUT/h264_enc_top.json" -name '*.sv*')" ]; then
  yosys -q -l "$OUT/yosys.log" -p "read_verilog -sv -Irtl $(ls rtl/*.sv | tr '\n' ' '); \
      hierarchy -check -top h264_enc_top; check -assert; \
      synth_ecp5 -top h264_enc_top -json $OUT/h264_enc_top.json; tee -o $OUT/yosys_stat.txt stat"
fi
[ -n "${YOSYS_ONLY:-}" ] && exit 0
nextpnr-ecp5 --85k --package CABGA381 --speed 6 --json "$OUT/h264_enc_top.json" --freq "$FREQ" --seed "$SEED" \
   --report "$OUT/nextpnr_report_${FREQ}_${SEED}.json" --textcfg "$OUT/h264_enc_top_${FREQ}_${SEED}.config" "$@" \
   > "$OUT/nextpnr_${FREQ}_${SEED}.log" 2>&1
grep -E "Max frequency for clock" "$OUT/nextpnr_${FREQ}_${SEED}.log" | tail -1
