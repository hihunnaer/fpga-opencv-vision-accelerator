#!/usr/bin/env bash
# P&R seed gate (v2.2): run nextpnr-ecp5 for EVERY listed seed on an existing yosys netlist (unlike
# syn/synth_ecp5.sh, which stops at the first seed that meets timing).
#   syn/pnr_seeds.sh <out dir with syn.json> <seed> [seed ...]
# Same options as syn/synth_ecp5.sh: --85k --package CABGA381 --freq $FREQ (default 50), NO
# --timing-allow-fail (rc 1 = timing failed). Writes <out>/pnr_s<seed>.{log,report.json} and appends one
# line per seed to <out>/seeds.tsv (seed, rc, Fmax, seconds). Summary: python3 syn/pnr_gate.py.
set -uo pipefail
cd "$(dirname "$0")/.."
OUT=$1; shift
FREQ=${FREQ:-50}
[ -f "$OUT/syn.json" ] || { echo "no $OUT/syn.json (run syn/synth_ecp5.sh first)"; exit 2; }
if [ "$#" -eq 0 ]; then echo "expected at least one seed" >&2; exit 2; fi
failed=0
for s in "$@"; do
  t0=$(date +%s)
  nextpnr-ecp5 --85k --package CABGA381 --json "$OUT/syn.json" --freq "$FREQ" --seed "$s" \
      --report "$OUT/pnr_s$s.report.json" --log "$OUT/pnr_s$s.log" -q > /dev/null 2>&1
  rc=$?
  if [ "$rc" -ne 0 ]; then failed=1; fi
  t1=$(date +%s)
  fmax=$(grep "Max frequency" "$OUT/pnr_s$s.log" | tail -1 | sed -E 's/.*: ([0-9.]+) MHz.*/\1/')
  printf '%s\t%s\t%s\t%s\n' "$s" "$rc" "${fmax:-?}" "$((t1 - t0))" >> "$OUT/seeds.tsv"
  echo "$OUT seed $s: nextpnr rc=$rc, Fmax=${fmax:-?} MHz (target $FREQ), $((t1 - t0)) s"
done
exit "$failed"
