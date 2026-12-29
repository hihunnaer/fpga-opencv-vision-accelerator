#!/bin/bash
# G7: synthesize the engine-count sweep (NENG = 1, 2, 4 with NCOPY = 2, plus NCOPY = 1 points)
# and collect resources into build/reports/synth.json / synth.md
set -e
cd "$(dirname "$0")/.."
mkdir -p build/reports
CFGS=${CFGS:-"1:2 2:2 4:2 1:1 4:1"}
for c in $CFGS; do
  e=${c%%:*}; k=${c##*:}
  syn/synth.sh build/syn_e${e}c${k} $e $k 320 240 13 > build/syn_e${e}c${k}.log 2>&1 &
done
wait
${PYTHON:-python3} scripts/collect_synth.py $CFGS
