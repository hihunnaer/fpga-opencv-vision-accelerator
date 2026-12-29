#!/usr/bin/env bash
# ECP5 synthesis (yosys 0.33 synth_ecp5).
#   1. full design, top pnr_wrapper -> build/pnr/pnr_wrapper.json (for nextpnr)
#      + build/pnr/stat_full.json, build/pnr/synth_full.log
#   2. every stage module on its own (same parameters as in isp_top, ports
#      become top-level I/O) -> build/pnr/stages/<mod>.{log,stat.json}
# At most 2 yosys processes at once (shared machine), niced.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
OUT=build/pnr
mkdir -p "$OUT/stages"
YOSYS="${YOSYS:-yosys}"
SRC=(rtl/*.sv)

# stage modules (all parameters default to the values isp_top uses)
STAGES=(frame_guard blc lsc win5 dpc awb_stats wb demosaic ccm gamma csc ae_hist af_stats skid_buffer axil_regs)

full() {
    nice -n 10 "$YOSYS" -l "$OUT/synth_full.log" -q -p "
        read_verilog -sv -Irtl ${SRC[*]};
        synth_ecp5 -top pnr_wrapper -json $OUT/pnr_wrapper.json;
        tee -q -o $OUT/stat_full.json stat -json;
        tee -q -o $OUT/stat_full.txt stat" > /dev/null
    echo "[synth] full design: done"
}
stage() {   # module
    local m="$1"
    nice -n 10 "$YOSYS" -l "$OUT/stages/$m.log" -q -p "
        read_verilog -sv -Irtl ${SRC[*]};
        synth_ecp5 -top $m;
        tee -q -o $OUT/stages/$m.stat.json stat -json" > /dev/null
    echo "[synth] stage $m: done"
}
t0=$(date +%s)
# full design in the background, the stages 1-at-a-time next to it (2 procs)
full & pid=$!
rc=0
for m in "${STAGES[@]}"; do stage "$m" || rc=1; done
wait $pid || rc=1
echo "[synth] wall time $(( $(date +%s) - t0 )) s"
echo $(( $(date +%s) - t0 )) > "$OUT/synth_seconds.txt"
exit $rc
