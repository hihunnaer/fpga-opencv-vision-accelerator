"""Quality of the stretch features, scored on RTL output (build/rtl_out_stretch/*.npy).

Same mask as the MVP (finite GT & x >= 64). For methods that invalidate pixels, report both
bad-2 with invalid counted bad (identical mask) and bad-N on the method's own valid pixels,
plus the invalid fraction - the honest way to compare an LR-checked map with a dense one.
Sub-pixel maps (Q4) are scored at full precision (bad-0.5 / bad-1 / RMS).
Writes reports/stretch_quality.md and reports/stretch_quality.json; asserts RTL == golden.
"""
import json
import os
import sys

import cv2
import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
from golden.sgm_ref import sgm, load_motorcycle  # noqa: E402

CASES = [  # name, golden kwargs
    ("lr1", dict(lr_thr=1)), ("u10", dict(uniq=10)), ("lr1_u10", dict(lr_thr=1, uniq=10)),
    ("lr1_med", dict(lr_thr=1, median=True)),
    ("subpix", dict(subpix=True)), ("subpix_med", dict(subpix=True, median=True)), ("subpix_lr1", dict(subpix=True, lr_thr=1)),
]


def metrics(d, gt, mask, scale, inv):
    v = d != inv
    dd = d.astype(np.float64) / scale
    err = np.abs(dd - gt)
    mv = mask & v
    out = dict(invalid_pct=100 * (~v)[mask].mean())
    for t in (0.5, 1, 2, 4):
        out[f"bad{t}_all"] = 100 * ((err > t) | ~v)[mask].mean()
        out[f"bad{t}_valid"] = 100 * (err > t)[mv].mean()
    out["rms_valid"] = float(np.sqrt((err[mv] ** 2).mean()))
    return {k: round(float(x), 2) for k, x in out.items()}


def main():
    gl, gr, gt, _, _ = load_motorcycle()
    H, W = gl.shape
    X = np.arange(W)[None, :].repeat(H, 0)
    mask = np.isfinite(gt) & (X >= 64)
    res = {"rows": {}, "rtl_equals_golden": {}}
    base = sgm(gl, gr)
    res["rows"]["MVP (no LR, integer)"] = metrics(base, gt, mask, 1, 0xFF)
    sg = cv2.StereoSGBM_create(minDisparity=0, numDisparities=64, blockSize=5, P1=200, P2=800)
    ds = sg.compute(gl, gr).astype(np.float64) / 16
    ds16 = np.where(ds < 0, 0xFFFF, np.round(ds * 16)).astype(np.int64)
    res["rows"]["OpenCV StereoSGBM (5,200,800), its own LR/uniqueness defaults"] = metrics(ds16, gt, mask, 16, 0xFFFF)
    ok = True
    for name, kw in CASES:
        p = os.path.join(ROOT, "build", "rtl_out_stretch", f"motorcycle_{name}.npy")
        g = sgm(gl, gr, D=64, P1=4, P2=24, **kw)
        if not os.path.exists(p):
            res["rtl_equals_golden"][name] = "missing"
            ok = False
            continue
        r = np.load(p)
        mism = int((r.astype(np.int64) != g.astype(np.int64)).sum())
        res["rtl_equals_golden"][name] = mism
        ok = ok and mism == 0
        sub = kw.get("subpix", False)
        res["rows"][f"RTL {name}"] = metrics(r, gt, mask, 16 if sub else 1, 0xFFFF if sub else 0xFF)
    res["all_rtl_equal"] = ok
    json.dump(res, open(os.path.join(ROOT, "reports", "stretch_quality.json"), "w"), indent=1)
    L = ["# Stretch features: quality on RTL output (Motorcycle, finite GT & x >= 64)", "",
         "`_all` = invalid pixels counted bad (identical mask); `_valid` = on the method's own valid pixels.", "",
         "| Method | invalid % | bad-2 all | bad-2 valid | bad-1 valid | bad-0.5 valid | RMS valid |",
         "|---|---:|---:|---:|---:|---:|---:|"]
    for k, m in res["rows"].items():
        L.append(f"| {k} | {m['invalid_pct']} | {m['bad2_all']} | {m['bad2_valid']} | {m['bad1_valid']} | {m['bad0.5_valid']} | {m['rms_valid']} |")
    L += ["", f"RTL == golden (pixel mismatches per case): {res['rtl_equals_golden']}"]
    open(os.path.join(ROOT, "reports", "stretch_quality.md"), "w").write("\n".join(L) + "\n")
    print("\n".join(L))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
