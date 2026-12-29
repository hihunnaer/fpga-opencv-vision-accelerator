"""Quality evaluation of the census 5x5 + SGM engine (RTL outputs vs golden vs OpenCV).

Usage (from the repo root):
    python scripts/eval_quality.py --rtl-dir build/rtl_out
    python scripts/eval_quality.py --golden-only          # golden stands in for the RTL

RTL output contract: <rtl-dir>/<scenario>.npy, uint8 (H, W), 0xFF = invalid, for every
name in scenarios(). Each one is checked pixel-for-pixel against the golden model.

Writes reports/quality.md, reports/radiometric.md, reports/quality.json and checks
the frozen gates in reports/quality_gates.json (exit 1 if any gate fails or any RTL
map differs from golden).

Metric conventions
  mask      : Motorcycle  -> isfinite(gt) & x >= 64
              synthetic   -> non-occluded & x >= 64 (exact integer GT)
  bad-t     : % of mask pixels with |d - gt| > t, invalid pixels counted bad
  RMS       : over mask pixels the method marks valid (invalid pixels excluded)
  own valid : bad-2 over mask pixels the method marks valid
  invalid % : % of mask pixels the method marks invalid
  disparity : golden/RTL 0xFF = invalid; OpenCV compute()/16, negative = invalid

The `scenarios()` helper is importable by the RTL harness driver:
    sys.path.insert(0, "scripts"); from eval_quality import scenarios
or  from scripts.eval_quality import scenarios
"""
import argparse
import json
import os
import sys
import time
from collections import OrderedDict

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
for _p in (_HERE, _ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from golden.sgm_ref import (census5, cost_volume, load_motorcycle,  # noqa: E402
                            median3, sgm)
import datagen  # noqa: E402

D = 64
RECIPE = dict(D=64, P1=4, P2=24, paths=4, median=False, invalidate_left=True)
CONDITIONS = ("none",) + datagen.RADIOMETRIC_KINDS
P1P2_SWEEP = ((2, 16), (4, 24), (6, 32), (8, 39))
GATES_PATH = os.path.join(_ROOT, "reports", "quality_gates.json")

METHODS = OrderedDict([
    ("rtl", "RTL census-SGM 4-path"),
    ("rtl_med", "RTL + 3x3 median"),
    ("p3", "3-path variant (golden)"),
    ("p3_med", "3-path + median (golden)"),
    ("wta", "Census 5x5 WTA (golden cost)"),
    ("bm", "OpenCV StereoBM (15)"),
    ("sgbm", "OpenCV StereoSGBM (5, 200, 800)"),
])

_MOTO = None


def _motorcycle():
    global _MOTO
    if _MOTO is None:
        _MOTO = load_motorcycle()
    return _MOTO


def scenarios():
    """name -> (left_gray uint8, right_gray uint8, gt float64 (NaN/inf unknown), params).

    params holds the hardware configuration (D, P1, P2, paths, median,
    invalidate_left) and the right-camera distortion applied ('none' or a kind of
    datagen.radiometric). Only the right camera is distorted.
    """
    gl, gr, gt, _, _ = _motorcycle()
    out = OrderedDict()
    out["motorcycle"] = (gl, gr, gt, dict(RECIPE, distortion="none"))
    out["motorcycle_med"] = (gl, gr, gt, dict(RECIPE, median=True, distortion="none"))
    for k in datagen.RADIOMETRIC_KINDS:
        out[f"motorcycle_{k}"] = (gl, datagen.radiometric(gr, k), gt,
                                  dict(RECIPE, distortion=k))
    return out


# ----------------------------------------------------------------------------- methods
def golden(left, right, paths=4, P1=4, P2=24):
    """Golden SGM without and with median from one aggregation (uint8, 0xFF invalid).

    The median variant is median3(raw) then x < D invalidated, which is exactly the
    order inside sgm(median=True)."""
    r = sgm(left, right, D=D, P1=P1, P2=P2, paths=paths, median=False, return_all=True)
    med = median3(r["raw"]).astype(np.int64)
    med[:, :min(D, med.shape[1])] = 0xFF
    return r["disp"], med.astype(np.uint8)


def census_wta(left, right):
    C = cost_volume(census5(left), census5(right), D)
    d = np.argmin(C, axis=-1).astype(np.uint8)
    d[:, :D] = 0xFF
    return d


def opencv_bm(left, right):
    import cv2
    bm = cv2.StereoBM_create(numDisparities=64, blockSize=15)
    return bm.compute(left, right).astype(np.float64) / 16.0


def opencv_sgbm(left, right):
    import cv2
    sg = cv2.StereoSGBM_create(minDisparity=0, numDisparities=64, blockSize=5, P1=200, P2=800)
    return sg.compute(left, right).astype(np.float64) / 16.0


def to_float(d):
    """uint8 (0xFF invalid) or float (negative invalid) -> float64 with NaN invalid."""
    d = np.asarray(d)
    if d.dtype == np.uint8:
        f = d.astype(np.float64)
        f[d == 0xFF] = np.nan
        return f
    f = d.astype(np.float64).copy()
    f[f < 0] = np.nan
    return f


def metrics(disp, gt, mask):
    d = to_float(disp)
    g = np.asarray(gt, dtype=np.float64)
    valid = np.isfinite(d) & mask
    n = int(mask.sum())
    err = np.where(valid, np.abs(np.nan_to_num(d) - np.nan_to_num(g, posinf=0, neginf=0)), np.inf)
    out = {f"bad{t}": 100.0 * float(((err > t) & mask).sum()) / n for t in (1, 2, 4)}
    nv = int(valid.sum())
    out["rms_valid"] = float(np.sqrt(np.mean(err[valid] ** 2))) if nv else float("nan")
    out["bad2_own_valid"] = 100.0 * float((err[valid] > 2).sum()) / nv if nv else float("nan")
    out["invalid_pct"] = 100.0 * (n - nv) / n
    out["n_mask"] = n
    return out


def moto_mask(gt):
    h, w = gt.shape
    xx = np.broadcast_to(np.arange(w)[None, :], (h, w))
    return np.isfinite(gt) & (xx >= D)


def synth_mask(occ):
    h, w = occ.shape
    xx = np.broadcast_to(np.arange(w)[None, :], (h, w))
    return (~occ) & (xx >= D)


_GOLDEN = object()


def all_methods(left, right, rtl=_GOLDEN, rtl_med=_GOLDEN):
    """Every method's disparity on one pair. rtl/rtl_med (uint8 maps, or None when the
    RTL output is missing) replace the golden 4-path outputs when given."""
    g4, g4m = golden(left, right, 4)
    p3, p3m = golden(left, right, 3)
    return OrderedDict([
        ("rtl", g4 if rtl is _GOLDEN else rtl),
        ("rtl_med", g4m if rtl_med is _GOLDEN else rtl_med),
        ("p3", p3), ("p3_med", p3m),
        ("wta", census_wta(left, right)),
        ("bm", opencv_bm(left, right)),
        ("sgbm", opencv_sgbm(left, right)),
    ]), dict(rtl=g4, rtl_med=g4m)


# ----------------------------------------------------------------------------- RTL I/O
def golden_reference(scn):
    """Golden output for one scenario tuple (straight sgm() call, the RTL's contract)."""
    left, right, _, p = scn
    return sgm(left, right, D=p["D"], P1=p["P1"], P2=p["P2"], paths=p["paths"],
               median=p["median"], invalidate_left=p["invalidate_left"])


def load_rtl(rtl_dir, golden_only, scns, refs):
    """Returns name -> (uint8 map, info dict)."""
    out = OrderedDict()
    for name in scns:
        ref = refs[name]
        if golden_only:
            out[name] = (ref, dict(source="golden", present=True, mismatches=0))
            continue
        path = os.path.join(rtl_dir, f"{name}.npy")
        if not os.path.exists(path):
            out[name] = (None, dict(source=path, present=False, mismatches=None))
            continue
        a = np.load(path)
        info = dict(source=path, present=True, dtype=str(a.dtype), shape=list(a.shape))
        if a.shape != ref.shape or a.dtype != np.uint8:
            info["mismatches"] = None
            info["error"] = f"expected uint8 {ref.shape}, got {a.dtype} {a.shape}"
            out[name] = (None, info)
            continue
        diff = a != ref
        info["mismatches"] = int(diff.sum())
        if diff.any():
            ys, xs = np.nonzero(diff)
            info["first_mismatches"] = [dict(y=int(y), x=int(x), rtl=int(a[y, x]), golden=int(ref[y, x]))
                                        for y, x in list(zip(ys, xs))[:10]]
        out[name] = (a, info)
    return out


# ----------------------------------------------------------------------------- report helpers
def _f(v, nd=2):
    return "n/a" if v is None or (isinstance(v, float) and not np.isfinite(v)) else f"{v:.{nd}f}"


def _table(header, rows):
    s = "| " + " | ".join(header) + " |\n|" + "|".join(["---"] + ["---:"] * (len(header) - 1)) + "|\n"
    for r in rows:
        s += "| " + " | ".join(str(c) for c in r) + " |\n"
    return s


def evaluate(rtl_dir, golden_only, synth=True):
    t0 = time.time()
    scns = scenarios()
    refs = OrderedDict((n, golden_reference(s)) for n, s in scns.items())
    rtl = load_rtl(rtl_dir, golden_only, scns, refs)
    gl, gr, gt, _, _ = _motorcycle()
    mask = moto_mask(gt)
    res = OrderedDict()
    res["rtl_source"] = "golden (--golden-only)" if golden_only else os.path.relpath(rtl_dir, _ROOT)
    res["bit_exact"] = {n: info for n, (_, info) in rtl.items()}

    # ---- main table (identical cameras)
    outs, _ = all_methods(gl, gr, rtl=rtl["motorcycle"][0], rtl_med=rtl["motorcycle_med"][0])
    res["motorcycle"] = OrderedDict((k, metrics(v, gt, mask) if v is not None else None)
                                    for k, v in outs.items())

    # ---- radiometric
    rad = OrderedDict()
    unchanged = OrderedDict()
    base_rtl = outs["rtl"]
    for c in CONDITIONS:
        if c == "none":
            o = outs
        else:
            o, _ = all_methods(gl, datagen.radiometric(gr, c), rtl=rtl[f"motorcycle_{c}"][0])
        rad[c] = OrderedDict((k, metrics(v, gt, mask) if v is not None else None) for k, v in o.items())
        if o["rtl"] is not None and base_rtl is not None:
            unchanged[c] = 100.0 * float(np.mean(o["rtl"][:, D:] == base_rtl[:, D:]))
        else:
            unchanged[c] = None
    res["radiometric"] = rad
    res["radiometric_rtl_unchanged_pct"] = unchanged

    # ---- P1/P2 sensitivity (golden, 4-path, no median)
    sens = OrderedDict()
    for P1, P2 in P1P2_SWEEP:
        if (P1, P2) == (4, 24):
            d = refs["motorcycle"]
        else:
            d = sgm(gl, gr, D=D, P1=P1, P2=P2, paths=4)
        sens[f"{P1},{P2}"] = metrics(d, gt, mask)
    res["p1p2_sensitivity"] = sens

    # ---- held-out synthetic
    if synth:
        syn = OrderedDict()
        for name, (w, h), l, r, sgt, occ in datagen.synthetic_set():
            m = synth_mask(occ)
            g4, _ = golden(l, r, 4)
            syn[f"{name}@{w}x{h}"] = OrderedDict(
                golden=metrics(g4, sgt, m), sgbm=metrics(opencv_sgbm(l, r), sgt, m),
                wta=metrics(census_wta(l, r), sgt, m), mask_pct=100.0 * float(m.mean()))
        res["synthetic"] = syn

    res["gates"] = check_gates(res)
    res["runtime_s"] = round(time.time() - t0, 1)
    return res


def check_gates(res):
    with open(GATES_PATH) as f:
        g = json.load(f)["gates"]
    m = res["motorcycle"]
    rad = res["radiometric"]
    out = OrderedDict()

    def gate(name, value, limit, ok, desc):
        out[name] = {"value": value, "limit": limit, "pass": bool(ok), "desc": desc}

    rtl = m["rtl"]["bad2"] if m["rtl"] else None
    if rtl is None:
        gate("rtl_present", None, None, False, "RTL output for 'motorcycle' present and well-formed")
    else:
        gate("bad2_max", round(rtl, 3), g["bad2_max"], rtl <= g["bad2_max"],
             "RTL bad-2 <= limit")
        below = m["wta"]["bad2"] - rtl
        gate("points_below_census_wta_min", round(below, 3), g["points_below_census_wta_min"],
             below >= g["points_below_census_wta_min"], "census WTA bad-2 - RTL bad-2 >= limit")
        above = rtl - m["sgbm"]["bad2"]
        gate("max_points_above_sgbm", round(above, 3), g["max_points_above_sgbm"],
             above <= g["max_points_above_sgbm"], "RTL bad-2 - SGBM bad-2 <= limit")
    for c in CONDITIONS:
        v = rad[c]["rtl"]["bad2"] if rad[c]["rtl"] else None
        gate(f"radiometric_{c}", None if v is None else round(v, 3), g["radiometric_bad2_max"],
             v is not None and v <= g["radiometric_bad2_max"], f"RTL bad-2 under '{c}' <= limit")
    for c in ("offset", "gamma"):
        rise = rad[c]["sgbm"]["bad2"] - rad["none"]["sgbm"]["bad2"]
        gate(f"sgbm_rise_{c}", round(rise, 3), g["sgbm_rise_points_min_offset_gamma"],
             rise > g["sgbm_rise_points_min_offset_gamma"], f"SGBM bad-2 rise under '{c}' > limit")
    bad = [n for n, i in res["bit_exact"].items() if i.get("mismatches") != 0]
    gate("rtl_equals_golden", sum((i.get("mismatches") or 0) for i in res["bit_exact"].values()),
         0, not bad, "every scenario present and pixel-identical to golden"
         + (f" (failing: {', '.join(bad)})" if bad else ""))
    out["all_pass"] = all(v["pass"] for v in out.values())
    return out


# ----------------------------------------------------------------------------- reports
def write_reports(res, outdir):
    os.makedirs(outdir, exist_ok=True)
    src = res["rtl_source"]
    m = res["motorcycle"]
    lines = ["# Quality: census 5x5 + SGM vs. baselines\n",
             f"RTL source: `{src}`. Dataset: Middlebury 2014 Motorcycle (scikit-image bundle, "
             "741x500, gray = OpenCV integer formula). Configuration D=64, P1=4, P2=24.\n",
             "Mask: finite GT and x >= 64 "
             f"({m['rtl']['n_mask'] if m['rtl'] else m['sgbm']['n_mask']} pixels); invalid pixels "
             "(0xFF / negative OpenCV disparity) are **counted bad** in bad-1/2/4. "
             "RMS is computed on the pixels the method itself marks valid; 'own valid' is bad-2 "
             "over those pixels only. Rows marked (golden) come from the golden model; RTL rows "
             "are the Verilator outputs (or golden with `--golden-only`).\n",
             "## Motorcycle, identical cameras\n"]
    rows = []
    for k, label in METHODS.items():
        r = m[k]
        if r is None:
            rows.append([label] + ["missing"] * 6)
            continue
        rows.append([label, _f(r["bad1"]), _f(r["bad2"]), _f(r["bad4"]), _f(r["rms_valid"]),
                     _f(r["bad2_own_valid"]), _f(r["invalid_pct"])])
    lines.append(_table(["Method", "bad-1 %", "bad-2 %", "bad-4 %", "RMS (valid px)",
                         "bad-2 own valid %", "invalid %"], rows))
    lines.append("\n## P1/P2 sensitivity (golden, 4 paths, no median)\n")
    rows = [[k.replace(",", ", "), _f(v["bad1"]), _f(v["bad2"]), _f(v["bad4"]), _f(v["rms_valid"])]
            for k, v in res["p1p2_sensitivity"].items()]
    lines.append(_table(["P1, P2", "bad-1 %", "bad-2 %", "bad-4 %", "RMS"], rows))
    if "synthetic" in res:
        lines.append("\n## Held-out synthetic scenes (exact GT)\n")
        lines.append("Generated by `scripts/datagen.py` (fixed seeds): four layered scenes (slanted "
                     "background plane, boxes and disks with smoothed-noise textures, one "
                     "textureless box, one repetitive-stripe box, +3..6 gray-level offset of the "
                     "right view, sigma=1 sensor noise) and one binary random-dot stereogram. "
                     "Mask = non-occluded & x >= 64; invalid counted bad. 'golden' is the RTL "
                     "recipe run through the golden model.\n")
        rows = []
        agg = {k: [] for k in ("golden", "sgbm", "wta")}
        for name, v in res["synthetic"].items():
            rows.append([name, _f(v["mask_pct"], 1), _f(v["golden"]["bad2"]), _f(v["sgbm"]["bad2"]),
                         _f(v["sgbm"]["invalid_pct"]), _f(v["wta"]["bad2"]),
                         _f(v["golden"]["rms_valid"]), _f(v["sgbm"]["rms_valid"])])
            for k in agg:
                agg[k].append(v[k]["bad2"])
        rows.append(["**mean**", "", f"**{np.mean(agg['golden']):.2f}**",
                     f"**{np.mean(agg['sgbm']):.2f}**", "", f"**{np.mean(agg['wta']):.2f}**", "", ""])
        lines.append(_table(["Scene @ size", "mask %", "golden bad-2 %", "SGBM bad-2 %",
                             "SGBM invalid %", "WTA bad-2 %", "golden RMS", "SGBM RMS"], rows))
    lines.append("\n## Gates (`reports/quality_gates.json`)\n")
    rows = [[k, v["desc"], v["value"], v["limit"], "PASS" if v["pass"] else "**FAIL**"]
            for k, v in res["gates"].items() if k != "all_pass"]
    lines.append(_table(["Gate", "Condition", "Value", "Limit", "Result"], rows))
    lines.append(f"\nOverall: **{'PASS' if res['gates']['all_pass'] else 'FAIL'}**\n")
    lines.append("\n## RTL vs golden (pixel-for-pixel)\n")
    rows = [[n, i.get("present"), "n/a" if i.get("mismatches") is None else i["mismatches"],
             i.get("error", "")] for n, i in res["bit_exact"].items()]
    lines.append(_table(["Scenario", "present", "mismatching pixels", "note"], rows))
    with open(os.path.join(outdir, "quality.md"), "w") as f:
        f.write("\n".join(lines))

    rad = res["radiometric"]
    lines = ["# Radiometric robustness (right camera distorted only)\n",
             f"RTL source: `{src}`. Same mask as `quality.md` (finite GT & x >= 64, invalid "
             "counted bad). The distortion is applied to the **gray** right image as a uint8 "
             "array (arithmetic in int64/float64, NumPy round-half-even, clipped to [0, 255]):\n",
             "- offset: `clip(g + 40)`\n- gain: `round(g * 0.6)`\n"
             "- gamma: `round(255 * (g/255) ** 0.5)`\n"
             "- vignette: `round(g * (1 - 0.45 * r^2 / rmax^2))`, r measured from (W/2, H/2), "
             "rmax = distance to the farthest pixel (gain 1.0 at the centre, 0.55 in the corners)\n",
             "RTL rows for distorted conditions are the `motorcycle_<kind>` Verilator outputs "
             "(no median). Under distortion the 'RTL + 3x3 median' row is the golden model "
             "(no RTL scenario exists for distorted + median); 3-path rows are always golden.\n",
             "## bad-2 %\n"]
    rows = []
    for k, label in METHODS.items():
        rows.append([label] + [_f(rad[c][k]["bad2"]) if rad[c][k] else "missing" for c in CONDITIONS])
    rows.append(["SGBM invalid %"] + [_f(rad[c]["sgbm"]["invalid_pct"]) for c in CONDITIONS])
    rows.append(["RTL disparity unchanged vs undistorted RTL, % of x >= 64"] +
                [_f(res["radiometric_rtl_unchanged_pct"][c]) for c in CONDITIONS])
    lines.append(_table(["Method"] + list(CONDITIONS), rows))
    lines.append("\nCensus compares only the *order* of intensities inside the 5x5 window, so any "
                 "monotonic per-pixel transfer that keeps local order (offset, gain, gamma, smooth "
                 "vignetting) leaves most census codes unchanged; only rounding/clipping ties flip bits. "
                 "SGBM's Birchfield-Tomasi absolute-difference cost sees the full intensity change.\n")
    with open(os.path.join(outdir, "radiometric.md"), "w") as f:
        f.write("\n".join(lines))

    with open(os.path.join(outdir, "quality.json"), "w") as f:
        json.dump(res, f, indent=2, default=lambda o: None)


def main():
    ap = argparse.ArgumentParser(description="Evaluate RTL disparity quality and check gates.")
    ap.add_argument("--rtl-dir", default="build/rtl_out")
    ap.add_argument("--golden-only", action="store_true",
                    help="use golden outputs in place of RTL (pre-RTL testing)")
    ap.add_argument("--out", default=os.path.join(_ROOT, "reports"))
    ap.add_argument("--no-synthetic", action="store_true")
    a = ap.parse_args()
    res = evaluate(a.rtl_dir, a.golden_only, synth=not a.no_synthetic)
    write_reports(res, a.out)
    m = res["motorcycle"]
    for k, label in METHODS.items():
        if m[k]:
            print(f"{label:34s} bad2 {m[k]['bad2']:6.2f}  bad4 {m[k]['bad4']:6.2f}  "
                  f"invalid {m[k]['invalid_pct']:5.2f}  own-valid bad2 {m[k]['bad2_own_valid']:6.2f}")
    print("radiometric bad-2 (RTL / SGBM):",
          ", ".join(f"{c} {res['radiometric'][c]['rtl']['bad2']:.2f}/{res['radiometric'][c]['sgbm']['bad2']:.2f}"
                    for c in CONDITIONS if res['radiometric'][c]['rtl']))
    for k, v in res["gates"].items():
        if k != "all_pass":
            print(f"gate {k:30s} {'PASS' if v['pass'] else 'FAIL'}  value={v['value']} limit={v['limit']}")
    print(f"ALL GATES {'PASS' if res['gates']['all_pass'] else 'FAIL'}  ({res['runtime_s']} s)")
    return 0 if res["gates"]["all_pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
