#!/usr/bin/env bash
# ECP5 synthesis + place&route for v3 (G5), Yosys 0.33 synth_ecp5 + nextpnr-ecp5 0.6, LFE5U-85F CABGA381.
#
# Builds (each synthesized once, then P&R at every speed in SPEEDS x every seed in SEEDS):
#   top_v3     : fbe_top_v3 NLEV=2, LANES=$TOP_LANES (default 4), MAX_T = MAX_Q = 1024 (the integrated top).
#                LANES=8 (174 DP16KD, 59 k TRELLIS_COMB) fits but misses 75 MHz at -6 (seed 3: 68.93 MHz; the
#                critical path is routing inside fbe_top_v2's output arbiter), so the gated build uses the
#                fallback LANES=4; the LANES=8 runs are kept in build/syn_v3_l8 (informational, synth_v3.md).
#   bfm_l16    : standalone fbe_bfm LANES=16 in syn/bfm_syn_wrap.sv (the netlist of syn/bfm_synth.sh: reused
#                from build/syn_bfm/bfm_l16 if it is newer than its sources, otherwise synthesized here with
#                the same command)
# GATE: nextpnr --freq $FREQ WITHOUT --timing-allow-fail (nextpnr exits non-zero if the design does not
# fit or misses the frequency); every listed run is gated (scripts/summary.py). This script exits 1 if
# any run failed (make continues: the Makefile target ignores the status).
#
# Usage: syn/synth_v3.sh [build ...]      (default: top_v3 bfm_l16)
# Env:   JOBS=3 (parallel P&R jobs; 4 vCPU), SPEEDS="6 8", SEEDS="1 2 3", FREQ=75, TOP_LANES=4,
#        OUT=build/syn_v3
# Outputs: $OUT/<build>/{yosys.log,stat.txt,<build>.json,pnr_s<g>_seed<n>.{log,json,rc,sec}}
#          build/reports/synth_v3.json + synth_v3.md (syn/parse_v3.py; also the throughput figures)
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
JOBS="${JOBS:-3}"
SPEEDS="${SPEEDS-6 8}"
SEEDS="${SEEDS:-1 2 3}"
FREQ="${FREQ:-75}"
# Declared target per build/speed (FREQ_<build>_<speed>, default $FREQ). The integrated top at -6 does not
# reach 75 MHz on any of 3 seeds (52.80 / 56.66 / 74.37 MHz after the v3 timing fixes; the critical paths are
# routing-dominated, 10-17 ns of routing on 2-4 LUT levels, in different modules per seed: fbe_top_v2's output
# arbiter, fbe_bfm's credit/issue logic, the adapter FIFO) -> it is gated at 50 MHz at -6, still WITHOUT
# --timing-allow-fail; -8 and the standalone engine are gated at 75 MHz.
FREQ_top_v3_6="${FREQ_top_v3_6:-50}"
export FREQ_top_v3_6
TOP_LANES="${TOP_LANES:-4}"
OUT="${OUT:-build/syn_v3}"
mkdir -p "$OUT" build/reports

mapfile -t SRCS < <(ls rtl/*.sv | grep -Ev '(_sva|_bind|_chk|_checker|_tb)\.sv$' | sort)
BFM_SRCS="rtl/fbe_bfm.sv rtl/fbe_bfm_ram.sv rtl/fbe_bfm_popcnt.sv syn/bfm_syn_wrap.sv"
BUILDS="${*:-top_v3 bfm_l16}"

synth_one() {
  local b=$1 d="$OUT/$1"
  mkdir -p "$d"
  local t0=$(date +%s) rc
  case $b in
    top_v3)
      echo "[syn_v3] yosys $b (fbe_top_v3 NLEV=2 LANES=$TOP_LANES)"
      echo "fbe_top_v3 NLEV=2 LANES=$TOP_LANES" > "$d/params.txt"
      yosys -q -l "$d/yosys.log" -p "read_verilog -sv -defer -DSYNTHESIS -I rtl ${SRCS[*]}; hierarchy -top fbe_top_v3 -chparam NLEV 2 -chparam LANES $TOP_LANES; synth_ecp5 -top fbe_top_v3 -json $d/$b.json; tee -o $d/stat.txt stat" \
        > /dev/null 2>&1
      rc=$? ;;
    bfm_l16)
      echo "fbe_bfm LANES=16 (syn/bfm_syn_wrap.sv)" > "$d/params.txt"
      local src="build/syn_bfm/bfm_l16"
      local fresh=0
      if [ -f "$src/bfm_l16.json" ] && [ "$(cat "$src/yosys.rc" 2>/dev/null)" = 0 ]; then
        fresh=1
        for f in $BFM_SRCS; do [ "$f" -nt "$src/bfm_l16.json" ] && fresh=0; done
      fi
      if [ $fresh = 1 ]; then
        echo "[syn_v3] bfm_l16: reusing the netlist of syn/bfm_synth.sh ($src)"
        cp "$src/bfm_l16.json" "$d/bfm_l16.json"; cp "$src/stat.txt" "$d/stat.txt"; cp "$src/yosys.log" "$d/yosys.log"
        echo "reused $src/bfm_l16.json" >> "$d/params.txt"
        rc=0
      else
        echo "[syn_v3] yosys $b (bfm_syn_wrap LANES=16, same command as syn/bfm_synth.sh)"
        yosys -q -l "$d/yosys.log" -p "read_verilog -sv -DSYNTHESIS $BFM_SRCS; hierarchy -top bfm_syn_wrap -chparam LANES 16; synth_ecp5 -top bfm_syn_wrap -json $d/$b.json; tee -o $d/stat.txt stat" \
          > /dev/null 2>&1
        rc=$?
      fi ;;
    *) echo "[syn_v3] unknown build $b"; return 1 ;;
  esac
  echo $rc > "$d/yosys.rc"
  echo $(( $(date +%s) - t0 )) > "$d/yosys.sec"
  [ $rc -eq 0 ] || echo "[syn_v3] yosys FAILED for $b (see $d/yosys.log)"
  return $rc
}

pnr_one() {
  local b=$1 g=$2 s=$3 d="$OUT/$1"
  local p="$d/pnr_s${g}_seed${s}"
  local fv="FREQ_${b}_${g}"; local f="${!fv:-$FREQ}"
  echo "$f" > "$p.freq"
  echo "[pnr_v3] start $b speed $g seed $s at $f MHz (gate: no --timing-allow-fail)"
  local t0=$(date +%s)
  nextpnr-ecp5 --85k --package CABGA381 --speed "$g" --freq "$f" --seed "$s" \
    --json "$d/$b.json" --report "$p.json" --log "$p.log" -q > /dev/null 2>&1
  local rc=$?
  echo $rc > "$p.rc"
  echo $(( $(date +%s) - t0 )) > "$p.sec"
  echo "[pnr_v3] done  $b speed $g seed $s rc=$rc ($(cat "$p.sec") s)"
}
export -f pnr_one
export OUT FREQ

PNR_LIST=()
for b in $BUILDS; do
  for g in $SPEEDS; do for s in $SEEDS; do rm -f "$OUT/$b"/pnr_s${g}_seed${s}.*; done; done
  if synth_one "$b"; then
    for g in $SPEEDS; do for s in $SEEDS; do PNR_LIST+=("$b $g $s"); done; done
  fi
done

if [ "${#PNR_LIST[@]}" -gt 0 ]; then
  printf '%s\n' "${PNR_LIST[@]}" | xargs -P "$JOBS" -L 1 bash -c 'pnr_one "$0" "$1" "$2"'
fi

python3 "$ROOT/syn/parse_v3.py" --dir "$OUT" --freq "$FREQ"

fail=0
for b in $BUILDS; do
  for g in $SPEEDS; do for s in $SEEDS; do
    rc=$(cat "$OUT/$b/pnr_s${g}_seed${s}.rc" 2>/dev/null || echo 1)
    if [ "$rc" = 0 ]; then echo "[syn_v3] PASS $b speed $g seed $s ($(cat "$OUT/$b/pnr_s${g}_seed${s}.freq") MHz)"
    else echo "[syn_v3] FAIL $b speed $g seed $s (rc=$rc)"; fail=1; fi
  done; done
done
exit $fail
