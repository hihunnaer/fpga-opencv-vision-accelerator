#!/usr/bin/env bash
# ECP5 implementation: yosys synth_ecp5 (apt 0.33) -> nextpnr-ecp5 (LFE5U-85F-6 CABGA381) -> ecppack.
# Gate: 50 MHz on 3 seeds WITHOUT --timing-allow-fail. Report: 75 MHz on 3 seeds with it.
# Usage: scripts/pnr.sh [RTL_FILES...]   (defaults to rtl/*.sv)
set -euo pipefail
cd "$(dirname "$0")/.."
OUT=build/pnr
REP=reports/pnr
mkdir -p "$OUT" "$REP"
rm -f "$OUT"/rc_* "$OUT"/*.config "$OUT/npu.bit" "$REP/pnr.json" "$REP"/nextpnr_[0-9]*MHz_seed*.log
SEEDS=${SEEDS:-"1 2 3"}
GATE_MHZ=${GATE_MHZ:-50}
TARGET_MHZ=${TARGET_MHZ:-75}
VARIANT=${VARIANT:-B}
if [ "$VARIANT" = B ]; then ARR=rtl/mac_array_b.sv; DEF="-DNPU_ARRAY_VARIANT=1"; else ARR=rtl/mac_array_a.sv; DEF=""; fi
FILES=${RTL_FILES:-"rtl/sdp_ram.sv $ARR rtl/acc_unit.sv rtl/ppu.sv rtl/vpu_alu.sv rtl/vpu_lut.sv rtl/smax_recip.sv rtl/vpu_core.sv rtl/dma_engine.sv rtl/sequencer.sv rtl/img_loader.sv rtl/result_unit.sv rtl/axil_regs.sv rtl/npu_top.sv rtl/pnr_wrapper.sv"}
echo "P&R variant $VARIANT: $FILES" > "$REP/variant.txt"

yosys -q -l "$REP/synth_pnr_wrapper.log" -p "read_verilog -sv -DSYNTHESIS $DEF $FILES; synth_ecp5 -top pnr_wrapper -json $OUT/pnr_wrapper.json; stat" >/dev/null

run() { # mhz seed allowfail
  local f=$1 s=$2 af=$3 log="$REP/nextpnr_${1}MHz_seed${2}.log"
  local extra=""; [ "$af" = 1 ] && extra="--timing-allow-fail"
  set +e
  nextpnr-ecp5 --85k --package CABGA381 --speed 6 --freq "$f" --seed "$s" $extra \
    --json "$OUT/pnr_wrapper.json" --textcfg "$OUT/pnr_${f}_${s}.config" --log "$log" >/dev/null 2>&1
  echo $? > "$OUT/rc_${f}_${s}"
  set -e
}
pids=()
for s in $SEEDS; do run "$GATE_MHZ" "$s" 0 & pids+=($!); done
for p in "${pids[@]}"; do wait "$p"; done
pids=()
for s in $SEEDS; do run "$TARGET_MHZ" "$s" 1 & pids+=($!); done
for p in "${pids[@]}"; do wait "$p"; done

rc=0
python3 scripts/pnr_report.py "$GATE_MHZ" "$TARGET_MHZ" $SEEDS || rc=1
# bitstream from the first seed that met the gate frequency (none -> no bitstream)
for s in $SEEDS; do
  if [ "$(cat "$OUT/rc_${GATE_MHZ}_${s}")" = 0 ]; then
    ecppack "$OUT/pnr_${GATE_MHZ}_${s}.config" "$OUT/npu.bit" && \
      echo "variant $VARIANT seed $s $(sha256sum "$OUT/npu.bit" | cut -c1-16) $(stat -c %s "$OUT/npu.bit") bytes" > "$REP/bitstream.txt"
    break
  fi
done
exit $rc
