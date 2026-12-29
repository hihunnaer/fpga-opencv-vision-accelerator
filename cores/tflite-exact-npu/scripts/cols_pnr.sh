#!/usr/bin/env bash
# COLS sweep implementation (Variant B): yosys synth_ecp5 of pnr_wrapper, then nextpnr-ecp5
# LFE5U-85F-6 CABGA381 at GATE_MHZ (default 50) WITHOUT --timing-allow-fail, one run per seed.
# Usage: scripts/cols_pnr.sh COLS synth|SEED...   (logs: reports/cols_sweep/, netlists: build/pnr_cols/)
# Same flow as scripts/pnr.sh; separate directories so the delivered reports/pnr is untouched.
set -euo pipefail
cd "$(dirname "$0")/.."
C=$1; shift
OUT=build/pnr_cols/c$C
REP=reports/cols_sweep
mkdir -p "$OUT" "$REP"
GATE_MHZ=${GATE_MHZ:-50}
FILES="rtl/sdp_ram.sv rtl/mac_array_b.sv rtl/acc_unit.sv rtl/ppu.sv rtl/vpu_alu.sv rtl/vpu_lut.sv rtl/smax_recip.sv rtl/vpu_core.sv rtl/dma_engine.sv rtl/sequencer.sv rtl/img_loader.sv rtl/result_unit.sv rtl/axil_regs.sv rtl/npu_top.sv rtl/pnr_wrapper.sv"
for s in "$@"; do
  if [ "$s" = synth ]; then
    yosys -q -l "$REP/synth_pnr_wrapper_c$C.log" -p "read_verilog -sv -DSYNTHESIS -DNPU_ARRAY_VARIANT=1 -DNPU_COLS=$C $FILES; synth_ecp5 -top pnr_wrapper -json $OUT/pnr_wrapper.json; stat" >/dev/null
  else
    set +e
    nextpnr-ecp5 --85k --package CABGA381 --speed 6 --freq "$GATE_MHZ" --seed "$s" \
      --json "$OUT/pnr_wrapper.json" --textcfg "$OUT/pnr_${GATE_MHZ}_$s.config" \
      --log "$REP/nextpnr_c${C}_${GATE_MHZ}MHz_seed$s.log" >/dev/null 2>&1
    echo $? > "$REP/rc_c${C}_${GATE_MHZ}MHz_seed$s"
    set -e
  fi
done
