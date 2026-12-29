#!/bin/bash
# G6: Verilator line coverage of the RTL over a directed + random regression
# (photos, stress patterns incl. tiny frames, back-pressure, stage limit, both bank
# switches, frame errors).  Report: build/reports/coverage.md
set -e
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}
mkdir -p build/reports build/cov
sim/build.sh build/vl_cov 2 1 320 240 13 --coverage-line > /dev/null
sim/build.sh build/vl_cov2 2 2 320 240 13 --coverage-line > /dev/null
$PY scripts/coverage_run.py
tests/unit/run_unit.sh                       # module unit tests -> build/cov/unit_*.dat
# per-module union over instances and runs (verilator_coverage alone takes the minimum)
mkdir -p build/cov/flat
$PY scripts/coverage_flatten.py build/cov/flat/module_union.dat build/cov/*.dat
verilator_coverage --write-info build/cov/merged.info build/cov/flat/module_union.dat > /dev/null
verilator_coverage --annotate build/cov/annotated --annotate-all --annotate-min 1 build/cov/flat/module_union.dat > build/cov/annotate.log
$PY scripts/coverage_report.py
