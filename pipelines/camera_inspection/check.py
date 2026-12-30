"""Verify both video links and all component geometry from camera_inspection_top."""
import csv
import json
from pathlib import Path
import subprocess
import sys

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "cores/camera-isp-3a/golden"), str(ROOT / "integration")]
import isp_ref
import sobel_ccl as ref

THRESHOLD = 127
MIN_AREA = 10


def preview(path, y, edges, mask, boxes):
    tiles = [cv2.cvtColor(img, cv2.COLOR_GRAY2BGR) for img in (y, edges)]
    tiles.append(ref.draw_blobs(mask, boxes))
    labels = ("01    ISP luma", "02    Sobel magnitude", "03    Connected components")
    captions = ("RGGB   /   RAW12 to YCbCr", f"3 x 3    /    threshold > {THRESHOLD}",
                f"8-connected   /   area >= {MIN_AREA} px")
    height, width = y.shape
    margin = 20
    plot = np.full((height + 206, 3 * width + 4 * margin, 3), (33, 23, 16), np.uint8)
    def text(x, y, value, size, color):
        cv2.putText(plot, value, (x, y), cv2.FONT_HERSHEY_SIMPLEX, size, color, 2, cv2.LINE_AA)

    mint, white, muted = (195, 243, 62), (245, 244, 239), (205, 188, 172)
    text(margin, 49, f"Camera inspection     /     {width} x {height} pixels", 0.94, white)
    text(2 * width + 3 * margin, 49, f"{len(boxes)} verified boxes", 0.94, mint)
    cv2.line(plot, (margin, 75), (plot.shape[1] - margin, 75), (87, 69, 55), 1)
    for i, (tile, label) in enumerate(zip(tiles, labels)):
        x = margin + i * (width + margin)
        text(x, 118, label, 0.83, white)
        plot[140:140+height, x:x+width] = tile
        text(x, height+182, captions[i], 0.72, muted)
    if not cv2.imwrite(str(path), plot):
        raise OSError(path)


def run(out):
    gray = cv2.imread(str(ref.BOARD), cv2.IMREAD_GRAYSCALE)
    h, w = gray.shape
    # Apply unequal channel gains to a board pattern, then sample a single RGGB plane.
    rgb = (gray * np.array([17, 16, 14], dtype=np.int64)[:, None, None]).clip(0, 4095)
    rows, cols = np.indices(gray.shape)
    raw = rgb[isp_ref.colour_map(h, w, 0), rows, cols].astype("<u2")
    raw.tofile(out / "frame.raw")
    subprocess.run([out / "obj/Vcamera_inspection_top", str(w), str(h), str(THRESHOLD),
                    str(MIN_AREA)], cwd=out, check=True)

    cfg = isp_ref.default_cfg(w, h)
    cfg["BYPASS"]["gamma"] = 1
    model = isp_ref.run_chain(raw, cfg)
    words = np.array([int(s, 16) for s in (out / "ycc.hex").read_text().splitlines()]).reshape(h, w)
    np.testing.assert_array_equal(words, model["tdata"], err_msg="ISP YCbCr")
    luma = (words & 255).astype(np.uint8)
    rgb8 = model["gamma"].transpose(1, 2, 0).astype(np.uint8)
    np.testing.assert_array_equal(luma, cv2.cvtColor(rgb8, cv2.COLOR_RGB2YCrCb)[:, :, 0],
                                  err_msg="OpenCV RGB to Y")
    edges = np.fromfile(out / "edges.bin", np.uint8).reshape(h, w)
    np.testing.assert_array_equal(edges, ref.demo.opencv_edges(luma), err_msg="Sobel magnitude")
    mask = cv2.threshold(edges, THRESHOLD, 255, cv2.THRESH_BINARY)[1]
    with (out / "boxes.csv").open(newline="") as file:
        reader = csv.DictReader(file)
        boxes = sorted(tuple(int(row[field]) for field in ref.FIELDS) for row in reader)
    fields = ("cycles", "raw_gaps", "raw_stalls", "isp_stalls", "edge_stalls",
              "result_stalls", "blobs", "peak_live")
    timing = [int(value) for value in (out / "timing.txt").read_text().split()]
    stats = dict(zip(fields, timing, strict=True))
    if stats["blobs"] != len(boxes) or len(boxes) < 32 or boxes != ref.opencv_blobs(mask, MIN_AREA):
        raise AssertionError("component coordinates, dimensions, area, sums or count differ")
    stats.update(width=w, height=h, frames=1, threshold=THRESHOLD, min_area=MIN_AREA)
    preview(out / "preview.png", luma, edges, mask, boxes)
    (out / "metrics.json").write_text(json.dumps(stats, indent=2) + "\n")
    print(f"PASS camera inspection: {w}x{h}, {len(boxes)} components, {stats['cycles']} cycles")


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve())
