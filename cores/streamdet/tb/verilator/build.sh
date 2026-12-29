#!/usr/bin/env bash
# Build the Verilator full-system harness for one generated top.
#   tb/verilator/build.sh <F> [variant]   variant: "fast" (default) | "sva" (+ tb/sva bind checkers)
#                                          | "ovl" (rtl/generated/F<F>_ovl top, harness -DSD_OVL: video
#                                            overlay output checked too, docs/overlay.md)
# Output: build/verilator/F<F>_<variant>/Vstreamdet_top  (run it from the repo root: $readmemh paths)
#   SD_GEN=<dir> SD_OUT=<dir> tb/verilator/build.sh <F> [fast|sva]   any other generated top (e.g. the
#                                          320x240 shapes top rtl/generated/F4_320, docs/shapes.md)
set -euo pipefail
cd "$(dirname "$0")/../.."
#   tb/verilator/build.sh nano [fast]      nano variant (docs/nano.md): top from $NANO_GEN
#                                          (default rtl/generated/nano) -> build/verilator/nano_fast
#                                          (or $NANO_OUT)
F=$1; VAR=${2:-fast}
OUT=build/verilator/F${F}_${VAR}
EXTRA=()
GEN=rtl/generated/F${F}
CXXDEF=""
if [ "$F" = nano ]; then
  GEN=${NANO_GEN:-rtl/generated/nano}
  OUT=${NANO_OUT:-build/verilator/nano_${VAR}}
  CXXDEF=" -DSD_NANO"
fi
if [ -n "${SD_GEN:-}" ]; then
  GEN=$SD_GEN
  OUT=${SD_OUT:?SD_OUT must be set together with SD_GEN}
fi
# PCB top (2-channel input, 16-bit s_axis_tdata, docs/pcb.md): harness with 32-bit beats
if grep -q '"cin0": 2' "$GEN/params.json" 2>/dev/null; then
  CXXDEF="$CXXDEF -DSD_PCB"
fi
mkdir -p "$OUT"
if [ "$VAR" = sva ]; then
  EXTRA=(-DSD_SVA tb/sva/sd_sva_checkers.sv tb/sva/sd_sva_binds.sv)
fi
if [ "$VAR" = ovl ]; then
  GEN=rtl/generated/F${F}_ovl
  CXXDEF=" -DSD_OVL"
fi
verilator --cc --exe --build -j 2 -O3 --assert \
  --x-assign unique --x-initial unique \
  -Wno-fatal -Wno-lint -Wno-style \
  -Mdir "$OUT" --top-module streamdet_top -Irtl \
  -CFLAGS "-O2 -std=c++17${CXXDEF}" \
  tb/verilator/public.vlt ${GEN}/streamdet_top.sv rtl/sd_*.sv "${EXTRA[@]}" \
  "$PWD/tb/verilator/tb_top.cpp" > "$OUT.build.log" 2>&1 || { tail -40 "$OUT.build.log"; exit 1; }
echo "built $OUT/Vstreamdet_top"
