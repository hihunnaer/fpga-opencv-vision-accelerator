#!/usr/bin/env bash
# Stage a scratch copy. The original board scripts write into reports/ and docs/.
set -euo pipefail
cd "$(dirname "$0")/.."
case "${1:-}" in
  sim|build) action=$1 ;;
  *) echo 'usage: bash boards/icebreaker.sh {sim|build}' >&2; exit 2 ;;
esac
out="$PWD/build/icebreaker/$action"
mkdir -p "$out"
src=cores/ccl-blob-dv
mkdir -p "$out"/{.venv/bin,docs/img,reports,build}
cp -R "$src"/{rtl,fpga,golden,tb,scripts} "$out/"
ln -sfn "$(command -v python3)" "$out/.venv/bin/python"
if [[ $action == sim ]]; then
    python3 "$out/scripts/ice40_sim.py"
else
    bash "$out/scripts/ice40_build.sh"
fi
