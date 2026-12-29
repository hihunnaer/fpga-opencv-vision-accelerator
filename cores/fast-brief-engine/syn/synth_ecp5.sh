#!/usr/bin/env bash
# ECP5 synthesis + place&route flow (Yosys 0.33 synth_ecp5 + nextpnr-ecp5 0.6).
#
# Builds (each synthesized once, then P&R at speed grades 6 and 8, LFE5U-85F CABGA381):
#   fast_only : FAST-9/16 + NMS datapath only. If rtl/fbe_top.sv has a parameter that disables
#               BRIEF (BRIEF_EN / DESC_IMPL / ENABLE_BRIEF / HAS_BRIEF), fbe_top with it set to 0;
#               otherwise top = fbe_fast_nms alone (the "FAST-only" build).
#               GATE: --freq 75 WITHOUT --timing-allow-fail (nextpnr exits 1 if Fmax < 75 MHz).
#   full_p25  : fbe_top PATCH=25   exploratory, --freq 75 --timing-allow-fail
#   full_p31  : fbe_top PATCH=31   exploratory, --freq 75 --timing-allow-fail
#
# Usage: syn/synth_ecp5.sh [build ...]       (default: all builds whose top module exists)
# Env:   JOBS=4          max parallel P&R jobs (default 4; ~10 min per 20k-LUT P&R run)
#        SPEEDS="6 8"    speed grades
#        FREQ=75         target MHz
#        SEED=1          nextpnr seed
#        RTL_DIR=rtl     RTL directory (all *.sv except sim-only checkers are read)
#        TOP_OVERRIDE=x  synthesize module x instead (flow self-test), build name "custom"
#        OUT=build/syn   output directory
# Outputs: $OUT/<build>/{yosys.log,<build>.json,pnr_s<g>.log,pnr_s<g>.json,pnr_s<g>.rc}
#          build/reports/synth.json + synth.md  (via syn/parse_reports.py)
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
JOBS="${JOBS:-4}"
SPEEDS="${SPEEDS:-6 8}"
FREQ="${FREQ:-75}"
SEED="${SEED:-1}"
RTL_DIR="${RTL_DIR:-rtl}"
OUT="${OUT:-build/syn}"
mkdir -p "$OUT" build/reports

# RTL file list: every *.sv in RTL_DIR except simulation-only checkers / bind files.
mapfile -t SRCS < <(ls "$RTL_DIR"/*.sv 2>/dev/null | grep -Ev '(_sva|_bind|_chk|_checker|_tb)\.sv$' | sort)
if [ "${#SRCS[@]}" -eq 0 ]; then echo "no RTL in $RTL_DIR"; exit 2; fi
echo "[syn] RTL: ${SRCS[*]}"

has_module() { grep -Eqs "^\s*module\s+$1\b" "${SRCS[@]}"; }

# Detect a BRIEF-disable parameter on fbe_top.
BRIEF_PARAM=""
if [ -f "$RTL_DIR/fbe_top.sv" ]; then
  for p in BRIEF_EN ENABLE_BRIEF HAS_BRIEF DESC_IMPL USE_BRIEF; do
    if grep -Eq "parameter[^;]*\b$p\b" "$RTL_DIR/fbe_top.sv"; then BRIEF_PARAM="$p"; break; fi
  done
fi

# build -> "top|chparam args"
declare -A TOPS PARAMS
if [ -n "${TOP_OVERRIDE:-}" ]; then
  TOPS[custom]="$TOP_OVERRIDE"; PARAMS[custom]=""
  DEFAULT_BUILDS="custom"
else
  if [ -n "$BRIEF_PARAM" ]; then
    TOPS[fast_only]=fbe_top; PARAMS[fast_only]="-chparam $BRIEF_PARAM 0"
  else
    TOPS[fast_only]=fbe_fast_nms; PARAMS[fast_only]=""
  fi
  TOPS[full_p25]=fbe_top; PARAMS[full_p25]="-chparam PATCH 25"
  TOPS[full_p31]=fbe_top; PARAMS[full_p31]="-chparam PATCH 31"
  DEFAULT_BUILDS="fast_only full_p25 full_p31"
fi
BUILDS="${*:-$DEFAULT_BUILDS}"

READ="read_verilog -sv -defer -DSYNTHESIS -I $RTL_DIR ${SRCS[*]}"

synth_one() {   # $1 = build
  local b=$1 top=${TOPS[$1]} d="$OUT/$1"
  mkdir -p "$d"
  echo "[syn] yosys $b (top=$top ${PARAMS[$b]})"
  yosys -q -l "$d/yosys.log" -p "$READ; hierarchy -top $top ${PARAMS[$b]}; synth_ecp5 -top $top -json $d/$b.json; tee -o $d/stat.txt stat" \
    > /dev/null 2>&1
  local rc=$?
  echo $rc > "$d/yosys.rc"
  [ $rc -eq 0 ] || echo "[syn] yosys FAILED for $b (see $d/yosys.log)"
  return $rc
}

pnr_one() {     # $1 = build, $2 = speed grade
  local b=$1 g=$2 d="$OUT/$1" extra=""
  [ "$b" = fast_only ] || [ "$b" = custom ] || extra="--timing-allow-fail"
  echo "[pnr] start $b speed $g ${extra:-(gate: no --timing-allow-fail)}"
  local t0=$(date +%s)
  nextpnr-ecp5 --85k --package CABGA381 --speed "$g" --freq "$FREQ" --seed "$SEED" \
    --json "$d/$b.json" --report "$d/pnr_s$g.json" --log "$d/pnr_s$g.log" $extra -q > /dev/null 2>&1
  local rc=$?
  echo $rc > "$d/pnr_s$g.rc"
  echo $(( $(date +%s) - t0 )) > "$d/pnr_s$g.sec"
  echo "[pnr] done  $b speed $g rc=$rc ($(cat "$d/pnr_s$g.sec") s)"
}
export -f pnr_one
export OUT FREQ SEED

# 1) synthesis (sequential; yosys is single threaded but fast relative to P&R)
PNR_LIST=()
for b in $BUILDS; do
  if [ -z "${TOPS[$b]:-}" ]; then echo "[syn] unknown build $b"; continue; fi
  if ! has_module "${TOPS[$b]}"; then
    echo "[syn] SKIP $b: module ${TOPS[$b]} not found in $RTL_DIR"; mkdir -p "$OUT/$b"; echo skip > "$OUT/$b/yosys.rc"; continue
  fi
  rm -f "$OUT/$b"/pnr_s*
  if synth_one "$b"; then for g in $SPEEDS; do PNR_LIST+=("$b $g"); done; fi
done

# 2) place & route, independent jobs in parallel (JOBS at a time)
if [ "${#PNR_LIST[@]}" -gt 0 ]; then
  printf '%s\n' "${PNR_LIST[@]}" | xargs -P "$JOBS" -L 1 bash -c 'pnr_one "$0" "$1"'
fi

# 3) reports
# parse every build directory present (so partial re-runs keep earlier results)
python3 "$ROOT/syn/parse_reports.py" --dir "$OUT" --freq "$FREQ" \
  --brief-param "${BRIEF_PARAM:-none}" --top-fast "${TOPS[fast_only]:-n/a}"
# exit status: 1 if the FAST-only timing gate failed
if [[ " $BUILDS " == *" fast_only "* ]] && [ -f "$OUT/fast_only/yosys.rc" ]; then
  for g in $SPEEDS; do
    rc=$(cat "$OUT/fast_only/pnr_s$g.rc" 2>/dev/null || echo 1)
    [ "$rc" = 0 ] || { echo "[syn] FAST-only gate FAILED at speed $g"; exit 1; }
  done
  echo "[syn] FAST-only gate PASSED ($FREQ MHz, speeds $SPEEDS)"
fi
exit 0
