#!/usr/bin/env bash
# =============================================================================================
# NOT RUN — must be executed on the Vivado host (Vivado 2024.1); no results are claimed.
# =============================================================================================
# Runs vivado/build_ooc.tcl for PATCH=25 and PATCH=31 (sequentially) at 150 MHz on
# xc7z020clg400-1.  Usage:  vivado/run.sh [FREQ_MHZ]      (default 150)
# Requires: Vivado 2024.1 on PATH (source /tools/Xilinx/Vivado/2024.1/settings64.sh).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FREQ="${1:-150}"
command -v vivado >/dev/null || { echo "vivado not on PATH (source Vivado 2024.1 settings64.sh)"; exit 2; }
vivado -version | head -1
mkdir -p "$ROOT/build/vivado"
cd "$ROOT/build/vivado"
for P in 25 31; do
  vivado -mode batch -nojournal -log "vivado_p${P}.log" \
    -source "$ROOT/vivado/build_ooc.tcl" -tclargs "$P" "$FREQ"
done
echo "Reports in build/vivado/p25 and build/vivado/p31 (summary.txt, util_impl.rpt, timing_summary.rpt, power.rpt)"
