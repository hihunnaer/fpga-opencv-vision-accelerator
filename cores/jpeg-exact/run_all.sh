#!/usr/bin/env bash
# One command from a clean checkout to every report. Exits non-zero on any failure.
set -u
cd "$(dirname "$0")"
make venv || exit 1
make all
