#!/usr/bin/env bash
# One command from a clean unzip: creates the venv (if missing) and runs every gate.
set -euo pipefail
cd "$(dirname "$0")"
make venv
make all
