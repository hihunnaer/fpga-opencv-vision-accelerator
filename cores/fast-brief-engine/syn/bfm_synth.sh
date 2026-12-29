#!/usr/bin/env bash
# ECP5 synthesis + place&route of the v3 matcher engine fbe_bfm in a registered wrapper
# (syn/bfm_syn_wrap.sv), Yosys 0.33 synth_ecp5 + nextpnr-ecp5 0.6, LFE5U-85F CABGA381.
#
# Builds: bfm_l16 (LANES=16, the gate) and bfm_l4 (LANES=4, comparison); MAX_T = MAX_Q = 1024.
# Each build is synthesized once, then placed & routed at speed grades 6 and 8 with
# --freq 75 WITHOUT --timing-allow-fail (nextpnr exits non-zero if the design does not fit or
# misses 75 MHz). Exit status 1 if any requested P&R run failed.
#
# Usage: syn/bfm_synth.sh [build ...]      (default: bfm_l16 bfm_l4)
# Env:   JOBS=4 (parallel P&R jobs), SPEEDS="6 8", FREQ=75, SEED=1, OUT=build/syn_bfm
# Outputs: $OUT/<build>/{yosys.log,stat.txt,<build>.json,pnr_s<g>.{log,json,rc,sec,seed}}
#          build/reports/bfm_synth.json + bfm_synth.md (syn/parse_bfm.py)
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
JOBS="${JOBS:-4}"
SPEEDS="${SPEEDS:-6 8}"
FREQ="${FREQ:-75}"
SEED="${SEED:-1}"
OUT="${OUT:-build/syn_bfm}"
mkdir -p "$OUT" build/reports

SRCS="rtl/fbe_bfm.sv rtl/fbe_bfm_ram.sv rtl/fbe_bfm_popcnt.sv syn/bfm_syn_wrap.sv"
declare -A PARAMS
PARAMS[bfm_l16]="-chparam LANES 16"
PARAMS[bfm_l4]="-chparam LANES 4"
PARAMS[bfm_l1]="-chparam LANES 1"
BUILDS="${*:-bfm_l16 bfm_l4}"

synth_one() {
  local b=$1 d="$OUT/$1"
  mkdir -p "$d"
  echo "[bfm_syn] yosys $b (bfm_syn_wrap ${PARAMS[$b]})"
  local t0=$(date +%s)
  yosys -q -l "$d/yosys.log" -p "read_verilog -sv -DSYNTHESIS $SRCS; hierarchy -top bfm_syn_wrap ${PARAMS[$b]}; synth_ecp5 -top bfm_syn_wrap -json $d/$b.json; tee -o $d/stat.txt stat" \
    > /dev/null 2>&1
  local rc=$?
  echo $rc > "$d/yosys.rc"
  echo $(( $(date +%s) - t0 )) > "$d/yosys.sec"
  [ $rc -eq 0 ] || echo "[bfm_syn] yosys FAILED for $b (see $d/yosys.log)"
  return $rc
}

pnr_one() {
  local b=$1 g=$2 d="$OUT/$1"
  echo "$SEED" > "$d/pnr_s$g.seed"
  echo "[bfm_pnr] start $b speed $g seed $SEED (gate: no --timing-allow-fail)"
  local t0=$(date +%s)
  nextpnr-ecp5 --85k --package CABGA381 --speed "$g" --freq "$FREQ" --seed "$SEED" \
    --json "$d/$b.json" --report "$d/pnr_s$g.json" --log "$d/pnr_s$g.log" -q > /dev/null 2>&1
  local rc=$?
  echo $rc > "$d/pnr_s$g.rc"
  echo $(( $(date +%s) - t0 )) > "$d/pnr_s$g.sec"
  echo "[bfm_pnr] done  $b speed $g rc=$rc ($(cat "$d/pnr_s$g.sec") s)"
}
export -f pnr_one
export OUT FREQ SEED

PNR_LIST=()
for b in $BUILDS; do
  if [ -z "${PARAMS[$b]:-}" ]; then echo "[bfm_syn] unknown build $b"; continue; fi
  for g in $SPEEDS; do rm -f "$OUT/$b"/pnr_s$g.*; done
  if synth_one "$b"; then for g in $SPEEDS; do PNR_LIST+=("$b $g"); done; fi
done

if [ "${#PNR_LIST[@]}" -gt 0 ]; then
  printf '%s\n' "${PNR_LIST[@]}" | xargs -P "$JOBS" -L 1 bash -c 'pnr_one "$0" "$1"'
fi

python3 "$ROOT/syn/parse_bfm.py" --dir "$OUT" --freq "$FREQ"

fail=0
for b in $BUILDS; do
  for g in $SPEEDS; do
    rc=$(cat "$OUT/$b/pnr_s$g.rc" 2>/dev/null || echo 1)
    if [ "$rc" = 0 ]; then echo "[bfm_syn] PASS $b speed $g ($FREQ MHz)"; else echo "[bfm_syn] FAIL $b speed $g (rc=$rc)"; fail=1; fi
  done
done
exit $fail
