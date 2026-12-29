#!/usr/bin/env bash
# Export only the committed files of this core, even in a multi-core checkout.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p dist
archive="dist/ccl-blob-dv.zip"
git archive --format=zip --prefix=ccl-blob-dv/ -o "$archive" HEAD .
printf "Wrote %s\n" "$archive"
