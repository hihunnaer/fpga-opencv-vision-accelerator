#!/usr/bin/env bash
# Run the seeded pyuvm tests of ccl_top in parallel on Icarus, then merge coverage / write reports.
#   tb/pyuvm/run_all.sh                 # RandomTest, ConstrainedTest, DirectedTest with seeds from SEEDS
#   SEEDS="1 2" NFRAMES=200 tb/pyuvm/run_all.sh
# Results: reports/coverage/{functional.txt,functional.json,merged.yml,closure_curve.png,closure_curve.csv},
#          reports/pyuvm.json, per-run logs in tb/pyuvm/logs/.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
cd "$HERE"
# shellcheck disable=SC1091
[ -z "${VIRTUAL_ENV:-}" ] && . "$ROOT/.venv/bin/activate"
SEEDS="${SEEDS:-1}"
NFRAMES="${NFRAMES:-0}"
JOBS="${JOBS:-4}"
mkdir -p logs
rm -rf "$ROOT/reports/coverage/runs"
make -s build >logs/build.log 2>&1 || { echo "build failed, see logs/build.log"; exit 1; }
t0=$(date +%s)
pids=()
for seed in $SEEDS; do
  for t in random constrained directed; do
    while [ "$(jobs -rp | wc -l)" -ge "$JOBS" ]; do sleep 1; done
    ( make -s "$t" SEED="$seed" NFRAMES="$NFRAMES" >"logs/${t}_s${seed}.log" 2>&1
      rc=$?; grep -E "\*\* test_ccl" "logs/${t}_s${seed}.log" | head -1; exit $rc ) &
    pids+=($!)
  done
done
fail=0
for p in "${pids[@]}"; do wait "$p" || fail=1; done
echo "simulation wall time: $(( $(date +%s) - t0 )) s"
PYTHONPATH="$ROOT:$HERE" python closure.py || fail=1
exit $fail
