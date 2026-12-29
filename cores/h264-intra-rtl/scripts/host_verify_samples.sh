#!/usr/bin/env bash
# Check the bundled intra streams with native FFmpeg. Optionally set JM_LDECOD
# to the JM reference decoder for a second, independent reconstruction check.
set -euo pipefail
samples=$(cd "$(dirname "$0")/../samples" && pwd)
decoder=${JM_LDECOD:-}
if [[ -n "$decoder" && "$decoder" != /* && "$decoder" == */* ]]; then
  decoder="$PWD/$decoder"
fi
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

# Run inside the scratch directory so JM's own auxiliary files stay there too.
(
  cd "$work"
  shopt -s nullglob
  streams=("$samples"/*.264)
  if (( ${#streams[@]} == 0 )); then
    echo "No .264 samples found" >&2
    exit 1
  fi
  fail=0
  for stream in "${streams[@]}"; do
    name=${stream##*/}
    ref="${stream%.264}.recon.yuv"
    # ffprobe chooses field order, regardless of the -show_entries order.
    ffprobe -v error -select_streams v:0 -show_frames \
      -show_entries frame=key_frame,pict_type -of csv=p=0 "$stream" > frames.csv
    if [[ ! -s frames.csv ]] || grep -qv '^1,I$' frames.csv; then
      echo "$name: expected one or more key I-frames" >&2
      fail=1
      continue
    fi
    ffmpeg -v error -xerror -nostdin -y -i "$stream" -f rawvideo -pix_fmt yuv420p decoded.yuv
    if cmp -s decoded.yuv "$ref"; then
      echo "$name: FFmpeg matches RTL ($(wc -l < frames.csv) frames)"
    else
      echo "$name: FFmpeg reconstruction mismatch" >&2
      fail=1
    fi
    if [[ -n "$decoder" ]]; then
      "$decoder" -p InputFile="$stream" -p OutputFile="$name.jm.yuv" > /dev/null
      if cmp -s "$name.jm.yuv" "$ref"; then
        echo "$name: JM matches RTL"
      else
        echo "$name: JM reconstruction mismatch" >&2
        fail=1
      fi
    fi
  done
  exit "$fail"
)
