#!/usr/bin/env bash
# Optional: Yosys (yowasp-yosys) synth_xilinx -family xc7 estimate for isp_top.
# This is a YOSYS estimate, NOT a Vivado result (no Vivado run exists).
# -> build/pnr/xc7/{stat.json,stat.txt,synth_xc7.log}
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
OUT=build/pnr/xc7
mkdir -p "$OUT"
YW="${YOWASP_YOSYS:-$ROOT/.venv/bin/yowasp-yosys}"
[ -x "$YW" ] || { echo "[xc7] yowasp-yosys not found, skipping"; exit 0; }
SRC=$(ls rtl/*.sv | grep -v pnr_wrapper | tr '\n' ' ')
t0=$(date +%s)
nice -n 10 "$YW" -l "$OUT/synth_xc7.log" -q -p "
    read_verilog -sv -Irtl $SRC;
    synth_xilinx -family xc7 -flatten -top isp_top;
    tee -q -o $OUT/stat.json stat -json;
    tee -q -o $OUT/stat.txt stat" > /dev/null
echo $(( $(date +%s) - t0 )) > "$OUT/seconds.txt"
yw_ver=$("$YW" -V 2>/dev/null | head -1 || true)
echo "$yw_ver" > "$OUT/version.txt"
echo "[xc7] done in $(cat "$OUT/seconds.txt") s ($yw_ver)"
