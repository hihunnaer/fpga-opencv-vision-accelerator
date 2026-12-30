#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
out="$PWD/build/camera_inspection"
mkdir -p "$out"
python3 common/namespace.py --out "$out/src" camera-isp-3a ccl-blob-dv
isp="$out/src/camera-isp-3a"
ccl="$out/src/ccl-blob-dv"
rtl=("$isp"/*.sv
     "$ccl"/{sdp_ram,axis_skid,frame_guard,morph_open3,record_fifo,axil_regs_rc,cca_core_rc,ccl_top_rc}.sv
     pipelines/inspection/{sobel_axis,inspection_top}.sv
     pipelines/camera_inspection/camera_inspection_top.sv)
if [[ ${CAMERA_INSPECTION_YOSYS:-0} == 1 ]]; then
    yosys -q -l "$out/yosys.log" -p "read_verilog -sv -defer -DSYNTHESIS -I$isp ${rtl[*]};
        hierarchy -check -top camera_inspection_top;
        synth -top camera_inspection_top -run coarse:fine;
        select -assert-none t:\$dlatch t:\$adlatch t:\$dlatchsr t:\$_DLATCH*;
        check -assert; stat"
fi
verilator --cc --exe --build -j "${JOBS:-2}" --assert --top-module camera_inspection_top \
    --Mdir "$out/obj" -CFLAGS "-std=c++17" -I"$isp" common/morph.vlt \
    "${rtl[@]}" "$PWD/pipelines/camera_inspection/sim.cpp" \
    >"$out/compile.log" 2>&1 || { tail -45 "$out/compile.log" >&2; exit 1; }
python3 -B pipelines/camera_inspection/check.py "$out"
