#!/usr/bin/env bash
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
cd "$here/../.."
out="$PWD/build/localization"
mkdir -p "$out"
python3 common/namespace.py --out "$out/src" camera-isp-3a fast-brief-engine
isp="$out/src/camera-isp-3a"
fbe="$out/src/fast-brief-engine"
if [[ ${LOCALIZATION_YOSYS:-0} == 1 ]]; then
    (
        cd "$out"
        yosys -q -l yosys.log -p '
            read_verilog -sv -defer -DSYNTHESIS -I src/camera-isp-3a -I src/fast-brief-engine src/camera-isp-3a/*.sv src/fast-brief-engine/*.sv ../../pipelines/localization/localization_top.sv
            hierarchy -check -top localization_top
            synth -top localization_top -run coarse:fine
            select -assert-none t:$dlatch t:$adlatch t:$dlatchsr t:$_DLATCH*
            check -assert
            stat'
    )
fi
verilator --cc --exe --build -j "${JOBS:-2}" --assert --top-module localization_top \
    --Mdir "$out/obj" -CFLAGS "-std=c++17" -I"$isp" -I"$fbe" \
    "$isp"/*.sv "$fbe"/*.sv "$here/localization_top.sv" "$here/sim.cpp" \
    >"$out/compile.log" 2>&1 || { cat "$out/compile.log" >&2; exit 1; }
python3 -B "$here/check.py" "$out"
