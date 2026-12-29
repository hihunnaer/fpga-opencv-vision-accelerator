#!/usr/bin/env bash
# Run in a scratch copy to preserve the full regression's checked-in reports.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p build
work=$(mktemp -d "$PWD/build/smoke.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
cp -r rtl golden tb scripts "$work/"
if [[ -x .venv/bin/python ]]; then
    export PATH="$PWD/.venv/bin:$PATH"
fi
cd "$work"
python3 scripts/check_golden.py
python3 scripts/check_rectify_golden.py
python3 scripts/check_mutants.py
./scripts/lint.sh
python3 scripts/run_rtl.py random
python3 scripts/run_rect.py random
python3 scripts/run_rect.py regs
