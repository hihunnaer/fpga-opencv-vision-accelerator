#!/bin/bash
# Verilator line / toggle / user (SVA cover) coverage of the NEW modules of the label-recycling variant and the
# iCE40 demo: cca_core_rc, ccl_top_rc, axil_regs_rc (product params MAX_W=1024, MAX_LABELS=1024, SVA on), the same
# RTL in a deliberately undersized build (MAX_W=8, MAX_LABELS=4, LABEL_CAP=2: allocation refusal reachable), and
# ice40_vga_core with vga_pattern / vga_overlay / fwft_fifo / spram_pair / spram16k (VGA testbench, all 4 patterns).
# Runs: volume_rc frame files, random + malformed, back-to-back stream, exhaustive 4x4, register stress; every run's
# exit code is checked (coverage from a run that hit an assertion or a mismatch is rejected).
set -e
cd "$(dirname "$0")/.."
P=$(pwd)
H=build/vl_rc_cov/harness
U=build/vl_rc_cov_u4/harness
V=build/vl_ice40_cov/vga_tb
make -C tb/verilator rc MDIR=build/vl_rc_cov HMAX_LABELS=1024 HMAX_W=1024 ASSERT=1 COVERAGE=1 JOBS=4 >/dev/null
make -C tb/verilator rc MDIR=build/vl_rc_cov_u4 HMAX_LABELS=4 HMAX_W=8 HCAP=2 ASSERT=1 COVERAGE=1 JOBS=4 >/dev/null
if true; then   # always (re)build: verilator --build is incremental
  verilator --cc --exe --build -O2 --x-assign fast --x-initial fast -Wno-fatal -Wno-lint --coverage-line \
    --coverage-toggle --top-module ice40_vga_core -j 4 --Mdir build/vl_ice40_cov \
    $P/rtl/sdp_ram.sv $P/rtl/fwft_fifo.sv $P/rtl/cca_core_rc.sv $P/rtl/vga_pattern.sv $P/rtl/vga_overlay.sv \
    $P/rtl/spram_pair.sv $P/rtl/spram16k.sv $P/rtl/ice40_vga_core.sv $P/tb/ice40/vga_tb.cpp -o vga_tb >/dev/null
fi
OUT=build/cov_rc/$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p $OUT
ls build/volume_rc/in_*.bin >/dev/null 2>&1 || { echo "run scripts/volume_rc.py first"; exit 1; }
pids=(); i=0
for f in build/volume_rc/in_*.bin; do i=$((i+1))
  bp=0.4; [ $((i % 2)) = 1 ] && bp=0.9          # heavy back-pressure on odd chunks: marker beats wait for r_ready
  $H --file $f --out $OUT/o_$i.bin --seed $i --gap 0.2 --bp $bp --quiet --cov-file $OUT/vol_$i.dat > $OUT/vol_$i.log 2>&1 &
  pids+=($!); [ $((i % 4)) = 0 ] && { for p in "${pids[@]}"; do wait $p || { echo "FAIL volume chunk"; exit 1; }; done; pids=(); }
done
for p in "${pids[@]}"; do wait $p || { echo "FAIL volume chunk"; exit 1; }; done
$H --random 3000 --seed 31 --gap 0.3 --bp 0.5 --malformed 0.15 --maxw 64 --maxh 64 --quiet --cov-file $OUT/rand.dat > $OUT/rand.log 2>&1 & p1=$!
$H --random 1000 --seed 32 --stream --gap 0.1 --bp 0.2 --quiet --cov-file $OUT/stream.dat > $OUT/stream.log 2>&1 & p2=$!
$H --exhaustive 4 4 --quiet --cov-file $OUT/exh.dat > $OUT/exh.log 2>&1 & p3=$!
$H --regtest 2000 --seed 33 --quiet --cov-file $OUT/reg.dat > $OUT/reg.log 2>&1 & p4=$!
for p in $p1 $p2 $p3 $p4; do wait $p || { echo "FAIL coverage run"; tail -3 $OUT/*.log; exit 1; }; done
$U --random 3000 --seed 34 --gap 0.2 --bp 0.3 --malformed 0.1 --maxw 8 --maxh 8 --quiet --cov-file $OUT/u4_rand.dat > $OUT/u4_rand.log 2>&1 & q1=$!
$U --exhaustive 4 4 --quiet --cov-file $OUT/u4_exh.dat > $OUT/u4_exh.log 2>&1 & q2=$!
mkdir -p $OUT/v0 $OUT/v1 $OUT/v2 $OUT/v3 $OUT/vh $OUT/vd
# VGA core: 300 frame periods of moving shapes (bounce reversals), the 3 stress patterns, core-hold windows that end
# a frame with a full pixel FIFO at different offsets (drop / skipped frame / full at SOF / abort pending), and a
# draw-engine hold over 14 frames (late overlays, discarded boxes, box-FIFO drops)
PER=420000
HC=""
for d in $(seq 0 24); do k=$((2 * d + 2)); a=$((k * PER + 2 + 473 * 800 + 384 - 4 + d)); b=$(((k + 1) * PER + 30000))
  HC="$HC$a:$b,"; done
for k in 54 56 58 60; do a=$((k * PER + 100000)); m=$(((k + 1) * PER - 2000 + k)); HC="$HC$a:$m,$((m + 1)):$(((k + 1) * PER + 40000)),"; done
NODISP=1 COV_FILE=$OUT/vga0.dat $V $OUT/v0 300 0 2>/dev/null & q3=$!
COV_FILE=$OUT/vga1.dat $V $OUT/v1 3 1 2>/dev/null & q4=$!
for p in $q1 $q2 $q3 $q4; do wait $p || { echo "FAIL coverage run"; exit 1; }; done
COV_FILE=$OUT/vga2.dat $V $OUT/v2 3 2 2>/dev/null & q5=$!
COV_FILE=$OUT/vga3.dat $V $OUT/v3 3 3 2>/dev/null & q6=$!
NODISP=1 HOLD_CORE=$HC COV_FILE=$OUT/vgah.dat $V $OUT/vh 62 0 2>/dev/null & q7=$!
NODISP=1 HOLD_DRAW=$((2 * PER)):$((16 * PER)) COV_FILE=$OUT/vgad.dat $V $OUT/vd 20 0 2>/dev/null & q8=$!
for p in $q5 $q6 $q7 $q8; do wait $p || { echo "FAIL coverage run"; exit 1; }; done
tail -qn3 $OUT/vh/status.txt $OUT/vd/status.txt
tail -qn1 $OUT/rand.log $OUT/stream.log $OUT/exh.log $OUT/reg.log $OUT/u4_rand.log $OUT/u4_exh.log
verilator_coverage --write $OUT/merged.dat $OUT/*.dat
. .venv/bin/activate 2>/dev/null || true
python scripts/code_coverage_rc.py $OUT/merged.dat
