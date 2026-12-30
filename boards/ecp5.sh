#!/usr/bin/env bash
# Pin-independent implementation experiment. Not a board image.
set -euo pipefail
cd "$(dirname "$0")/.."
dir=build/ecp5
mkdir -p "$dir"
files=(cores/ccl-blob-dv/rtl/{sdp_ram,axis_skid,frame_guard,morph_open3,record_fifo,axil_regs_rc,cca_core_rc,ccl_top_rc}.sv pipelines/inspection/{sobel_axis,inspection_top}.sv)
yosys -ql "$dir/synth.log" -p "read_verilog -sv ${files[*]}; synth_ecp5 -top inspection_top -json $dir/top.json; check -assert"
failed=0
for seed in 1 2 3; do
    nextpnr-ecp5 --85k --package CABGA381 --speed 6 --freq 50 --seed "$seed" \
        --json "$dir/top.json" --report "$dir/seed-$seed.json" > "$dir/seed-$seed.log" 2>&1 || failed=1
    grep 'Max frequency' "$dir/seed-$seed.log" | tail -1 || failed=1
done
exit "$failed"
