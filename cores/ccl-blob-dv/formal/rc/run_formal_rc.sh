#!/usr/bin/env bash
# Formal tasks of the label-recycling core (formal/rc/*.sby) -> reports/formal_rc.json / .md (collect_rc.py).
# Every invocation uses a fresh work directory formal/rc/work/<UTC stamp>/ (nothing is deleted); each task's
# wall-clock budget is the sby `timeout` option (sby stops its own engines). abc bmc3 counterexamples are
# decoded with `yosys sim` (no yices in this environment; z3 replay of abc witnesses is impractically slow).
# Usage: formal/rc/run_formal_rc.sh [-j N] [task ...]     (default: all tasks, 2 in parallel)
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
SBY="${SBY:-$ROOT/tools/sby/bin/sby}"
JOBS=2
if [ "${1:-}" = "-j" ]; then JOBS="$2"; shift 2; fi
ALL=(rc_c_reuse rc_c_early rc_c_rel rc_bmc_reuse rc_bmc_w2 rc_bmc_w3 rc_bmc_frame rc_bmc_w4 rc_bmc_free)
if [ $# -gt 0 ]; then SEL=("$@"); else SEL=("${ALL[@]}"); fi
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
WORK="$HERE/work/$STAMP"
mkdir -p "$WORK"
run_one() {
  local t="$1" s e
  s=$(date +%s)
  (cd "$HERE" && "$SBY" -d "$WORK/$t" "$t.sby" > "$WORK/$t.out" 2>&1)
  e=$(date +%s)
  echo "$((e - s))" > "$WORK/$t.time"
  echo "[run_formal_rc] $t $((e - s))s: $(grep -o 'DONE ([A-Z]*, rc=[0-9]*)' "$WORK/$t.out" | tail -1)"
}
export -f run_one
export SBY HERE WORK
printf '%s\n' "${SEL[@]}" | xargs -P "$JOBS" -I{} bash -c 'run_one "$@"' _ {}
"$ROOT/.venv/bin/python" "$HERE/collect_rc.py" "$WORK"
