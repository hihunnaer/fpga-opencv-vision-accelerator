#!/bin/bash
# One command from a clean checkout to every report:
#   ./run_all.sh            (installs toolchain if root, fetches real RAW, runs make all)
set -o pipefail
cd "$(dirname "$0")"
bash scripts/setup.sh || exit 1
make all 2>&1 | tee reports/make_all.log
exit ${PIPESTATUS[0]}
