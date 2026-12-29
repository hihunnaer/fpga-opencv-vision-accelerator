#!/usr/bin/env bash
# make dist: zip of the TRACKED files at HEAD (git archive), root folder streamdet/.
# Untracked scratch (review/round*/obj, build/, ...) can never enter the zip.
# Refuses to run when tracked files have uncommitted changes, so the zip == HEAD.
set -euo pipefail
DIST="${1:-../streamdet.zip}"
cd "$(dirname "$0")/.."
if ! git diff --quiet HEAD -- .; then
  echo "make dist: tracked files have uncommitted changes; commit first:" >&2
  git diff --stat HEAD -- . >&2
  exit 1
fi
git archive --format=zip --prefix=streamdet/ -o "$DIST" HEAD:.
echo "wrote $DIST from $(git rev-parse --short HEAD) ($(git ls-files | wc -l) files)"
ls -l "$DIST"
