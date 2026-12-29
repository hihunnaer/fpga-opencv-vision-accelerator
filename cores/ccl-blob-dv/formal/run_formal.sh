#!/usr/bin/env bash
# Run all formal tasks (SymbiYosys, engines: abc pdr / smtbmc z3 only) and collect results into
# reports/formal.json, reports/formal.md and reports/formal/ (traces + ASCII decodes).
#
# Usage: formal/run_formal.sh [-j N] [task ...]      (default: all tasks, 4 in parallel)
# Each task has a wall-clock budget (TIMEOUT_<task> below). A PDR run that hits its budget is reported as
# inconclusive with the frame it reached; a BMC run that hits its budget reports the last step checked.
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"
SBY="${SBY:-$ROOT/tools/sby/bin/sby}"
JOBS=4
if [ "${1:-}" = "-j" ]; then JOBS="$2"; shift 2; fi

# task : wall-clock budget [s]. Longest first so the 4 slots are used well (total < ~40 min on 4 CPUs).
ALL_TASKS=(
  "p1_order:900"
  "p12_strong:900"
  "p12_ml4:900"
  "p4_stream_pdr:900"
  "c1a_cover:300"
  "c4_worst:400"
  "ovf8_cover:600"
  "two4_cover:700"
  "ovf8_bmc:600"
  "two4_bmc:700"
  "p34_worst:900"
  "c1b_pdr:600"
)
# optional (not in the default run; P2 is also checked inside p12_strong / p12_ml4)
OPT_TASKS=("p2_ftroot:900")
if [ $# -gt 0 ]; then
  SEL=()
  for t in "$@"; do for e in "${ALL_TASKS[@]}" "${OPT_TASKS[@]}"; do [ "${e%%:*}" = "$t" ] && SEL+=("$e"); done; done
else
  SEL=("${ALL_TASKS[@]}")
fi

cd "$HERE"
mkdir -p work
# collect.py reports a task only if its run used byte-identical sources and .sby (else STALE)
for e in "${SEL[@]}"; do rm -rf "work/${e%%:*}" "work/${e%%:*}.time" "work/${e%%:*}.out"; done
run_one() {
  local t="${1%%:*}" to="${1##*:}" s e rc
  rm -rf "work/$t"
  s=$(date +%s)
  timeout --signal=TERM "$to" "$SBY" -f -d "work/$t" "$t.sby" > "work/$t.out" 2>&1
  rc=$?
  e=$(date +%s)
  # sby leaves solver children behind when killed by timeout
  for p in $(pgrep -f "yosys-abc|yosys-smtbmc|z3 -smt2"); do
    case "$(readlink /proc/$p/cwd 2>/dev/null)" in *"/work/$t"|*"/work/$t/"*) kill "$p" 2>/dev/null;; esac
  done
  echo "$rc $((e - s))" > "work/$t.time"
  echo "[run_formal] $t rc=$rc $((e - s))s"
}
export -f run_one
export SBY
T0=$(date +%s)
printf '%s\n' "${SEL[@]}" | xargs -P "$JOBS" -I{} bash -c 'run_one "$@"' _ {}
echo "[run_formal] total wall time $(( $(date +%s) - T0 ))s"
python3 "$HERE/collect.py" "$HERE/work"
