"""Summarize measured simulation cycles, never substituting host speed for hardware FPS."""
import argparse
import csv
import json
import math
from pathlib import Path
from statistics import median
import sys
from time import perf_counter_ns

import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "python")]
from sdk import metrics, WORKLOADS  # noqa: E402
from demo import opencv_edges  # noqa: E402


def project(report, mhz):
    if not math.isfinite(mhz) or mhz <= 0:
        raise ValueError("clock must be finite and positive")
    pixels = report["frames"] * report["width"] * report["height"]
    cycles = report["cycles"]
    return dict(pixels=pixels, clocks_per_pixel=round(cycles / pixels, 4),
                projected_ms_per_frame=round(cycles / (1000 * mhz * report["frames"]), 4),
                projected_frames_per_s=round(mhz * 1e6 * report["frames"] / cycles, 2))


def host_baseline():
    """Use the same input as the last checked inspection run. Skip file I/O and drawing."""
    base = ROOT / "build/inspection"
    cfg = metrics("inspection")
    img = cv2.imread(str(base / "input.png"), cv2.IMREAD_GRAYSCALE)
    if img is None or img.shape != (cfg["height"], cfg["width"]):
        raise ValueError("missing or inconsistent inspection image")
    cv2.setNumThreads(1)
    times = []
    for i in range(33):
        start = perf_counter_ns()
        mask = cv2.threshold(opencv_edges(img), cfg["threshold"], 255, cv2.THRESH_BINARY)[1]
        stats = cv2.connectedComponentsWithStats(mask, connectivity=8)[2]
        kept = (stats[1:, cv2.CC_STAT_AREA] >= cfg["min_area"]).sum()
        end = perf_counter_ns()
        if int(kept) != cfg["blobs"]:
            raise ValueError("inconsistent component count")
        if i >= 2:
            times.append(end-start)
    return dict(opencv=cv2.__version__, threads=1, runs=len(times), median_ms=round(median(times)/1e6, 4))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--mhz", type=float, default=50)
    args = p.parse_args()
    rows = []
    for name in WORKLOADS:
        report = metrics(name)
        row = dict(workload=name, **{k: report[k] for k in ("width","height","frames","cycles")})
        rows.append(dict(**row, **project(report, args.mhz)))
    out = ROOT / "build/benchmarks"
    out.mkdir(parents=True, exist_ok=True)
    data = dict(assumed_mhz=args.mhz, physical_measurements=False, workloads=rows,
                inspection_cpu=host_baseline())
    (out / "report.json").write_text(json.dumps(data, indent=2) + "\n")
    with (out / "report.csv").open("w", newline="") as f:
        table = csv.DictWriter(f, fieldnames=["assumed_mhz", *rows[0]])
        table.writeheader()
        table.writerows(dict(assumed_mhz=args.mhz, **r) for r in rows)
    print((out / "report.csv").read_text())
    print("Host inspection baseline", data["inspection_cpu"])


if __name__ == "__main__":
    main()
