#!/usr/bin/env bash
# Export this core's committed tree, even when it is nested in a larger repository.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p dist
git archive --format=zip --output=dist/census-sgm-stereo.zip HEAD .
ls -l dist/census-sgm-stereo.zip
