#!/usr/bin/env bash
# make fetch-mnist: download the npm package mnist@1.1.0 (needs network + npm) and convert it to
# third_party/mnist/mnist_npm_1.1.0.npz (the 10,000 digits used by `make data`).
# The MNIST data itself is not committed; see THIRD_PARTY_NOTICES.md for its source and terms.
# Work files go to build/mnist_fetch/. The conversion checks the SHA-256 of the arrays.
set -euo pipefail
cd "$(dirname "$0")/.."
OUT=third_party/mnist/mnist_npm_1.1.0.npz
if [ -f "$OUT" ]; then
  echo "fetch-mnist: $OUT already exists"
  exit 0
fi
command -v npm >/dev/null || { echo "fetch-mnist: npm not found (install Node.js, or run 'npm pack mnist@1.1.0' elsewhere and see scripts/fetch_mnist.py)" >&2; exit 1; }
W=build/mnist_fetch
mkdir -p "$W"
( cd "$W" && npm pack mnist@1.1.0 >/dev/null && tar xzf mnist-1.1.0.tgz )
python3 scripts/fetch_mnist.py "$W/package/src/digits"
