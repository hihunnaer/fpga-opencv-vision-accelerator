#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
out="$PWD/build/inspection"
mkdir -p "$out"
verilator --cc --exe --build -j 2 --top-module inspection_top common/morph.vlt --Mdir "$out/obj" \
    cores/ccl-blob-dv/rtl/{sdp_ram,axis_skid,frame_guard,morph_open3,record_fifo,axil_regs_rc,cca_core_rc,ccl_top_rc}.sv \
    pipelines/inspection/{sobel_axis,inspection_top}.sv "$PWD/pipelines/inspection/sim.cpp" \
    >"$out/compile.log" 2>&1 || { tail -40 "$out/compile.log"; exit 1; }
python3 pipelines/inspection/check.py "$@"
