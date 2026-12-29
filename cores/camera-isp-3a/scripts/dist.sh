#!/usr/bin/env bash
# Export only the committed files of this core, even in a multi-core checkout.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p dist
archive="dist/camera-isp-3a.zip"
git archive --format=zip --prefix=camera-isp-3a/ -o "$archive" HEAD .
printf "Wrote %s\n" "$archive"
