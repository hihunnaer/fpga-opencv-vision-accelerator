#!/usr/bin/env bash
# Build the dual-clock (SYNC=0) and single-clock (SYNC=1) Verilator models of camera_isp_csi2_top.
#   build.sh [out_dir] [--coverage-line]   (coverage: obj_cov_sync0/1, each run writes <dir>/coverage.dat)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
OUT="${1:-$ROOT/build/csi2}"
COV="${2:-}"
RTL="${CSI2_RTL:-$ROOT/rtl}"          # a mutated copy of rtl/ for the csi2_vcx mutants
for sync in 0 1; do
    obj="$OUT/obj_sync$sync"
    [ -n "$COV" ] && obj="$OUT/obj_cov_sync$sync"
    mkdir -p "$obj"
    verilator --cc --exe --build -O3 --x-assign fast --x-initial fast -Wno-fatal -Wno-lint -Wno-style $COV \
        -I"$RTL" --top-module camera_isp_csi2_top -GSYNC=$sync -Mdir "$obj" -j 4 \
        "$ROOT/tb/csi2/harness_csi.cpp" "$RTL"/*.sv > "$obj/build.log" 2>&1 || { tail -30 "$obj/build.log"; exit 1; }
    echo "built $obj/Vcamera_isp_csi2_top"
done
