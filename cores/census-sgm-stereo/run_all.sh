#!/usr/bin/env bash
# Clean-state run of everything: toolchain check -> golden -> lint -> sim -> coverage ->
# mutation -> cocotb -> formal -> quality -> P&R -> figures -> reports/summary.json
set -euo pipefail
cd "$(dirname "$0")"
[ -d .venv ] || ./scripts/setup.sh
make all "$@"
