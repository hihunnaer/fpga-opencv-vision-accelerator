#!/bin/bash
# G7: nextpnr-ecp5 on LFE5U-85F (CABGA381) at a 50 MHz gate, WITHOUT --timing-allow-fail,
# for several seeds in parallel.  usage: syn/run_pnr.sh [seeds...]   (default 1 2 3)
# config via env: CFG=e4c2 (directory build/syn_<CFG> must contain haar_top.json)
set -u
cd "$(dirname "$0")/.."
CFG=${CFG:-e4c2}
SEEDS=${*:-1 2 3}
D=build/syn_$CFG
mkdir -p build/reports
if [ ! -f $D/haar_top.json ]; then
  e=${CFG:1:1}; c=${CFG:3:1}
  syn/synth.sh $D $e $c 320 240 13 > /dev/null
fi
for s in $SEEDS; do
  nextpnr-ecp5 --85k --package CABGA381 --json $D/haar_top.json --freq 50 --seed $s \
    --placer heap --report $D/pnr_seed$s.json > $D/pnr_seed$s.log 2>&1 &
done
wait
${PYTHON:-python3} scripts/collect_pnr.py $CFG $SEEDS
