#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
export PYTHONDONTWRITEBYTECODE=1
for tool in verilator ffmpeg ffprobe; do
    command -v "$tool" >/dev/null || { echo "Missing required tool: $tool" >&2; exit 1; }
done
# This entry point must also work before the platform-wide RTL lint run.
make -s -C cores/h264-intra-rtl tables PY="$(command -v python3)"
out=build/compression
python3 common/namespace.py --out "$out/src" camera-isp-3a jpeg-exact
cd "$out"
testdir=../../pipelines/compression
python3 "$testdir/vectors.py" generate
verilator --binary --timing --assert --top-module tb_compression -j "${JOBS:-2}" \
    -Isrc/camera-isp-3a -Isrc/jpeg-exact \
    src/camera-isp-3a/*.sv src/jpeg-exact/*.sv \
    "$testdir/isp_jpeg_top.sv" "$testdir/tb_compression.sv" > compile.log 2>&1 || {
        cat compile.log >&2
        exit 1
    }
obj_dir/Vtb_compression
python3 "$testdir/vectors.py" check
