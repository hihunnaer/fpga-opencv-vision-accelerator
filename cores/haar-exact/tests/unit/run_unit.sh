#!/bin/bash
# Module-level unit tests with line coverage:
#   haar_engine (NCOPY=1 and NCOPY=2; ROM latency 1 = haar_rom_arb contract, and an in-order
#   1..3-cycle latency stress mode) against golden vectors (tests/unit/engine_vectors.py),
#   haar_rsqrt against the integer / double->float reference.
# Coverage: build/cov/unit_*.dat (merged by scripts/coverage.sh).  Report: build/reports/unit_tests.md
set -e
cd "$(dirname "$0")/../.."
PY=${PYTHON:-python3}
U=build/unit
mkdir -p "$U" build/cov build/reports
NWIN=${UNIT_NWIN:-4000}
NRSQRT=${UNIT_NRSQRT:-200000}

VFLAGS="--cc --exe --build -j 2 -O3 --x-assign unique --x-initial unique -Wno-fatal
  -Wno-WIDTHEXPAND -Wno-WIDTHTRUNC -Wno-UNUSEDSIGNAL -Wno-UNUSEDPARAM -Irtl -Irtl/gen --coverage-line"

build() {   # build <dir> <verilator args...>
  local d=$1
  shift
  verilator $VFLAGS -Mdir "$U/$d" "$@" > "$U/$d.build.log" 2>&1 || { tail -30 "$U/$d.build.log"; exit 1; }
  echo "built $U/$d"
}

for c in 1 2; do
  build vl_engine_c$c --top-module haar_engine -GNCOPY=$c -GROWLEN=321 -GBAW=14 -GTW=6 -GNSTUMPS=2913 \
    -CFLAGS -DNCOPY=$c rtl/haar_engine.sv "$(pwd)/tests/unit/tb_engine.cpp" -o Vtb_engine
done
build vl_rsqrt --top-module haar_rsqrt rtl/haar_rsqrt.sv "$(pwd)/tests/unit/tb_rsqrt.cpp" -o Vtb_rsqrt

$PY tests/unit/engine_vectors.py "$U/engine_vectors.txt" "$NWIN" 1 | tee "$U/engine_vectors.log"

fail=0
rows=()
run() {   # run <name> <cmd...>
  local n=$1
  shift
  if COV_FILE="build/cov/unit_$n.dat" "$@" > "$U/$n.log" 2> "$U/$n.err"; then r=PASS; else r=FAIL; fail=1; fi
  local s
  s=$(grep -E '^tb_' "$U/$n.log" | tail -1)
  echo "$r  $n: $s"
  [ "$r" = PASS ] || head -20 "$U/$n.err"
  rows+=("| $n | $r | $s |")
}
ROM=rtl/gen/cascade_rom.hex
VEC=$U/engine_vectors.txt
run engine_c1_lat1 "$U/vl_engine_c1/Vtb_engine" "$VEC" $ROM 11 1 12 "$U/engine_c1_lat1.sum" +verilator+rand+reset+2 +verilator+seed+11
run engine_c1_lat3 "$U/vl_engine_c1/Vtb_engine" "$VEC" $ROM 12 3 20 "$U/engine_c1_lat3.sum" +verilator+rand+reset+2 +verilator+seed+12
run engine_c2_lat1 "$U/vl_engine_c2/Vtb_engine" "$VEC" $ROM 21 1 12 "$U/engine_c2_lat1.sum" +verilator+rand+reset+2 +verilator+seed+21
run engine_c2_lat3 "$U/vl_engine_c2/Vtb_engine" "$VEC" $ROM 22 3 20 "$U/engine_c2_lat3.sum" +verilator+rand+reset+2 +verilator+seed+22
run rsqrt "$U/vl_rsqrt/Vtb_rsqrt" 1 "$NRSQRT" "$U/rsqrt.sum" +verilator+rand+reset+2 +verilator+seed+1

{
  echo "# Unit tests (tests/unit/run_unit.sh)"
  echo
  echo "Vectors: $(grep -E '^engine vectors' "$U/engine_vectors.log")"
  echo
  echo '```'
  cat "$U/engine_vectors.log"
  echo '```'
  echo
  echo "| run | result | summary |"
  echo "|---|---|---|"
  printf '%s\n' "${rows[@]}"
  echo
  echo "engine runs: lat1 = ROM response exactly one cycle after the grant (haar_rom_arb contract);"
  echo "lat3 = in-order response latency 1..3 cycles (stress: exercises the response drop after a flush)."
  echo "Coverage data: build/cov/unit_*.dat"
  echo
  echo "Unreachable by construction: haar_engine FIFO push+pop with fcnt==2 (the else arm of"
  echo "\`if (fcnt == 2'd1)\` in case 2'b11).  rom_req requires fcnt+inflight < 2, so fcnt+inflight <= 2"
  echo "always (flush/start only lower fcnt); a push needs inflight >= 1, hence fcnt <= 1 at a push,"
  echo "and a pop needs fcnt != 0.  The response-drop path (drop_cnt decrement) is unreachable with"
  echo "the 1-cycle haar_rom_arb latency (no request is granted in the flush cycle, so nothing is in"
  echo "flight after it); it is covered by the lat3 runs only."
} > build/reports/unit_tests.md
echo "unit tests: $([ $fail = 0 ] && echo PASS || echo FAIL) (build/reports/unit_tests.md)"
exit $fail
