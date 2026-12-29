#!/usr/bin/env python3
"""Stretch 4: more real pairs (Middlebury 2001/2003 subset shipped in opencv_extra).

The data is NOT part of this repo. Fetch it once (about 5 MB) with

    git clone --depth 1 --filter=blob:none --sparse https://github.com/opencv/opencv_extra.git extdata/opencv_extra
    git -C extdata/opencv_extra sparse-checkout set testdata/cv/stereomatching/datasets

(`extdata/` is git-ignored). If the directory is missing this script prints SKIP and exits 0.

For every pair (left = im2, right = im6, GT = disp2 / scale, 0 = unknown) the D=64 PATHS=4
RTL is simulated in Verilator with back-pressure and compared bit-exactly with the golden
model; the RTL output is then scored against GT and OpenCV StereoSGBM(5, 200, 800), with
identical cameras and with gamma 0.5 on the right camera. Mask: GT known & x >= 64.
Invalid pixels count as bad (bad-2 all) and are also reported separately (bad-2 valid).

usage: scripts/eval_extra.py [datasets_dir]
"""
import json
import os
import re
import sys

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
from golden.sgm_ref import rgb2gray  # noqa: E402
from scripts import datagen  # noqa: E402
from scripts.eval_quality import opencv_sgbm, to_float  # noqa: E402
from scripts.run_rtl import PROFILES, Job, build, run_job  # noqa: E402

D = 64
DEFAULT = os.path.join(ROOT, "extdata", "opencv_extra", "testdata", "cv", "stereomatching", "datasets")


def read_png(path):
    import cv2
    im = cv2.imread(path, cv2.IMREAD_UNCHANGED)
    if im is None:
        raise SystemExit(f"cannot read {path}")
    return im


def score(disp, gt, mask):
    d = to_float(disp)
    err = np.abs(d - gt)
    n = int(mask.sum())
    valid = mask & np.isfinite(d)
    bad_all = 100.0 * float(((~np.isfinite(d) | (err > 2)) & mask).sum()) / n
    bad_valid = 100.0 * float(((err > 2) & valid).sum()) / max(1, int(valid.sum()))
    inval = 100.0 * float((mask & ~np.isfinite(d)).sum()) / n
    return dict(bad2_all=round(bad_all, 2), bad2_valid=round(bad_valid, 2), invalid=round(inval, 2))


def main():
    ddir = sys.argv[1] if len(sys.argv) > 1 else DEFAULT
    xml = os.path.join(ddir, "datasets.xml")
    if not os.path.exists(xml):
        print(f"SKIP: {ddir} not found (data is not in the repo; see the docstring)")
        return 0
    pairs = re.findall(r'^\s*(\w+)\s+"(\d+)"\s+"(\d+)"', open(xml).read(), re.M)
    exe = build(D, 4)
    rows, total_mism, all_pass = [], 0, True
    for k, (name, scale, unkn) in enumerate(pairs):
        p = os.path.join(ddir, name)
        if not all(os.path.exists(os.path.join(p, f)) for f in ("im2.png", "im6.png", "disp2.png")):
            continue
        L = rgb2gray(read_png(os.path.join(p, "im2.png"))[..., ::-1].copy())
        R = rgb2gray(read_png(os.path.join(p, "im6.png"))[..., ::-1].copy())
        g = read_png(os.path.join(p, "disp2.png")).astype(np.float64)
        if g.ndim == 3:
            g = g[..., 0]
        gt = g / float(scale)
        gt[g == int(unkn)] = np.nan
        h, w = L.shape
        xx = np.arange(w)[None, :].repeat(h, 0)
        mask = np.isfinite(gt) & (xx >= D)
        Rg = datagen.radiometric(R, "gamma")
        job = Job(500 + k, PROFILES[(k % (len(PROFILES) - 1)) + 1])
        job.frame(L, R, 4, 24, False, True, D, 4)
        job.frame(L, Rg, 4, 24, False, True, D, 4)
        job.frame(L, R, 4, 24, True, True, D, 4)
        res, outs = run_job(exe, job, f"extra_{name}")
        total_mism += res["pixel_mismatches"]
        all_pass &= res["pass"]
        row = dict(name=name, size=f"{w}x{h}", gt_max=round(float(np.nanmax(gt)), 2),
                   gt_over_63_pct=round(100.0 * float((mask & (gt > D - 1)).sum()) / int(mask.sum()), 2),
                   rtl_pass=res["pass"], pixel_mismatches=res["pixel_mismatches"], profile=res["profile"])
        if res["pass"]:
            row["rtl"] = score(outs[0], gt, mask)
            row["rtl_gamma"] = score(outs[1], gt, mask)
            row["rtl_median"] = score(outs[2], gt, mask)
        row["sgbm"] = score(opencv_sgbm(L, R), gt, mask)
        row["sgbm_gamma"] = score(opencv_sgbm(L, Rg), gt, mask)
        rows.append(row)
        print(name, row["size"], "RTL", "pass" if res["pass"] else "FAIL", res["pixel_mismatches"],
              row.get("rtl"), row["sgbm"])
    out = dict(source="opencv_extra testdata/cv/stereomatching/datasets (Middlebury 2001/2003 subset)",
               recipe=dict(D=D, P1=4, P2=24, paths=4), rtl_equals_golden=bool(all_pass and total_mism == 0),
               pairs=rows)
    with open(os.path.join(ROOT, "reports", "extra_pairs.json"), "w") as f:
        json.dump(out, f, indent=1)
    md = ["# Stretch 4: more real pairs (RTL output, D=64 PATHS=4, P1/P2 = 4/24 tuned on Motorcycle only)", "",
          "Source: opencv_extra `testdata/cv/stereomatching/datasets` (Middlebury 2001/2003, quarter size); "
          "not redistributed. Mask: GT known & x >= 64. `all` = invalid counted bad; `valid` = on the "
          "method's own valid pixels. SGBM = OpenCV StereoSGBM(0, 64, 5, P1=200, P2=800) with its default "
          "uniqueness/LR. gamma = right camera `round(255*(g/255)**0.5)`.", "",
          "| pair | size | GT>63 % | RTL==golden | RTL bad-2 all | RTL+median | SGBM all / valid (inv %) | "
          "RTL gamma | SGBM gamma all / valid |",
          "|---|---|---:|---|---:|---:|---:|---:|---:|"]
    for r in rows:
        if not r["rtl_pass"]:
            md.append(f"| {r['name']} | {r['size']} | {r['gt_over_63_pct']} | FAIL ({r['pixel_mismatches']}) "
                      "| | | | | |")
            continue
        md.append(f"| {r['name']} | {r['size']} | {r['gt_over_63_pct']} | 0 mismatch | {r['rtl']['bad2_all']} | "
                  f"{r['rtl_median']['bad2_all']} | {r['sgbm']['bad2_all']} / {r['sgbm']['bad2_valid']} "
                  f"({r['sgbm']['invalid']}) | {r['rtl_gamma']['bad2_all']} | "
                  f"{r['sgbm_gamma']['bad2_all']} / {r['sgbm_gamma']['bad2_valid']} |")
    ok = [r for r in rows if r["rtl_pass"]]
    if ok:
        mean = lambda key, sub: round(float(np.mean([r[key][sub] for r in ok])), 2)  # noqa: E731
        md.append(f"| **mean** | | | | **{mean('rtl', 'bad2_all')}** | {mean('rtl_median', 'bad2_all')} | "
                  f"{mean('sgbm', 'bad2_all')} / {mean('sgbm', 'bad2_valid')} | {mean('rtl_gamma', 'bad2_all')} | "
                  f"{mean('sgbm_gamma', 'bad2_all')} / {mean('sgbm_gamma', 'bad2_valid')} |")
    md.append("")
    md.append(f"RTL == golden on all {3 * len(rows)} frames: **{out['rtl_equals_golden']}** "
              f"(total pixel mismatches {total_mism}).")
    with open(os.path.join(ROOT, "reports", "extra_pairs.md"), "w") as f:
        f.write("\n".join(md) + "\n")
    print("\n".join(md))
    return 0 if out["rtl_equals_golden"] else 1


if __name__ == "__main__":
    sys.exit(main())
