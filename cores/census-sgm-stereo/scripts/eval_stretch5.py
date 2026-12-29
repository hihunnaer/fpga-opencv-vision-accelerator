#!/usr/bin/env python3
"""Stretch 5: census 7x7 and D = 128 builds, quality on RTL output.

Reads the RTL maps written by
    run_rtl.py motorcycle                      -> build/rtl_out/motorcycle.npy        (5x5, D=64)
    run_rtl.py motorcycle --census-r 3         -> build/rtl_out_c7/motorcycle.npy     (7x7, D=64)
    run_rtl.py bigd                            -> build/rtl_out_d128/motorcycle.npy   (5x5, D=128)
    run_rtl.py bigd --census-r 3               -> build/rtl_out_d128_c7/motorcycle.npy (7x7, D=128)
checks each against the golden model (bit-exact) and scores it on Motorcycle. Two masks:
x >= 64 (the main metric; the D=128 builds invalidate x < 128, counted bad) and x >= 128
(the same pixels for every build). Writes reports/stretch5_quality.{json,md}.
"""
import json
import os
import sys

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
from golden.sgm_ref import load_motorcycle, sgm  # noqa: E402

BUILDS = [("5x5, D=64", "rtl_out", 64, 2), ("7x7 (cost>>1), D=64", "rtl_out_c7", 64, 3),
          ("5x5, D=128", "rtl_out_d128", 128, 2), ("7x7 (cost>>1), D=128", "rtl_out_d128_c7", 128, 3)]


def main():
    gl, gr, gt, _, _ = load_motorcycle()
    h, w = gl.shape
    xx = np.arange(w)[None, :].repeat(h, 0)
    rows, ok = [], True
    for label, od, D, R in BUILDS:
        p = os.path.join(ROOT, "build", od, "motorcycle.npy")
        if not os.path.exists(p):
            print(f"missing {p}")
            ok = False
            continue
        rtl = np.load(p)
        g = sgm(gl, gr, D=D, P1=4, P2=24, paths=4, census_radius=R)
        mism = int((rtl.astype(np.int64) != g.astype(np.int64)).sum())
        ok &= mism == 0
        d = rtl.astype(np.float64)
        d[rtl == 0xFF] = np.nan
        row = dict(build=label, D=D, census_radius=R, rtl_vs_golden_mismatch=mism)
        for xm in (64, 128):
            mask = np.isfinite(gt) & (xx >= xm)
            bad = (~np.isfinite(d) | (np.abs(d - gt) > 2)) & mask
            row[f"bad2_x{xm}"] = round(100.0 * float(bad.sum()) / float(mask.sum()), 2)
            row[f"invalid_x{xm}"] = round(100.0 * float((np.isnan(d) & mask).sum()) / float(mask.sum()), 2)
        rows.append(row)
        print(row)
    out = dict(rows=rows, all_rtl_equal_golden=bool(ok and len(rows) == len(BUILDS)))
    with open(os.path.join(ROOT, "reports", "stretch5_quality.json"), "w") as f:
        json.dump(out, f, indent=1)
    md = ["# Stretch 5: census 7x7 and D = 128 (RTL output, Motorcycle, P1/P2 = 4/24, 4 paths)", "",
          "7x7 uses cost = popcount48 >> 1 (0..24), so every datapath width of the 5x5 design is "
          "unchanged. bad-2 counts invalid pixels as bad. `x>=64` is the main mask (a D=128 build "
          "invalidates x < 128, so 9.5 % of the mask is lost); `x>=128` compares the same pixels.", "",
          "| build | RTL==golden | bad-2 % (x>=64) | invalid % (x>=64) | bad-2 % (x>=128) |",
          "|---|---|---:|---:|---:|"]
    for r in rows:
        md.append(f"| {r['build']} | {'0 mismatch' if r['rtl_vs_golden_mismatch'] == 0 else 'FAIL'} | "
                  f"{r['bad2_x64']} | {r['invalid_x64']} | {r['bad2_x128']} |")
    with open(os.path.join(ROOT, "reports", "stretch5_quality.md"), "w") as f:
        f.write("\n".join(md) + "\n")
    print("\n".join(md))
    return 0 if out["all_rtl_equal_golden"] else 1


if __name__ == "__main__":
    sys.exit(main())
