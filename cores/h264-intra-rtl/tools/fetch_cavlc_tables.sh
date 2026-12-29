#!/usr/bin/env bash
# =============================================================================
#  Regenerate the CAVLC VLC tables (golden/cavlc_tables.py, rtl/h264_cavlc_tables.svh).
#
#  These two files are derived from FFmpeg's libavcodec/h264_cavlc.c
#  (LGPL-2.1-or-later; the tables there transcribe ITU-T H.264 Tables 9-5,
#  9-7 .. 9-10).  To keep FFmpeg-derived content out of this MIT repository they
#  are not committed; this script downloads h264_cavlc.c at a pinned FFmpeg
#  commit, verifies its SHA-256, parses it (tools/gen_cavlc_tables.py), emits the
#  SystemVerilog functions (tools/gen_cavlc_rtl.py) and verifies the SHA-256 of
#  both outputs, so every build uses exactly the tables the results were made with.
#
#  Offline: set FFMPEG_H264_CAVLC_C=/path/to/h264_cavlc.c (same commit).
#  Called by `make tables` (a prerequisite of every Makefile target that needs it).
# =============================================================================
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
PY="${PY:-python3}"

FFMPEG_COMMIT=181907dd2668dafb5133d23f6431b0f05b4f12e3
URL="https://raw.githubusercontent.com/FFmpeg/FFmpeg/${FFMPEG_COMMIT}/libavcodec/h264_cavlc.c"
SRC_SHA256=17d681e2226e674e92fb4e666b2b5507cbbaeb098c1db3d6765a85db0affc9b8
PY_SHA256=0b3461614c010789916dd350d0ac9b5bf110d07b2b8ab6fed14437a570fbc482
SVH_SHA256=7656dbae8c9df1f897273552abf78d1e59d3cb6e04dbd023a77e084bb017ae02

OUT_PY=golden/cavlc_tables.py
OUT_SVH=rtl/h264_cavlc_tables.svh

sha() { sha256sum "$1" | cut -d' ' -f1; }

if [ -f "$OUT_PY" ] && [ -f "$OUT_SVH" ] && [ "$(sha "$OUT_PY")" = "$PY_SHA256" ] && [ "$(sha "$OUT_SVH")" = "$SVH_SHA256" ]; then
  echo "tables: $OUT_PY and $OUT_SVH present and verified"
  exit 0
fi

SRC="${FFMPEG_H264_CAVLC_C:-build/third_party/ffmpeg-${FFMPEG_COMMIT:0:12}/h264_cavlc.c}"
if [ ! -f "$SRC" ]; then
  mkdir -p "$(dirname "$SRC")"
  echo "tables: downloading $URL"
  if command -v curl > /dev/null; then
    curl -fsSL -o "$SRC.part" "$URL"
  else
    "$PY" -c 'import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])' "$URL" "$SRC.part"
  fi
  mv "$SRC.part" "$SRC"
fi
if [ "$(sha "$SRC")" != "$SRC_SHA256" ]; then
  echo "tables: SHA-256 mismatch for $SRC (expected FFmpeg commit $FFMPEG_COMMIT)" >&2
  exit 1
fi

"$PY" tools/gen_cavlc_tables.py "$SRC" "$OUT_PY"
"$PY" tools/gen_cavlc_rtl.py "$OUT_SVH"
for f in "$OUT_PY:$PY_SHA256" "$OUT_SVH:$SVH_SHA256"; do
  if [ "$(sha "${f%%:*}")" != "${f#*:}" ]; then
    echo "tables: generated ${f%%:*} differs from the reference SHA-256" >&2
    exit 1
  fi
done
echo "tables: generated and verified $OUT_PY $OUT_SVH"
