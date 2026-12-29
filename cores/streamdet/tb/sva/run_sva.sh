#!/usr/bin/env bash
# Build + run the Verilator SVA bench for the periphery modules (from the repo root).
set -euo pipefail
cd "$(dirname "$0")/../.."
OUT=build/sva_periph
rm -rf "$OUT"
verilator --binary --timing --assert -Wno-fatal -Wno-lint -Wno-style \
  -Mdir "$OUT" --top-module tb_sva_periph \
  rtl/sd_fifo.sv rtl/sd_in_stage.sv rtl/sd_maxpool2.sv rtl/sd_peak.sv rtl/sd_det_fmt.sv \
  rtl/sd_axil_csr.sv tb/sva/sd_sva_checkers.sv tb/sva/sd_sva_binds.sv tb/sva/tb_sva_periph.sv \
  > "$OUT.build.log" 2>&1 || { cat "$OUT.build.log"; exit 1; }
"$OUT/Vtb_sva_periph" | tee "$OUT.log"
grep -q "SVA PASS" "$OUT.log"
! grep -qiE "assert|error" "$OUT.log"
