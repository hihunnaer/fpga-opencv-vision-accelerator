#!/usr/bin/env bash
# Synthesize sgm_top (via pnr_wrapper) for ECP5 and place & route with nextpnr-ecp5.
# usage: run_pnr.sh <tag> <D> <PATHS> <seed> <gate|report> [freq]
#   gate   : --freq 20 WITHOUT --timing-allow-fail (nextpnr exits 1 if timing fails)
#   report : --timing-allow-fail; Fmax parsed from the LAST "Max frequency for clock" line
set -euo pipefail
TAG=$1; D=$2; P=$3; SEED=$4; MODE=$5; FREQ=${6:-20}
# optional extra parameters, e.g. PNR_VARIANT=ii2 -> II=2, DIAG_MIN_REG_EVERY=2, WTA_REG_EVERY=1
VAR=${PNR_VARIANT:-}
XSET=""
[ "$VAR" = ii2 ] && XSET="-set II 2 -set DIAG_MIN_REG_EVERY 2 -set WTA_REG_EVERY 1"
[ "$VAR" = lrusp ] && XSET="-set LRU 1 -set SUBPIX 1"
[ "$VAR" = c7 ] && XSET="-set CENSUS_R 3"
# rect / rectii2: v2.0 top level (rectification + SGM); rectii2 uses the II=2 engine
TOP=pnr_wrapper
case "$VAR" in rect*) TOP=pnr_wrapper_v2;; esac
[ "$VAR" = rectii2 ] && XSET="-set II 2 -set DIAG_MIN_REG_EVERY 2 -set WTA_REG_EVERY 1"
SFX=""; [ -n "$VAR" ] && SFX="_$VAR"
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
# stop file: lets a long job list be abandoned without killing processes (queued runs exit at once)
[ -e "$ROOT/build/pnr/STOP" ] && { echo "skipped $TAG D=$D P=$P seed=$SEED (build/pnr/STOP exists)"; exit 1; }
OUT=$ROOT/reports/pnr; mkdir -p "$OUT"
JSON=$ROOT/build/pnr/synth_D${D}_P${P}${SFX}.json
mkdir -p "$ROOT/build/pnr"
RTL="sdp_ram.sv sdp_banked.sv min_tree.sv argmin_tree.sv census5x5.sv census_win.sv cost_unit.sv path_h.sv path_diag.sv post_wta.sv sgm_core.sv median3x3.sv axil_regs.sv frame_guard.sv sgm_top.sv pnr_wrapper.sv"
[ "$VAR" = rectonly ] && XSET="-set RECT_ONLY 1"
case "$VAR" in rect*) RTL="${RTL% pnr_wrapper.sv} axis_fifo2.sv rect_line_buf.sv rect_mapgen.sv rect_core.sv rect_regs.sv stereo_top.sv pnr_wrapper_v2.sv";; esac
cd "$ROOT/rtl"
HASH=$(python3 "$ROOT/scripts/rtl_hash.py")
# synthesis is shared by all seeds of one configuration (lock to avoid duplicate runs);
# it is redone whenever the RTL hash differs from the one recorded next to the JSON
(
  flock 9
  if [ ! -s "$JSON" ] || [ "$(cat "$JSON.sha256" 2>/dev/null)" != "$HASH" ]; then
    rm -f "$JSON"
    yosys -l "$OUT/synth_D${D}_P${P}${SFX}.log" -p "read_verilog -sv $RTL; chparam -set D $D -set PATHS $P $XSET $TOP; synth_ecp5 -top $TOP -json $JSON" > /dev/null
    echo "$HASH" > "$JSON.sha256"
  fi
) 9>"$ROOT/build/pnr/.lock_D${D}_P${P}${SFX}"
[ "$TAG" = synth_only ] && exit 0
LOG=$OUT/${TAG}_D${D}_P${P}${SFX}_s${SEED}.log
ARGS="--85k --package CABGA381 --speed 6 --freq $FREQ --seed $SEED --json $JSON --textcfg $ROOT/build/pnr/${TAG}_D${D}_P${P}${SFX}_s${SEED}.config --report $OUT/${TAG}_D${D}_P${P}${SFX}_s${SEED}_report.json"
[ "$MODE" = report ] && ARGS="$ARGS --timing-allow-fail"
set +e
nextpnr-ecp5 $ARGS > "$LOG" 2>&1
RC=$?
set -e
FMAX=$(grep "Max frequency for clock" "$LOG" | tail -1 | sed -E 's/.*: ([0-9.]+) MHz.*/\1/')
echo "{\"tag\":\"$TAG\",\"variant\":\"$VAR\",\"D\":$D,\"paths\":$P,\"seed\":$SEED,\"mode\":\"$MODE\",\"freq\":$FREQ,\"rc\":$RC,\"fmax_mhz\":${FMAX:-0},\"rtl_sha256\":\"$HASH\"}" > "$OUT/${TAG}_D${D}_P${P}${SFX}_s${SEED}.result.json"
echo "done $TAG D=$D P=$P seed=$SEED rc=$RC fmax=${FMAX:-?}"
exit $RC
