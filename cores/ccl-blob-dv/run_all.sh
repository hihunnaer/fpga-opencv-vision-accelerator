#!/bin/bash
# Equivalent of `make all` (clean state -> every report). Apt prerequisites: see README "Toolchain".
set -euo pipefail
cd "$(dirname "$0")"
make clean
make all "$@"
