#!/bin/bash
# Verilator line/toggle/user(cover property) coverage: product params + SVA, merged over the volume frames,
# random+malformed, back-to-back stream, exhaustive 4x4 and the AXI register stress / 1024x1024 frames.
set -e
cd "$(dirname "$0")/.."
H=build/vl_linecov/harness
[ -x $H ] || make -C tb/verilator custom MDIR=build/vl_linecov HMAX_LABELS=4096 HMAX_W=1024 ASSERT=1 COVERAGE=1 EXTRA_VFLAGS=--coverage-user JOBS=4 >/dev/null
rm -rf build/cov; mkdir -p build/cov
ls build/volume/in_*.bin >/dev/null 2>&1 || { echo "run scripts/volume.py first"; exit 1; }
# every run's exit code is checked: coverage from a run that hit an assertion or mismatch is rejected
pids=(); i=0
for f in build/volume/in_*.bin; do i=$((i+1))
  $H --file $f --out build/cov/o_$i.bin --seed $i --gap 0.2 --bp 0.4 --quiet --cov-file build/cov/vol_$i.dat > build/cov/vol_$i.log 2>&1 &
  pids+=($!); [ $((i % 4)) = 0 ] && { for p in "${pids[@]}"; do wait $p || { echo "FAIL volume chunk"; exit 1; }; done; pids=(); }
done
for p in "${pids[@]}"; do wait $p || { echo "FAIL volume chunk"; exit 1; }; done
$H --random 3000 --seed 7 --gap 0.3 --bp 0.5 --malformed 0.15 --maxw 64 --maxh 64 --quiet --cov-file build/cov/rand.dat > build/cov/rand.log 2>&1 & p1=$!
$H --random 1000 --seed 8 --stream --gap 0.1 --bp 0.2 --quiet --cov-file build/cov/stream.dat > build/cov/stream.log 2>&1 & p2=$!
$H --exhaustive 4 4 --quiet --cov-file build/cov/exh.dat > build/cov/exh.log 2>&1 & p3=$!
$H --regtest 3000 --seed 3 --quiet --cov-file build/cov/reg.dat > build/cov/reg.log 2>&1 & p4=$!
for p in $p1 $p2 $p3 $p4; do wait $p || { echo "FAIL coverage run"; tail -3 build/cov/*.log; exit 1; }; done
tail -qn1 build/cov/rand.log build/cov/stream.log build/cov/exh.log build/cov/reg.log
verilator_coverage --write build/cov/merged.dat build/cov/*.dat
. .venv/bin/activate 2>/dev/null || true
python scripts/code_coverage.py build/cov/merged.dat
