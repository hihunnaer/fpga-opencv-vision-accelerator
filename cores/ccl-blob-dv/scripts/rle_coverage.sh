#!/bin/bash
# Verilator line / toggle / user (SVA cover) coverage of the run-length modules (rtl/rle/): product build
# (MAX_W=1024, MAX_LABELS=4096, run FIFO 512) and a small build with a 4-entry run FIFO and an undersized label
# table (MAX_W=8, MAX_LABELS=4: FIFO-full stalls and label overflow reachable), both with tb/sva/rle_sva.sv.
# Runs: the rle_volume pass-1 frame files, random + malformed, back-to-back stream, exhaustive 4x4, register
# stress. Every run's exit code is checked (coverage from a run with an assertion failure or a mismatch is
# rejected) and only this invocation's .dat files are merged (fresh directory build/rle_cov/<stamp>).
set -e
cd "$(dirname "$0")/.."
H=build/vl_rle_cov/harness
U=build/vl_rle_cov_u4/harness
make -C tb/verilator rle MDIR=build/vl_rle_cov HMAX_LABELS=4096 HMAX_W=1024 ASSERT=1 COVERAGE=1 JOBS=4 >/dev/null
make -C tb/verilator rle MDIR=build/vl_rle_cov_u4 HMAX_LABELS=4 HMAX_W=8 RUN_AW=2 ASSERT=1 COVERAGE=1 JOBS=4 >/dev/null
OUT=build/rle_cov/$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p $OUT
ls build/rle_volume/in_f*.bin >/dev/null 2>&1 || { echo "run scripts/rle_volume.py first"; exit 1; }
pids=(); i=0
for f in build/rle_volume/in_f*.bin; do i=$((i+1))
  bp=0.4; [ $((i % 2)) = 1 ] && bp=0.9
  $H --file $f --out $OUT/o_$i.bin --seed $i --gap 0.2 --bp $bp --quiet --cov-file $OUT/vol_$i.dat > $OUT/vol_$i.log 2>&1 &
  pids+=($!); [ $((i % 4)) = 0 ] && { for p in "${pids[@]}"; do wait $p || { echo "FAIL volume chunk"; exit 1; }; done; pids=(); }
done
for p in "${pids[@]}"; do wait $p || { echo "FAIL volume chunk"; exit 1; }; done
$H --random 3000 --seed 41 --gap 0.3 --bp 0.5 --malformed 0.15 --maxw 64 --maxh 64 --quiet --cov-file $OUT/rand.dat > $OUT/rand.log 2>&1 & p1=$!
$H --random 1000 --seed 42 --stream --gap 0.1 --bp 0.2 --quiet --cov-file $OUT/stream.dat > $OUT/stream.log 2>&1 & p2=$!
$H --exhaustive 4 4 --quiet --cov-file $OUT/exh.dat > $OUT/exh.log 2>&1 & p3=$!
$H --regtest 2000 --seed 43 --quiet --cov-file $OUT/reg.dat > $OUT/reg.log 2>&1 & p4=$!
for p in $p1 $p2 $p3 $p4; do wait $p || { echo "FAIL coverage run"; tail -3 $OUT/*.log; exit 1; }; done
# directed: finds of 4..11 hops (staircase merges), RTL == model (incl. STALL_CYCLES) and OpenCV
.venv/bin/python scripts/rle_directed.py $H --cov-file $OUT/directed.dat > $OUT/directed.log 2>&1 || { echo "FAIL directed"; cat $OUT/directed.log; exit 1; }
tail -n1 $OUT/directed.log
$U --random 5000 --seed 44 --gap 0.2 --bp 0.3 --malformed 0.1 --maxw 8 --maxh 8 --quiet --cov-file $OUT/u4_rand.dat > $OUT/u4_rand.log 2>&1 & q1=$!
$U --exhaustive 4 4 --gap 0.2 --bp 0.5 --quiet --cov-file $OUT/u4_exh.dat > $OUT/u4_exh.log 2>&1 & q2=$!
$U --exhaustive 5 3 --quiet --cov-file $OUT/u4_exh53.dat > $OUT/u4_exh53.log 2>&1 & q3=$!
$U --random 3000 --seed 45 --stream --maxw 8 --maxh 8 --quiet --cov-file $OUT/u4_stream.dat > $OUT/u4_stream.log 2>&1 & q4=$!
for p in $q1 $q2 $q3 $q4; do wait $p || { echo "FAIL coverage run"; tail -3 $OUT/*.log; exit 1; }; done
tail -qn1 $OUT/rand.log $OUT/stream.log $OUT/exh.log $OUT/reg.log $OUT/u4_rand.log $OUT/u4_exh.log $OUT/u4_exh53.log $OUT/u4_stream.log
verilator_coverage --write $OUT/merged.dat $OUT/*.dat
. .venv/bin/activate 2>/dev/null || true
python scripts/rle_coverage.py $OUT/merged.dat
