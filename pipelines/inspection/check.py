"""Pixel and record level oracle for the streaming Sobel and CCL top."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "build/inspection"
sys.path.insert(0, str(ROOT / "integration"))
import sobel_ccl as ref  # noqa: E402


def simulate(img, threshold, area, *, fault=False, save=False):
    h, w = img.shape
    if not (3 <= min(h, w) and max(h, w) <= 1024):
        raise ValueError("dimensions must be 3..1024")
    with tempfile.TemporaryDirectory(dir=OUT) as tmp:
        base = Path(tmp)
        img.tofile(base / "input.bin")
        res = subprocess.run([OUT / "obj/Vinspection_top", str(w), str(h), str(threshold),
                              str(area), str(int(fault)), base], capture_output=True, text=True, timeout=120)
        if res.returncode:
            raise RuntimeError(res.stderr + res.stdout)
        stats = json.loads(res.stdout.splitlines()[-1])
        if fault:
            if not stats.get("framing_error"):
                raise RuntimeError("malformed raster did not raise framing error")
            return
        actual = np.fromfile(base / "edges.bin", np.uint8).reshape(h, w)
        rows = (base / "boxes.csv").read_text().splitlines()
    boxes = sorted(tuple(map(int, line.split(","))) for line in rows)
    expected = ref.demo.opencv_edges(img)
    np.testing.assert_array_equal(actual, expected)
    mask = cv2.threshold(expected, threshold, 255, cv2.THRESH_BINARY)[1]
    if boxes != ref.opencv_blobs(mask, area) or len(boxes) != stats["blobs"]:
        raise RuntimeError("component geometry or count mismatch")
    stats.update(width=w, height=h, frames=1, threshold=threshold, min_area=area)
    if save:
        for name, pixels in (("input", img), ("edges", actual), ("preview", ref.draw_blobs(mask, boxes))):
            if not cv2.imwrite(str(OUT / (name + ".png")), pixels):
                raise OSError(name)
        (OUT / "boxes.csv").write_text(",".join(ref.FIELDS) + "\n" + "\n".join(rows) + "\n")
        (OUT / "metrics.json").write_text(json.dumps(stats, indent=2) + "\n")
    print(f"RTL matches OpenCV {w}x{h}", stats)
    return stats


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input", type=Path)
    cli.add_argument("--threshold", type=int, default=127)
    cli.add_argument("--min-area", type=int, default=10)
    args = cli.parse_args()
    if not 0 <= args.threshold <= 255 or not 1 <= args.min_area <= 1024**2:
        cli.error("invalid threshold or minimum area")
    if args.input and args.input.resolve().is_relative_to(OUT.resolve()):
        cli.error("choose an input outside build/inspection")
    if not args.input:
        rng = np.random.default_rng(660)
        for h, w in [(3, 3), (15, 51), (63, 64), (32, 1024), (1024, 17)]:
            simulate(rng.integers(0, 256, (h, w), np.uint8), 200, 1)
        dense = np.zeros((260, 260), np.uint8)
        dense[3:259:4, 3:259:4] = 255
        simulate(dense, 127, 1, fault=True)
        stats = simulate(dense, 127, 1)
        if stats["blobs"] != 4096 or not stats["stalls"]:
            raise RuntimeError("label recycling or backpressure was not exercised")
    simulate(ref.demo.read_frame(args.input or ref.BOARD), args.threshold, args.min_area, save=True)


if __name__ == "__main__":
    main()
