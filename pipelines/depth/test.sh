#!/usr/bin/env bash
# Run from any working directory. Keep generated RTL and simulation out of cores/.
set -euo pipefail
cd "$(dirname "$0")/../.."
out="$PWD/build/depth"
mkdir -p "$out"
work=$(mktemp -d "$out/run.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
python3 common/namespace.py --out "$work/src" census-sgm-stereo ccl-blob-dv
st="$work/src/census-sgm-stereo"
cc="$work/src/ccl-blob-dv"
rtl=("$st"/*.sv
     "$cc"/{sdp_ram,axis_skid,frame_guard,morph_open3,axil_regs_rc,record_fifo,cca_core_rc,ccl_top_rc}.sv
     pipelines/depth/depth_boxes.sv)
if [[ ${DEPTH_YOSYS:-0} == 1 ]]; then
    yosys -q -l "$work/yosys.log" -p "read_verilog -sv -I$st ${rtl[*]};
        hierarchy -check -top depth_boxes; proc; check -assert;
        select -assert-none t:\$dlatch t:\$adlatch t:\$dlatchsr t:\$_DLATCH*;
        opt; check -assert; stat"
    mv "$work/yosys.log" "$out/yosys.log"
fi
verilator --cc --exe --build -j 2 --top-module depth_boxes --Mdir "$work/obj" \
    -I"$st" common/morph.vlt "$st"/lint_waivers.vlt "${rtl[@]}" \
    "$PWD/pipelines/depth/sim.cpp" >"$work/compile.log" 2>&1 || {
        cat "$work/compile.log" >&2
        exit 1
    }
python3 -B pipelines/depth/check.py "$work/obj/Vdepth_boxes" "$work"
mv "$work/preview.png" "$out/preview.png"
mv "$work/metrics.json" "$out/metrics.json"
