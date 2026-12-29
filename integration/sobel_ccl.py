"""Run the portable Sobel accelerator, then verify the CCL RTL against OpenCV."""

import argparse
import csv
from pathlib import Path
import subprocess
import sys
import tempfile

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build" / "integration"
BENCH = ROOT / "cores" / "ccl-blob-dv" / "tb" / "verilator"
BOARD = ROOT / "examples" / "board.png"
FIELDS = ("x", "y", "width", "height", "area", "sum_x", "sum_y")

sys.path[:0] = [str(ROOT / "python"), str(BENCH)]
import demo  # noqa: E402
import vlio  # noqa: E402


def build():
    """Use both projects' build entry points, keeping artifacts in one directory."""
    subprocess.run(
        [sys.executable, ROOT / "scripts/build_host.py", "--out", BUILD], check=True
    )
    subprocess.run(
        ["make", "-s", "-C", BENCH, "custom", f"MDIR={BUILD / 'ccl'}",
         "HMAX_W=1024", "HMAX_LABELS=4096", "ASSERT=1", "JOBS=2"],
        check=True,
    )


def opencv_blobs(mask, min_area):
    # Exclude label 0 (background). Each centroid is the coordinate sum divided
    # by the area. For frames <= 1024x1024, rounding recovers the exact integer.
    _, _, stats, centroids = cv2.connectedComponentsWithStats(mask, connectivity=8)
    return sorted(
        (*map(int, row), *map(round, center * row[cv2.CC_STAT_AREA]))
        for row, center in zip(stats[1:], centroids[1:])
        if row[cv2.CC_STAT_AREA] >= min_area
    )


def rtl_blobs(edges, threshold, min_area):
    # Supply grayscale responses, letting frame_guard perform the threshold in RTL.
    with tempfile.TemporaryDirectory(dir=BUILD) as work:
        source, result = Path(work) / "in.bin", Path(work) / "out.bin"
        vlio.write_frames(source, [dict(img=edges, thresh=threshold, min_area=min_area)])
        subprocess.run(
            [BUILD / "ccl/harness", "--file", source, "--out", result,
             "--gap", "0.1", "--bp", "0.2", "--seed", "1"],
            check=True, timeout=60,
        )
        records = vlio.read_results(result)

    if len(records) != 1:
        raise ValueError(f"expected one CCL result, got {len(records)}")
    rec = records[0]
    if rec["overflow"]:
        raise ValueError("CCL exhausted its 4,095 provisional labels")
    if rec["framing_err"] or rec["reg_status"] or rec["reg_frame_count"] != 1:
        raise ValueError("CCL reported a frame or status error")
    if not rec["reg_blob_count"] == rec["blob_count"] == len(rec["blobs"]):
        raise ValueError("CCL register, marker and record counts disagree")
    return sorted(rec["blobs"])


def run(img, threshold, min_area):
    edges = demo.host_edges(img, BUILD / "sobel_host")
    reference = demo.opencv_edges(img)
    mismatches = np.count_nonzero(edges != reference)
    if mismatches:
        raise ValueError(f"C++ Sobel differs from OpenCV at {mismatches} pixels")

    _, mask = cv2.threshold(reference, threshold, 255, cv2.THRESH_BINARY)
    expected = opencv_blobs(mask, min_area)
    actual = rtl_blobs(edges, threshold, min_area)
    if len(actual) != len(expected):
        raise ValueError(f"RTL returned {len(actual)} components, OpenCV found {len(expected)}")
    for index, (got, want) in enumerate(zip(actual, expected)):
        if got != want:
            raise ValueError(f"blob {index}: RTL {got}, OpenCV {want}")
    return edges, mask, actual


def draw_blobs(mask, blobs):
    """Plot the verified RTL boxes and centroids on the threshold mask."""
    plot = cv2.cvtColor(mask // 2, cv2.COLOR_GRAY2BGR)
    for x, y, w, h, area, sx, sy in blobs:
        cv2.rectangle(plot, (x, y), (x + w - 1, y + h - 1), (160, 235, 62))
        cv2.circle(plot, (round(sx / area), round(sy / area)), 1, (24, 165, 255), -1)
    return plot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, nargs="?", default=BOARD)
    parser.add_argument("--threshold", type=int, default=127, help="keep edge values above this level")
    parser.add_argument("--min-area", type=int, default=10, help="minimum pixels in a reported blob")
    args = parser.parse_args()
    if not 0 <= args.threshold <= 255 or not 1 <= args.min_area <= 1024**2:
        parser.error("threshold must be 0..255 and min-area must be 1..1048576")
    try:
        for name in ("edges.png", "mask.png", "blobs.png", "blobs.csv"):
            if (BUILD / name).exists() and args.input.samefile(BUILD / name):
                parser.error("use a source file separate from the generated reports")
        img = demo.read_frame(args.input)
        if max(img.shape) > 1024:
            parser.error("CCL supports at most 1024 pixels per dimension")
        build()
        edges, mask, blobs = run(img, args.threshold, args.min_area)
        for name, pixels in [("edges.png", edges), ("mask.png", mask),
                             ("blobs.png", draw_blobs(mask, blobs))]:
            if not cv2.imwrite(str(BUILD / name), pixels):
                raise OSError(f"cannot write {name}")
        with (BUILD / "blobs.csv").open("w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(FIELDS)
            writer.writerows(blobs)
    except (OSError, ValueError, subprocess.SubprocessError, cv2.error) as exc:
        parser.error(str(exc))
    print(f"PASS | {edges.size} Sobel pixels and {len(blobs)} RTL blobs match OpenCV | {BUILD}")


if __name__ == "__main__":
    main()
