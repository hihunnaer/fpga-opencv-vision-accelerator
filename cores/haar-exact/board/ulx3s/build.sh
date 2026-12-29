#!/bin/bash
# ULX3S DVI demo: one command from sources to bitstream (bitstream built, NOT tested on hardware).
#   board/ulx3s/build.sh            generate ROM contents (if missing), synthesize, place & route,
#                                   pack -> board/ulx3s/build/haar_ulx3s.bit
#   board/ulx3s/build.sh --sim      also run the reduced (96x72) full-chip simulation first
#   env: SEED (nextpnr seed, default 1), PYTHON, REGEN=1 (regenerate gen/*)
# Tools: yosys 0.33 (synth_ecp5), nextpnr-ecp5 0.6, ecppack (prjtrellis); Python only for gen/.
# Steps run one after another (one heavy process at a time).
set -e
cd "$(dirname "$0")/../.."
PYTHON=${PYTHON:-python3}
SEED=${SEED:-1}
B=board/ulx3s
OUT=$B/build
mkdir -p $OUT

# 1. ROM contents: test image, CSR write list (driver Config(320,240).csr_writes(bank=0)),
#    display-only scale lookup, golden expectation
if [ -n "$REGEN" ] || [ ! -f $B/gen/img_320x240.hex ]; then
  PYTHONDONTWRITEBYTECODE=1 $PYTHON $B/gen_demo_data.py $B/gen
fi
if [ "$1" = "--sim" ]; then
  $B/sim/run_sim.sh sim 200 2
fi

# 2. synthesis
RTL="rtl/haar_ram.sv rtl/haar_rsqrt.sv rtl/haar_engine.sv rtl/haar_rom.sv rtl/haar_wq.sv rtl/haar_producer.sv rtl/haar_csr.sv rtl/haar_top.sv"
BRTL="$B/rtl/ecp5_pll.sv $B/rtl/dvi_tx.sv $B/rtl/haar_demo.sv $B/rtl/ulx3s_haar_top.sv"
cat > $OUT/synth.ys <<EOF
read_verilog -defer -sv -DSYNTHESIS -Irtl -Irtl/gen $RTL $BRTL
hierarchy -top ulx3s_haar_top
synth_ecp5 -top ulx3s_haar_top -json $OUT/haar_ulx3s.json
tee -o $OUT/stat.txt stat
EOF
echo "== yosys"
yosys -q -l $OUT/yosys.log $OUT/synth.ys > /dev/null
grep -E "LUT4|TRELLIS_FF|DP16KD|MULT18X18D|TRELLIS_DPR16X4|CCU2C|EHXPLLL|ODDRX1F" $OUT/stat.txt | tail -8

# 3. place & route on LFE5U-85F CABGA381.  Clock constraints come from the LPF
#    (25 MHz input, FREQUENCY NET for the 125 / 50 / 25 MHz PLL outputs).  No
#    --timing-allow-fail: the run fails if any clock domain misses its target.
echo "== nextpnr-ecp5 (seed $SEED)"
nextpnr-ecp5 --85k --package CABGA381 --json $OUT/haar_ulx3s.json --lpf $B/ulx3s_haar.lpf \
  --textcfg $OUT/haar_ulx3s.config --report $OUT/pnr_report.json --seed $SEED \
  > $OUT/pnr.log 2>&1 || { tail -40 $OUT/pnr.log; exit 1; }
grep -E "Max frequency for clock|Info: +(TRELLIS_COMB|TRELLIS_FF|DP16KD|MULT18X18D|EHXPLLL|TRELLIS_IO):" $OUT/pnr.log | tail -12

# 4. bitstream
echo "== ecppack"
ecppack --compress $OUT/haar_ulx3s.config $OUT/haar_ulx3s.bit
ls -l $OUT/haar_ulx3s.bit
echo "bitstream built, NOT tested on hardware: $OUT/haar_ulx3s.bit"
