#!/usr/bin/env bash
# Run the FAST score-tree equivalence proofs. Exit 0 only if every task PASSes.
# Needs SymbiYosys (sby, yosys-0.33 tag) on PATH or in ~/.local/bin,
# Yosys 0.33 + yosys-abc (all tasks use abc pdr / abc bmc3). ~5 min total.
set -u
cd "$(dirname "$0")"
export PATH="$PATH:$HOME/.local/bin"
OUT=../build/formal
mkdir -p "$OUT"
rc=0
for task in arc0 arc1 win cmb0 cmb1 tail hold seq; do
  start=$(date +%s)
  sby -f -d "$OUT/score_miter_$task" score_miter.sby "$task" > "$OUT/score_miter_$task.log" 2>&1
  st=$(cat "$OUT/score_miter_$task/status" 2>/dev/null || echo "ERROR")
  echo "score_miter $task: $st ($(( $(date +%s) - start ))s)"
  case "$st" in PASS*) ;; *) rc=1; tail -20 "$OUT/score_miter_$task.log";; esac
done
[ $rc -eq 0 ] && echo "FORMAL PASS" || echo "FORMAL FAIL"
exit $rc
