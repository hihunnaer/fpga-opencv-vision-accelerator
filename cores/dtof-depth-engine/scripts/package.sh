#!/usr/bin/env bash
# Export only the committed files of this core, even in a multi-core checkout.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p dist
version=${1:-}
archive="dist/dtof-depth-engine${version:+-$version}.zip"
git archive --format=zip --prefix=dtof-depth-engine/ -o "$archive" HEAD .
printf "Wrote %s\n" "$archive"
