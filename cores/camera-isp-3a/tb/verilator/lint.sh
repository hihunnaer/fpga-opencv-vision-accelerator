#!/usr/bin/env bash
# RTL lint gate: Verilator -Wall (tops isp_top, pnr_wrapper, isp2_top, pnr_wrapper2, dvi_core,
# camera_isp_csi2_top, pnr_csi2), Yosys
# read/hierarchy/proc/check -assert + latch check, Icarus -g2012 elaboration,
# and a parse of the `ifdef FORMAL` blocks with read_verilog -formal.
# Writes reports/gates/lint.json and build/lint/*.log.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
OUT=build/lint
mkdir -p "$OUT"
PY="${PY:-$ROOT/.venv/bin/python}"
declare -A RES

run() {   # name, command...
    local name="$1"; shift
    if "$@" > "$OUT/$name.log" 2>&1; then RES[$name]=1; echo "[lint] $name: OK"
    else RES[$name]=0; echo "[lint] $name: FAIL (see $OUT/$name.log)"; tail -20 "$OUT/$name.log"; fi
}

SRC=(rtl/*.sv rtl/board/tmds_enc.sv rtl/board/vtg.sv rtl/board/tpg_bayer.sv rtl/board/dvi_core.sv)
for top in isp_top pnr_wrapper isp2_top pnr_wrapper2 dvi_core camera_isp_csi2_top pnr_csi2; do
    run "verilator_${top}" verilator --lint-only -Wall -Irtl -Irtl/board --top-module "$top" "${SRC[@]}"
    run "yosys_${top}" yosys -q -p "read_verilog -sv -Irtl ${SRC[*]}; hierarchy -check -top $top; proc; check -assert; \
select -assert-none t:\$dlatch t:\$adlatch t:\$dlatchsr t:\$sr"
    run "iverilog_${top}" iverilog -g2012 -Irtl -s "$top" -o "$OUT/${top}.vvp" "${SRC[@]}"
done
# formal hooks must parse and elaborate in Yosys (-formal: anyconst, assume, initial)
run "yosys_formal_parse" yosys -q -p "read_verilog -sv -formal rtl/skid_buffer.sv rtl/shadow_regs.sv rtl/frame_guard.sv; \
chparam -set MAX_W 8 -set MAX_H 8 frame_guard; hierarchy -check; prep; check -assert"
run "yosys_formal_parse_csi2" yosys -q -p "read_verilog -sv -formal rtl/csi2_afifo.sv; chparam -set AW 2 csi2_afifo; \
hierarchy -check -top csi2_afifo; prep; check -assert"

# count warnings (Verilator -Wall must be warning-free)
nwarn=$(cat "$OUT"/verilator_*.log | grep -c '^%Warning' || true)
"$PY" - "$nwarn" <<EOF
import sys
sys.path.insert(0, "$ROOT/scripts")
from gate import write_gate
res = {$(for k in "${!RES[@]}"; do printf '"%s": %s, ' "$k" "${RES[$k]}"; done)}
nwarn = int(sys.argv[1])
ok = all(res.values()) and nwarn == 0
write_gate("lint", ok, dict(checks=res, verilator_warnings=nwarn,
           files=sorted(__import__("glob").glob("rtl/*.sv"))),   # relative to $ROOT: no local path in the report
           f"{sum(res.values())}/{len(res)} checks clean, {nwarn} Verilator -Wall warnings")
sys.exit(0 if ok else 1)
EOF
