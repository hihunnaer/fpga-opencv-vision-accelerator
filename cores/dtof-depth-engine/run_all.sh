#!/usr/bin/env bash
# One command from a clean checkout to every report.
set -euo pipefail
cd "$(dirname "$0")"
make clean
make all "$@"
echo "ALL DONE — see reports/summary.json and STATUS.md"
