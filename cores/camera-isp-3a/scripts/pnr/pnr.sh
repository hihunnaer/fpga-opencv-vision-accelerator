#!/usr/bin/env bash
# nextpnr-ecp5 place & route of build/pnr/pnr_wrapper.json
# (LFE5U-85F, CABGA381, speed 6), 3 seeds x 2 targets:
#   f50 : 50 MHz,    NO --timing-allow-fail (nextpnr exits non-zero on a miss)
#   f74 : 74.25 MHz, --timing-allow-fail (informational)
# At most 2 nextpnr processes at once (shared 4-vCPU machine), niced.
# Then ecppack the best passing 50 MHz run -> build/pnr/isp_50mhz.bit.
# Full logs: build/pnr/runs/<tag>.log; exit codes: build/pnr/runs/<tag>.rc
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
OUT=build/pnr
RUNS=$OUT/runs
rm -rf "$RUNS"; mkdir -p "$RUNS"
JSON=$OUT/pnr_wrapper.json
SEEDS="${SEEDS:-1 2 3}"
JOBS="${PNR_JOBS:-2}"
[ -f "$JSON" ] || { echo "[pnr] $JSON missing: run make synth first"; exit 1; }

run_one() {   # tag freq seed allowfail
    local tag="$1" freq="$2" seed="$3" allow="$4"
    local extra=()
    [ "$allow" = 1 ] && extra+=(--timing-allow-fail)
    local t0; t0=$(date +%s)
    nice -n 10 nextpnr-ecp5 --85k --package CABGA381 --speed 6 \
        --json "$JSON" --textcfg "$RUNS/$tag.config" \
        --freq "$freq" --seed "$seed" "${extra[@]}" \
        --report "$RUNS/$tag.report.json" \
        --log "$RUNS/$tag.log" -q > "$RUNS/$tag.stdout" 2>&1
    local rc=$?
    echo "$rc" > "$RUNS/$tag.rc"
    echo $(( $(date +%s) - t0 )) > "$RUNS/$tag.seconds"
    echo "[pnr] $tag (freq $freq MHz, seed $seed): rc=$rc, $(( $(date +%s) - t0 )) s"
}
export -f run_one
export JSON RUNS

t0=$(date +%s)
jobs_list=()
for s in $SEEDS; do jobs_list+=("f50_s$s 50 $s 0"); done
for s in $SEEDS; do jobs_list+=("f74_s$s 74.25 $s 1"); done
printf '%s\n' "${jobs_list[@]}" | xargs -P "$JOBS" -L 1 bash -c 'run_one "$@"' _
echo $(( $(date +%s) - t0 )) > "$OUT/pnr_seconds.txt"

# best passing 50 MHz run (highest final Fmax) -> bitstream
best=$("$ROOT/.venv/bin/python" "$ROOT/scripts/pnr/ppa.py" --best50)
rm -f "$OUT/isp_50mhz.bit"
if [ -n "$best" ]; then
    echo "[pnr] ecppack $best -> $OUT/isp_50mhz.bit"
    nice -n 10 ecppack --compress "$RUNS/$best.config" "$OUT/isp_50mhz.bit" \
        || echo "[pnr] ecppack FAILED"
    echo "$best" > "$OUT/isp_50mhz.src"
else
    echo "[pnr] no passing 50 MHz run, no bitstream"
fi
echo "[pnr] wall time $(( $(date +%s) - t0 )) s"
