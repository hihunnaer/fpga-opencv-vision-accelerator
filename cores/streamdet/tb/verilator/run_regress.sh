#!/usr/bin/env bash
# Full-system Verilator regression (gates a-e). Exit != 0 on any failure.
#   tb/verilator/run_regress.sh [-j N] [--F 16,4] [--quick] [--no-build]
set -uo pipefail
cd "$(dirname "$0")/../.."
exec python3 tb/verilator/run_regress.py "$@"
