#!/usr/bin/env bash
# Use the checked-in test vectors and an existing Vitis HLS installation.
set -euo pipefail

mode=${1-cosim}
if (( $# > 1 )) || [[ ! $mode =~ ^(csim|synth|cosim|export)$ ]]; then
    echo "Usage: $0 [csim|synth|cosim|export]" >&2
    exit 2
fi

cd "$(dirname "${BASH_SOURCE[0]}")/.."
hls=${VITIS_HLS:-vitis_hls}
if ! command -v "$hls" >/dev/null; then
    echo "Cannot find $hls. Source the Vitis HLS settings or set VITIS_HLS to its executable." >&2
    exit 127
fi
mkdir -p build
"$hls" -f scripts/run_hls.tcl "$mode" 2>&1 | tee build/hls_run.log
