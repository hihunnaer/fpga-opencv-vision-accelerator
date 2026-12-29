#!/bin/bash
# PPA flow: yosys synth_ecp5 (product build) -> resource gate -> nextpnr-ecp5 on 5 seeds at the 75 MHz gate
# (no --timing-allow-fail) + 100 MHz target report (with --timing-allow-fail) -> ecppack bitstream ->
# yowasp-yosys synth_xilinx estimate for xc7z020. Writes reports/ppa.md, reports/ppa.json, reports/pnr/*.log
set -u
cd "$(dirname "$0")/.."
ROOT=$PWD
B=build/ppa; mkdir -p $B reports/pnr
RTL="rtl/sdp_ram.sv rtl/axis_skid.sv rtl/eof_scanner.sv rtl/cca_core.sv rtl/record_fifo.sv rtl/axil_regs.sv rtl/frame_guard.sv rtl/morph_open3.sv rtl/ccl_top.sv rtl/pnr_wrapper.sv"
SEEDS=${SEEDS:-"1 2 3 4 5"}
GATE=${GATE:-75}
TARGET=${TARGET:-100}

echo "== synth_ecp5"
yosys -q -l $B/synth_ecp5.log -p "read_verilog -sv $RTL; synth_ecp5 -top pnr_wrapper -json $B/pnr.json; tee -o $B/stat_ecp5.txt stat" >/dev/null || exit 1
LUT=$(awk '/LUT4/{v=$2} END{print v}' $B/stat_ecp5.txt); EBR=$(awk '/DP16KD/{v=$2} END{print v+0}' $B/stat_ecp5.txt)
FF=$(awk '/TRELLIS_FF/{v=$2} END{print v+0}' $B/stat_ecp5.txt); DSP=$(awk '/MULT18X18D/{v=$2} END{print v+0}' $B/stat_ecp5.txt)
LATCH=$(grep -ci "latch inferred for signal" $B/synth_ecp5.log | head -1); LATCH=$(grep -c "Latch inferred" $B/synth_ecp5.log)
echo "LUT4=$LUT DP16KD=$EBR FF=$FF MULT=$DSP latches=$LATCH"
RES_OK=1
[ "$EBR" -ge 30 ] && [ "$EBR" -le 40 ] && [ "$LUT" -lt 6000 ] && [ "$LATCH" -eq 0 ] || RES_OK=0

echo "== nextpnr gate ${GATE} MHz, seeds: $SEEDS (parallel)"
for s in $SEEDS; do
  ( nextpnr-ecp5 --85k --package CABGA381 --speed 6 --freq $GATE --seed $s --json $B/pnr.json \
      --textcfg $B/gate_s$s.config -l reports/pnr/gate_${GATE}MHz_seed$s.log >/dev/null 2>&1; echo $? > $B/gate_s$s.rc ) &
done; wait
echo "== nextpnr target ${TARGET} MHz report (timing-allow-fail), seeds: $SEEDS"
for s in $SEEDS; do
  ( nextpnr-ecp5 --85k --package CABGA381 --speed 6 --freq $TARGET --seed $s --json $B/pnr.json --timing-allow-fail \
      --textcfg $B/target_s$s.config -l reports/pnr/target_${TARGET}MHz_seed$s.log >/dev/null 2>&1 ) &
done; wait
GATE_OK=1; ROWS=""
for s in $SEEDS; do
  rc=$(cat $B/gate_s$s.rc); fg=$(grep "Max frequency for clock" reports/pnr/gate_${GATE}MHz_seed$s.log | tail -1 | sed -E 's/.*: ([0-9.]+) MHz.*/\1/')
  ft=$(grep "Max frequency for clock" reports/pnr/target_${TARGET}MHz_seed$s.log | tail -1 | sed -E 's/.*: ([0-9.]+) MHz.*/\1/')
  [ "$rc" = "0" ] || GATE_OK=0
  ROWS="$ROWS| $s | $rc | $fg | $ft |\n"
done
BEST=$(for s in $SEEDS; do [ "$(cat $B/gate_s$s.rc)" = 0 ] && echo $s; done | head -1)
if [ -n "$BEST" ]; then
  ecppack --compress $B/gate_s$BEST.config $B/ccl_blob_ecp5.bit && cp $B/ccl_blob_ecp5.bit reports/pnr/ && echo "bitstream from seed $BEST"
fi
UTIL=$(grep -E "TRELLIS_SLICE|TRELLIS_IO|DP16KD|MULT18X18D|TRELLIS_COMB|TRELLIS_FF" reports/pnr/gate_${GATE}MHz_seed${BEST:-1}.log | head -6 | sed 's/Info://')

echo "== yowasp synth_xilinx (xc7z020 estimate)"
# stderr kept in $B/synth_xilinx.err; one retry (a clean-room run once lost this step silently on the first yowasp start)
rm -f $B/stat_xilinx.txt
for try in 1 2; do
  yowasp-yosys -q -l $B/synth_xilinx.log -p "read_verilog -sv $RTL; synth_xilinx -family xc7 -flatten -top pnr_wrapper; tee -o $B/stat_xilinx.txt stat" >$B/synth_xilinx.err 2>&1
  rc=$?; [ $rc -eq 0 ] && [ -s $B/stat_xilinx.txt ] && break
  echo "yowasp synth_xilinx attempt $try failed (rc=$rc):"; tail -20 $B/synth_xilinx.err
done
[ -s $B/stat_xilinx.txt ] || { echo "ERROR: xc7z020 estimate not produced"; exit 1; }
XL=$(awk '$1 ~ /^[0-9]+$/ && $2 ~ /^(LUT[1-6]|FD[RSCP]E|RAMB18E1|RAMB36E1|DSP48E1|CARRY4|MUXF[78]|RAM[0-9A-Z]+)$/ {printf "%s=%s ", $2, $1}' $B/stat_xilinx.txt)
XLUT=$(awk '$1 ~ /^[0-9]+$/ && $2 ~ /^LUT[1-6]$/ {s+=$1} END{print s+0}' $B/stat_xilinx.txt)
XFF=$(awk '$1 ~ /^[0-9]+$/ && $2 ~ /^FD[RSCP]E$/ {s+=$1} END{print s+0}' $B/stat_xilinx.txt)
XB36=$(awk '$1 ~ /^[0-9]+$/ && $2 == "RAMB36E1" {s+=$1} END{print s+0}' $B/stat_xilinx.txt); XB18=$(awk '$1 ~ /^[0-9]+$/ && $2 == "RAMB18E1" {s+=$1} END{print s+0}' $B/stat_xilinx.txt)

cat > reports/ppa.md <<MD
# PPA report (product build: MAX_W=1024, MAX_LABELS=4096)

## Lattice ECP5 LFE5U-85F-6 CABGA381 (yosys $(yosys -V | awk '{print $2}') synth_ecp5 + nextpnr-ecp5 0.6)
| Resource | Used | Gate |
|---|---|---|
| LUT4 | $LUT | < 6,000 |
| TRELLIS_FF | $FF | |
| DP16KD (EBR) | $EBR | 35 +- 5 |
| MULT18X18D | $DSP | |
| Latches | $LATCH | 0 |
Resource gate: $( [ $RES_OK = 1 ] && echo PASS || echo FAIL )

### Timing (5 seeds)
Gate run at ${GATE} MHz **without** --timing-allow-fail (nextpnr exits 1 on failure); target run at ${TARGET} MHz with
--timing-allow-fail; Fmax = last 'Max frequency for clock' line of each log.

| seed | gate exit code (${GATE} MHz) | Fmax in gate run (MHz) | Fmax in ${TARGET} MHz run (MHz) |
|---|---|---|---|
$(printf "$ROWS")
Timing gate (all seeds pass ${GATE} MHz): $( [ $GATE_OK = 1 ] && echo PASS || echo FAIL ).
Bitstream: reports/pnr/ccl_blob_ecp5.bit (ecppack, seed ${BEST:-none}).

Post-P&R utilisation (seed ${BEST:-1}):
\`\`\`
$UTIL
\`\`\`

## Xilinx xc7z020 estimate (yowasp-yosys synth_xilinx, synthesis only, no P&R)
LUT: $XLUT, FF: $XFF, RAMB36E1: ${XB36:-0}, RAMB18E1: ${XB18:-0}

Cells: $XL

Vivado out-of-context implementation at 150 MHz: scripts/vivado/impl_xc7z020.tcl — **NOT RUN (needs a Vivado host)**.
MD
python3 - <<PY
import json
json.dump(dict(lut4=int("$LUT"), ff=int("$FF"), dp16kd=int("$EBR"), mult=int("$DSP"), latches=int("$LATCH"),
               resource_gate=bool($RES_OK), timing_gate=bool($GATE_OK), gate_mhz=$GATE, target_mhz=$TARGET,
               xc7z020=dict(lut=int("$XLUT"), ff=int("$XFF"), ramb36=int("${XB36:-0}" or 0), ramb18=int("${XB18:-0}" or 0))),
          open("reports/ppa.json","w"), indent=2)
PY
cat reports/ppa.md
[ $RES_OK = 1 ] && [ $GATE_OK = 1 ]
