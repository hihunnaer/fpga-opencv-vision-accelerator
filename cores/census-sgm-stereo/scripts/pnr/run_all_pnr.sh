#!/usr/bin/env bash
# All PPA runs, 4 in parallel: D64/P4 gate x 3 seeds (20 MHz, no --timing-allow-fail),
# D64/P3 and D32/P4 one report seed each, then ecppack + yowasp synth_xilinx estimate.
set -uo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
S=$ROOT/scripts/pnr/run_pnr.sh
mkdir -p "$ROOT/reports/pnr"
# synthesize the three configurations first (in parallel)
for cfg in "64 4 -" "64 3 -" "32 4 -" "64 4 ii2" "64 4 lrusp" "64 4 c7" "128 3 -" "64 4 rect" "64 4 rectii2" "64 4 rectonly"; do
  set -- $cfg
  V=$3; [ "$V" = - ] && V=
  ( PNR_VARIANT=$V $S synth_only $1 $2 0 none 2>/dev/null || true ) &
done
wait
rm -f "$ROOT"/reports/pnr/*.result.json
# II=1 gate (20 MHz, 3 seeds) + ablations, then the stretch variants:
#   ii2    : II=2, gate at ${II2_GATE_MHZ:-50} MHz on 3 seeds (no --timing-allow-fail)
#   lrusp  : LR check + uniqueness + Q4 sub-pixel, one report seed (resource cost)
#   rect   : v2.0 stereo_top (rectification + SGM), 20 MHz gate on 3 seeds; rectii2: the same with II=2, three report
#            seeds with a 50 MHz target (not a gate: one of the three seeds misses it by 0.4 MHz)
#   rectonly: the rectification front end alone, one report seed
#   c7     : census 7x7, one report seed;  D=128 PATHS=3, one report seed (D=128 PATHS=4 does not fit the 85F)
printf "report 128 3 1 -\ngate 64 4 1 -\ngate 64 4 2 -\ngate 64 4 3 -\nreport 64 3 1 -\nreport 32 4 1 -\ngate 64 4 1 ii2\ngate 64 4 2 ii2\ngate 64 4 3 ii2\nreport 64 4 1 lrusp\nreport 64 4 1 c7\ngate 64 4 1 rect\ngate 64 4 2 rect\ngate 64 4 3 rect\nreport 64 4 1 rectii2\nreport 64 4 2 rectii2\nreport 64 4 3 rectii2\nreport 64 4 1 rectonly\n" | \
  xargs -P 4 -L 1 bash -c 'F=20; case "$5" in ii2|rectii2) F=${II2_GATE_MHZ:-50};; rectonly) F=60;; esac; V=$5; [ "$V" = - ] && V=; PNR_VARIANT=$V $0 $1 $2 $3 $4 $([ $1 = gate ] && echo gate || echo report) $F' "$S"
RC=$?
# bitstreams (v1.x and v2.0 top level) from the first passing gate seed; old outputs removed first
rm -f "$ROOT/build/pnr/sgm_D64_P4.bit" "$ROOT/reports/pnr/bitstream.txt" "$ROOT/build/pnr/stereo_D64_P4.bit" "$ROOT/reports/pnr/bitstream_rect.txt"
BIT_BAD=0
bitstream() {   # <variant suffix> <output .bit> <report>
  for s in 1 2 3; do
    if grep -q '"rc":0' "$ROOT/reports/pnr/gate_D64_P4$1_s$s.result.json" 2>/dev/null; then
      ecppack --compress "$ROOT/build/pnr/gate_D64_P4$1_s$s.config" "$2" && stat -c "%s bytes" "$2" > "$3" && echo "seed $s" >> "$3" && return 0
      return 1
    fi
  done
  return 1
}
bitstream "" "$ROOT/build/pnr/sgm_D64_P4.bit" "$ROOT/reports/pnr/bitstream.txt" || BIT_BAD=1
bitstream _rect "$ROOT/build/pnr/stereo_D64_P4.bit" "$ROOT/reports/pnr/bitstream_rect.txt" || BIT_BAD=1
# Xilinx estimate (synthesis only, yowasp-yosys)
cd "$ROOT/rtl"
. "$ROOT/.venv/bin/activate"
yowasp-yosys -l "$ROOT/reports/pnr/synth_xc7_D64_P4.log" -p "read_verilog -sv sdp_ram.sv sdp_banked.sv min_tree.sv argmin_tree.sv census5x5.sv census_win.sv cost_unit.sv path_h.sv path_diag.sv post_wta.sv sgm_core.sv median3x3.sv axil_regs.sv frame_guard.sv sgm_top.sv; chparam -set D 64 -set PATHS 4 sgm_top; synth_xilinx -family xc7 -flatten -top sgm_top" > /dev/null 2>&1
echo ALL_PNR_DONE
[ $RC -ne 0 ] && exit $RC
exit $BIT_BAD
