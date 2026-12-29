#!/usr/bin/env python3
"""Depth-quality analysis of the RTL outputs (and freezing of the quality gates).

Normal mode (`make quality`, after the Verilator regression):
  1. every case in build/data/manifest.json must have <prefix>.s0.out and <prefix>.s0.hout written by
     the harness, byte-identical to the golden <prefix>.exp / .hexp (any further .sN.out too) -> else exit 1;
  2. metrics are computed from the RTL words: depth MAE / outlier rate per window-SBR bin and shot count,
     valid-pixel rate, pile-up bias vs lambda_s with and without Coates correction, RTL depth std vs
     sqrt(CRLB), comparison against the float log-matched-filter/centroid and Coates yardsticks;
  3. the frozen gates in reports/quality_gates.json are checked -> exit 1 on violation;
  4. writes reports/quality.md, reports/json/quality.json and figures in docs/img/.
  5. Coates in RTL (stretch, added after the gate freeze; reported, NOT gated): if --coates names a
     directory with a manifest (scripts/gen_coates_cases.py, Verilator run with CTRL=1), its RTL
     outputs must also be byte-identical to their golden, and the pile-up bias table "RTL off /
     RTL Coates / float Coates" plus Coates-on scene / emerge / CRLB metrics are added.

Freeze mode (`--freeze`, run once BEFORE any RTL output existed): computes the same metrics from the
golden .exp words and writes reports/quality_gates.json (refuses to overwrite without --force).

Errors are in TDC bins (37.5 mm): err = (depth_mm - true_range_mm) / 37.5. Outlier: |err| > 10 bins.
Window SBR = lambda_s / lambda_b (signal vs ambient photons per shot over the whole window).
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import hashlib
import json
import os
import subprocess
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "golden"), os.path.join(ROOT, "sim")]
import yardsticks as ys  # noqa: E402

MMB = 37.5
OUTLIER_BINS = 10.0
SBR_EDGES = [0.0, 0.01, 0.03, 0.1, 0.3, 1.0, 3.0, 10.0, np.inf]
GATE_SBR = 0.3
GATE_SHOTS = 1000
GATE_OUTLIER = 0.01
GATE_MAE = 0.3
GATES_PATH = os.path.join(ROOT, "reports", "quality_gates.json")
# semantic hash (yaml values, sorted JSON) of sim/params.yaml at the gate-freeze commit 10ee6b3
PARAMS_SEMANTIC_AT_FREEZE = "1ddff2634c1e88910d2391cf6316076562d113ab8fd1eacd39bb8b9b7d5d987e"


class QualityError(Exception):
    pass


# ----------------------------------------------------------------------------- loading
def case_prefix(data_dir, c):
    return os.path.join(data_dir, c["set"], c["name"])


def decode(w):
    w = np.asarray(w, np.uint64)
    return dict(depth=(w & np.uint64(0xFFFF)).astype(np.int64),
                conf=((w >> np.uint64(16)) & np.uint64(0xFF)).astype(np.int64),
                valid=((w >> np.uint64(31)) & np.uint64(1)).astype(bool))


def verify_rtl(manifest, data_dir) -> dict:
    """Every .s0.out/.s0.hout must exist and equal .exp/.hexp byte for byte."""
    missing, diff, extra_ok = [], [], 0
    for c in manifest["cases"]:
        pre = case_prefix(data_dir, c)
        for o, e in ((".s0.out", ".exp"), (".s0.hout", ".hexp")):
            if not os.path.exists(pre + o):
                missing.append(pre + o)
                continue
            if open(pre + o, "rb").read() != open(pre + e, "rb").read():
                diff.append(pre + o)
        for extra in glob.glob(pre + ".s*.out") + glob.glob(pre + ".s*.hout"):
            if extra.endswith((".s0.out", ".s0.hout")):
                continue
            ref = pre + (".exp" if extra.endswith(".out") else ".hexp")
            if open(extra, "rb").read() != open(ref, "rb").read():
                diff.append(extra)
            else:
                extra_ok += 1
    if missing:
        raise QualityError(f"{len(missing)} RTL output files missing (run the Verilator regression first), "
                           f"e.g. {missing[:3]}")
    if diff:
        raise QualityError(f"{len(diff)} RTL output files differ from the golden: {diff[:5]}")
    return dict(cases=len(manifest["cases"]), extra_seed_files=extra_ok)


def load_words(c, data_dir, src):
    return np.fromfile(case_prefix(data_dir, c) + (".exp" if src == "golden" else ".s0.out"), "<u8")


def case_truth(c, data_dir):
    pre = case_prefix(data_dir, c)
    z = np.load(pre + ".npz")
    return dict(gt_mm=np.load(pre + ".depth.npy").ravel().astype(np.float64),
                ls=z["lambda_s_0"].ravel().astype(np.float64))


# ----------------------------------------------------------------------------- metrics helpers
def err_stats(err, valid=None):
    err = np.asarray(err, float)
    n = err.size
    if n == 0:
        return dict(n=0)
    out = np.abs(err) > OUTLIER_BINS
    inl = err[~out]
    d = dict(n=int(n), outlier_rate=float(out.mean()),
             inlier_mae=float(np.abs(inl).mean()) if inl.size else None,
             inlier_bias=float(inl.mean()) if inl.size else None,
             inlier_std=float(inl.std()) if inl.size > 1 else None)
    if valid is not None:
        valid = np.asarray(valid, bool)
        d["valid_rate"] = float(valid.mean())
        d["outliers_flagged_invalid"] = float((~valid[out]).mean()) if out.any() else None
        d["inliers_valid"] = float(valid[~out].mean()) if (~out).any() else None
        d["outlier_rate_valid_only"] = float(out[valid].mean()) if valid.any() else None
    return d


def sbr_label(i):
    lo, hi = SBR_EDGES[i], SBR_EDGES[i + 1]
    return f"[{lo:g}, {hi:g})" if np.isfinite(hi) else f">= {lo:g}"


def r4(x):
    return None if x is None else round(float(x), 4)


def compute(manifest, data_dir, src, with_yardsticks=True):
    cases = manifest["cases"]
    M = dict(source=src)
    # ---- scene sets (headline + bulk): per-pixel table
    rows = []
    for c in cases:
        if c["set"] not in ("headline", "bulk"):
            continue
        d = decode(load_words(c, data_dir, src))
        t = case_truth(c, data_dir)
        err = (d["depth"] - t["gt_mm"]) / MMB
        rows.append(dict(c=c, err=err, valid=d["valid"], conf=d["conf"], ls=t["ls"],
                         sbr=t["ls"] / c["lambda_b"]))
    E = np.concatenate([r["err"] for r in rows])
    V = np.concatenate([r["valid"] for r in rows])
    S = np.concatenate([r["sbr"] for r in rows])
    LS = np.concatenate([r["ls"] for r in rows])
    N = np.concatenate([np.full(r["err"].size, r["c"]["shots"]) for r in rows])
    LB = np.concatenate([np.full(r["err"].size, r["c"]["lambda_b"]) for r in rows])
    SET = np.concatenate([np.full(r["err"].size, r["c"]["set"]) for r in rows])
    M["pixels_scene_sets"] = int(E.size)
    M["lambda_s_range"] = dict(p1=r4(np.percentile(LS, 1)), p50=r4(np.percentile(LS, 50)),
                               p99=r4(np.percentile(LS, 99)), min=r4(LS.min()), max=r4(LS.max()))
    # gate population
    gp = (N == GATE_SHOTS) & (S >= GATE_SBR)
    M["gate_population"] = dict(rule=f"headline+bulk, shots == {GATE_SHOTS}, window SBR >= {GATE_SBR}",
                                **{k: r4(v) if isinstance(v, float) else v for k, v in err_stats(E[gp], V[gp]).items()})
    M["gate_population_per_ambient"] = {
        f"{lb:g}": {k: r4(v) if isinstance(v, float) else v for k, v in err_stats(E[gp & (LB == lb)], V[gp & (LB == lb)]).items()}
        for lb in sorted(set(LB.tolist()))}
    # per SBR bin x shots x ambient
    tab = []
    bins = np.digitize(S, SBR_EDGES) - 1
    for n in sorted(set(N.tolist())):
        for lb in sorted(set(LB.tolist())) + [None]:
            for b in range(len(SBR_EDGES) - 1):
                m = (N == n) & (bins == b) & ((LB == lb) if lb is not None else True)
                if m.sum() == 0:
                    continue
                st = err_stats(E[m], V[m])
                tab.append(dict(shots=int(n), ambient=lb, sbr_bin=sbr_label(b),
                                sbr_mid=float(np.median(S[m])),
                                **{k: r4(v) if isinstance(v, float) else v for k, v in st.items()}))
    M["by_sbr"] = tab
    M["valid_rate"] = {f"shots={n} ambient={lb:g}": r4(V[(N == n) & (LB == lb)].mean())
                       for n in sorted(set(N.tolist())) for lb in sorted(set(LB.tolist()))}
    M["_px"] = dict(E=E, V=V, S=S, N=N, LB=LB, SET=SET)
    # ---- yardsticks on the 1000-shot scene cases
    if with_yardsticks:
        yE = {"engine": [], "logmf_centroid": [], "coates_parabolic": [], "coates_centroid": []}
        yS = []
        for r in rows:
            c = r["c"]
            if c["shots"] != GATE_SHOTS:
                continue
            evt = np.fromfile(case_prefix(data_dir, c) + ".evt", "<u2")
            Hh, _ = ys.histograms_from_evt(evt)
            gt_bins = case_truth(c, data_dir)["gt_mm"] / MMB
            yE["engine"].append(r["err"])
            yE["logmf_centroid"].append(ys.logmf_centroid(Hh)["t"] - gt_bins)
            ce = ys.coates_estimators(Hh, c["shots"])
            yE["coates_parabolic"].append(ce["parabolic"] - gt_bins)
            yE["coates_centroid"].append(ce["centroid"] - gt_bins)
            yS.append(r["sbr"])
        yS = np.concatenate(yS)
        yb = np.digitize(yS, SBR_EDGES) - 1
        ytab = []
        for b in range(len(SBR_EDGES) - 1):
            m = yb == b
            if not m.any():
                continue
            row = dict(sbr_bin=sbr_label(b), sbr_mid=float(np.median(yS[m])), n=int(m.sum()))
            for k, v in yE.items():
                st = err_stats(np.concatenate(v)[m])
                row[k] = dict(outlier_rate=r4(st["outlier_rate"]), inlier_mae=r4(st["inlier_mae"]),
                              inlier_bias=r4(st["inlier_bias"]))
            ytab.append(row)
        gm = yS >= GATE_SBR
        M["yardsticks_gate_population"] = {k: {kk: r4(vv) if isinstance(vv, float) else vv
                                               for kk, vv in err_stats(np.concatenate(v)[gm]).items()}
                                           for k, v in yE.items()}
        M["yardsticks_by_sbr"] = ytab
    # ---- pile-up sweep
    pc = next(c for c in cases if c["set"] == "pileup")
    meta = json.load(open(case_prefix(data_dir, pc) + ".meta.json"))
    lv = np.array(meta["rows_lambda_s"])
    d = decode(load_words(pc, data_dir, src))
    t = case_truth(pc, data_dir)
    gt_b = t["gt_mm"] / MMB
    err = (d["depth"] - t["gt_mm"]) / MMB
    Hh, _ = ys.histograms_from_evt(np.fromfile(case_prefix(data_dir, pc) + ".evt", "<u2"))
    ce = ys.coates_estimators(Hh, pc["shots"])
    raw_c = ys.logmf_centroid(Hh)["t"]
    W = pc["W"]
    pu = []
    for i, lam in enumerate(lv):
        sl = slice(i * W, (i + 1) * W)
        def bias(e):
            e = e[np.abs(e) <= OUTLIER_BINS]
            return r4(e.mean()) if e.size else None
        pu.append(dict(lambda_s=float(lam), engine_bias=bias(err[sl]),
                       engine_outlier=r4((np.abs(err[sl]) > OUTLIER_BINS).mean()),
                       engine_std=r4(err[sl][np.abs(err[sl]) <= OUTLIER_BINS].std()),
                       coates_parabolic_bias=bias(ce["parabolic"][sl] - gt_b[sl]),
                       logmf_centroid_bias=bias(raw_c[sl] - gt_b[sl]),
                       coates_centroid_bias=bias(ce["centroid"][sl] - gt_b[sl]),
                       detect_prob=r4(1 - np.exp(-lam)), valid_rate=r4(d["valid"][sl].mean())))
    M["pileup"] = dict(case=pc["name"], ambient=pc["lambda_b"], shots=pc["shots"], rows=pu)
    # ---- CRLB set
    cr = []
    for c in cases:
        if c["set"] != "crlb":
            continue
        d = decode(load_words(c, data_dir, src))
        t = case_truth(c, data_dir)
        err = (d["depth"] - t["gt_mm"]) / MMB
        lam = float(t["ls"][0])
        tau = float(t["gt_mm"][0] / MMB)
        crb = float(ys.crlb_bins(lam, c["lambda_b"], c["shots"], tau=tau)[0])
        inl = err[np.abs(err) <= OUTLIER_BINS]
        Hh, _ = ys.histograms_from_evt(np.fromfile(case_prefix(data_dir, c) + ".evt", "<u2"))
        cerr = ys.logmf_centroid(Hh)["t"] - t["gt_mm"] / MMB
        cinl = cerr[np.abs(cerr) <= OUTLIER_BINS]
        mad = float(1.4826 * np.median(np.abs(inl - np.median(inl)))) if inl.size else None
        st = err_stats(err, d["valid"])
        cr.append(dict(case=c["name"], lambda_b=c["lambda_b"], lambda_s=lam, sbr=lam / c["lambda_b"],
                       shots=c["shots"], sqrt_crlb_bins=r4(crb), sqrt_crlb_mm=r4(crb * MMB),
                       engine_std_bins=r4(inl.std()) if inl.size > 1 else None,
                       engine_robust_std_bins=r4(mad), engine_bias_bins=r4(inl.mean()) if inl.size else None,
                       centroid_std_bins=r4(cinl.std()) if cinl.size > 1 else None,
                       outlier_rate=r4(st["outlier_rate"]), valid_rate=r4(st["valid_rate"]),
                       outliers_flagged_invalid=r4(st.get("outliers_flagged_invalid")),
                       std_over_crlb=r4(mad / crb) if mad else None))
    cr.sort(key=lambda x: (x["lambda_b"], x["lambda_s"]))
    M["crlb"] = cr
    # ---- emerge
    em = []
    for c in cases:
        if c["set"] != "emerge":
            continue
        d = decode(load_words(c, data_dir, src))
        t = case_truth(c, data_dir)
        err = (d["depth"] - t["gt_mm"]) / MMB
        st = err_stats(err, d["valid"])
        em.append(dict(case=c["name"], shots=c["shots"], valid_rate=r4(st["valid_rate"]),
                       outlier_rate=r4(st["outlier_rate"]), inlier_mae=r4(st["inlier_mae"]),
                       outlier_rate_valid_only=r4(st["outlier_rate_valid_only"])))
    M["emerge"] = sorted(em, key=lambda x: x["shots"])
    # ---- de-risk expectations from the plan
    gpa = M["gate_population_per_ambient"]
    low = next(x for x in cr if x["lambda_b"] == 0.05 and abs(x["lambda_s"] - 0.0025) < 1e-9)
    low5 = next(x for x in cr if x["lambda_b"] == 0.5 and abs(x["lambda_s"] - 0.0025) < 1e-9)
    p1 = next(x for x in pu if x["lambda_s"] == 1.0)
    p4 = next(x for x in pu if x["lambda_s"] == 4.0)
    M["derisk"] = [
        dict(check="SBR>=0.3 & 1000 shots: outliers ~0 %", expected="~0", measured=M["gate_population"]["outlier_rate"]),
        dict(check="SBR>=0.3 & 1000 shots: inlier MAE, ambient 0.05", expected="0.10-0.27 bin", measured=gpa["0.05"]["inlier_mae"]),
        dict(check="SBR>=0.3 & 1000 shots: inlier MAE, ambient 0.5", expected="0.10-0.27 bin", measured=gpa["0.5"]["inlier_mae"]),
        dict(check="SBR>=0.3 & 1000 shots: inlier MAE, ambient 2", expected="(not in plan)", measured=gpa.get("2", {}).get("inlier_mae")),
        dict(check="lambda_s=0.0025, ambient 0.05, 1000 shots: outlier rate", expected="~51 %", measured=low["outlier_rate"]),
        dict(check="  ... outliers flagged invalid by T_DET", expected="mostly", measured=low["outliers_flagged_invalid"]),
        dict(check="lambda_s=0.0025, ambient 0.5, 1000 shots: outlier rate", expected="(info)", measured=low5["outlier_rate"]),
        dict(check="  ... outliers flagged invalid by T_DET", expected="mostly", measured=low5["outliers_flagged_invalid"]),
        dict(check="pile-up bias at lambda_s=1 (engine)", expected="~-0.3 bin", measured=p1["engine_bias"]),
        dict(check="pile-up bias at lambda_s=4 (engine)", expected="~-0.75 bin", measured=p4["engine_bias"]),
        dict(check="pile-up bias at lambda_s=1 / 4 after Coates (float)", expected="~0",
             measured=[p1["coates_parabolic_bias"], p4["coates_parabolic_bias"]]),
    ]
    return M


def compute_coates(M, man_c, coates_dir, manifest, data_dir):
    """Metrics of the RTL with Coates enabled (build/coates). Reported only, never gated."""
    cases_c = {(c["set"], c["name"]): c for c in man_c["cases"]}
    C = dict(source=os.path.relpath(coates_dir, ROOT), sets=sorted({c["set"] for c in man_c["cases"]}))
    # ---- pile-up sweep: RTL off / RTL Coates / float Coates
    pc = next(c for c in manifest["cases"] if c["set"] == "pileup")
    cc = cases_c[("pileup", pc["name"])]
    meta = json.load(open(case_prefix(data_dir, pc) + ".meta.json"))
    lv = np.array(meta["rows_lambda_s"])
    t = case_truth(pc, data_dir)
    gt_b = t["gt_mm"] / MMB
    d_off = decode(load_words(pc, data_dir, "rtl"))
    d_on = decode(load_words(cc, coates_dir, "rtl"))
    e_off = (d_off["depth"] - t["gt_mm"]) / MMB
    e_on = (d_on["depth"] - t["gt_mm"]) / MMB
    Hh, _ = ys.histograms_from_evt(np.fromfile(case_prefix(data_dir, pc) + ".evt", "<u2"))
    e_fl = ys.coates_estimators(Hh, pc["shots"])["parabolic"] - gt_b
    W = pc["W"]
    rows = []
    for i, lam in enumerate(lv):
        sl = slice(i * W, (i + 1) * W)

        def bias(e):
            e = e[np.abs(e) <= OUTLIER_BINS]
            return r4(e.mean()) if e.size else None

        def std(e):
            e = e[np.abs(e) <= OUTLIER_BINS]
            return r4(e.std()) if e.size > 1 else None
        rows.append(dict(lambda_s=float(lam), rtl_off_bias=bias(e_off[sl]), rtl_coates_bias=bias(e_on[sl]),
                         float_coates_bias=bias(e_fl[sl]), rtl_off_std=std(e_off[sl]),
                         rtl_coates_std=std(e_on[sl]), float_coates_std=std(e_fl[sl]),
                         rtl_off_valid=r4(d_off["valid"][sl].mean()), rtl_coates_valid=r4(d_on["valid"][sl].mean()),
                         rtl_coates_outlier=r4((np.abs(e_on[sl]) > OUTLIER_BINS).mean())))
    C["pileup"] = dict(case=pc["name"], ambient=pc["lambda_b"], shots=pc["shots"], rows=rows)
    # ---- scene set(s) with Coates: gate-population rule on the sets that were run, off vs on
    scene = []
    for s_name in ("headline", "bulk"):
        for c in manifest["cases"]:
            if c["set"] != s_name or (s_name, c["name"]) not in cases_c:
                continue
            t = case_truth(c, data_dir)
            on = decode(load_words(cases_c[(s_name, c["name"])], coates_dir, "rtl"))
            off = decode(load_words(c, data_dir, "rtl"))
            scene.append(dict(c=c, sbr=t["ls"] / c["lambda_b"], e_on=(on["depth"] - t["gt_mm"]) / MMB,
                              e_off=(off["depth"] - t["gt_mm"]) / MMB, v_on=on["valid"], v_off=off["valid"]))
    if scene:
        tab = []
        for n in sorted({r["c"]["shots"] for r in scene}):
            for lb in sorted({r["c"]["lambda_b"] for r in scene}):
                rr = [r for r in scene if r["c"]["shots"] == n and r["c"]["lambda_b"] == lb]
                if not rr:
                    continue
                S = np.concatenate([r["sbr"] for r in rr])
                m = S >= GATE_SBR
                row = dict(shots=int(n), ambient=lb, pixels=int(m.sum()))
                for k in ("off", "on"):
                    E = np.concatenate([r["e_" + k] for r in rr])[m]
                    V = np.concatenate([r["v_" + k] for r in rr])[m]
                    st = err_stats(E, V)
                    row[k] = dict(outlier_rate=r4(st.get("outlier_rate")), inlier_mae=r4(st.get("inlier_mae")),
                                  inlier_bias=r4(st.get("inlier_bias")), valid_rate=r4(st.get("valid_rate")))
                tab.append(row)
        C["scene_sbr_ge_0p3"] = dict(sets=sorted({r["c"]["set"] for r in scene}),
                                     rule=f"window SBR >= {GATE_SBR}", rows=tab)
    # ---- emerge / crlb with Coates
    em = []
    for c in manifest["cases"]:
        if c["set"] != "emerge" or ("emerge", c["name"]) not in cases_c:
            continue
        t = case_truth(c, data_dir)
        on = decode(load_words(cases_c[("emerge", c["name"])], coates_dir, "rtl"))
        st = err_stats((on["depth"] - t["gt_mm"]) / MMB, on["valid"])
        off = next(x for x in M["emerge"] if x["case"] == c["name"])
        em.append(dict(shots=c["shots"], valid_rate=r4(st["valid_rate"]), outlier_rate=r4(st["outlier_rate"]),
                       inlier_mae=r4(st["inlier_mae"]), off_valid_rate=off["valid_rate"],
                       off_outlier_rate=off["outlier_rate"], off_inlier_mae=off["inlier_mae"]))
    C["emerge"] = sorted(em, key=lambda x: x["shots"])
    cr = []
    for c in manifest["cases"]:
        if c["set"] != "crlb" or ("crlb", c["name"]) not in cases_c:
            continue
        t = case_truth(c, data_dir)
        on = decode(load_words(cases_c[("crlb", c["name"])], coates_dir, "rtl"))
        err = (on["depth"] - t["gt_mm"]) / MMB
        inl = err[np.abs(err) <= OUTLIER_BINS]
        mad = float(1.4826 * np.median(np.abs(inl - np.median(inl)))) if inl.size else None
        off = next(x for x in M["crlb"] if x["case"] == c["name"])
        cr.append(dict(case=c["name"], lambda_b=c["lambda_b"], lambda_s=float(t["ls"][0]),
                       sqrt_crlb_bins=off["sqrt_crlb_bins"], off_robust_std=off["engine_robust_std_bins"],
                       on_robust_std=r4(mad), off_std=off["engine_std_bins"],
                       on_std=r4(inl.std()) if inl.size > 1 else None, off_bias=off["engine_bias_bins"],
                       on_bias=r4(inl.mean()) if inl.size else None,
                       off_outlier=off["outlier_rate"], on_outlier=r4((np.abs(err) > OUTLIER_BINS).mean())))
    C["crlb"] = sorted(cr, key=lambda x: (x["lambda_b"], x["lambda_s"]))
    return C


def coates_figure(C, img_dir):
    plt = style()
    pu = C["pileup"]["rows"]
    lam = [r["lambda_s"] for r in pu]
    fig, a = plt.subplots(figsize=(6.4, 4))
    a.plot(lam, [r["rtl_off_bias"] for r in pu], color=C1, marker="o", label="RTL, Coates off (CTRL=0)")
    a.plot(lam, [r["rtl_coates_bias"] for r in pu], color=C2, marker="D", label="RTL, Coates on (integer, CTRL=1)")
    a.plot(lam, [r["float_coates_bias"] for r in pu], color=C3, marker="s", ls="--",
           label="float Coates + float parabolic (yardstick)")
    a.axhline(0, color=INK2, lw=0.8)
    a.set_xscale("log")
    a.set_xlabel("signal photons per shot lambda_s")
    a.set_ylabel("mean range error [bins]  (1 bin = 37.5 mm)")
    a.set_title(f"Pile-up bias vs lambda_s: RTL off / RTL Coates / float Coates "
                f"({C['pileup']['shots']} shots)")
    a.legend(fontsize=8)
    os.makedirs(img_dir, exist_ok=True)
    fig.savefig(os.path.join(img_dir, "pileup_bias_coates.png"))
    plt.close(fig)
    return "docs/img/pileup_bias_coates.png"


def coates_report(C, verify_c):
    L = ["", "## Coates pile-up correction in RTL (stretch goal; added after the gate freeze — reported, not gated)\n",
         f"RTL run with `CTRL.bit0 = 1`, `SHOTS = shots of the case` (spec §4.2a) on the sets {', '.join(C['sets'])} "
         f"(`{C['source']}`, generated by `scripts/gen_coates_cases.py` from the same event streams). All "
         f"{verify_c['cases']} Coates cases are byte-identical to the Coates golden (`*.s0.out`/`*.s0.hout` and "
         f"{verify_c['extra_seed_files']} further seed files). Frozen gates above are evaluated with Coates off "
         "(the default), exactly as before.\n",
         f"### Pile-up bias vs lambda_s: RTL off / RTL Coates / float Coates (set `pileup`, ambient "
         f"{C['pileup']['ambient']:g}, {C['pileup']['shots']} shots, 64 px per level, inliers |err| <= 10 bins)\n",
         "| lambda_s | RTL off bias [bin] | RTL Coates bias [bin] | float Coates bias [bin] | RTL off std | RTL Coates std | float Coates std | valid off / on |",
         "|---|---|---|---|---|---|---|---|"]
    for r in C["pileup"]["rows"]:
        L.append(f"| {r['lambda_s']:g} | {fmt(r['rtl_off_bias'])} | {fmt(r['rtl_coates_bias'])} | "
                 f"{fmt(r['float_coates_bias'])} | {fmt(r['rtl_off_std'])} | {fmt(r['rtl_coates_std'])} | "
                 f"{fmt(r['float_coates_std'])} | {fmt(r['rtl_off_valid'], True)} / {fmt(r['rtl_coates_valid'], True)} |")
    if "scene_sbr_ge_0p3" in C:
        sc = C["scene_sbr_ge_0p3"]
        L += ["", f"### Scenes ({', '.join(sc['sets'])}), {sc['rule']}: Coates off vs on\n",
              "| shots | ambient | pixels | outliers off / on | inlier MAE off / on [bin] | inlier bias off / on [bin] | valid off / on |",
              "|---|---|---|---|---|---|---|"]
        for r in sc["rows"]:
            o, n = r["off"], r["on"]
            L.append(f"| {r['shots']} | {r['ambient']:g} | {r['pixels']} | {fmt(o['outlier_rate'], True)} / "
                     f"{fmt(n['outlier_rate'], True)} | {fmt(o['inlier_mae'])} / {fmt(n['inlier_mae'])} | "
                     f"{fmt(o['inlier_bias'])} / {fmt(n['inlier_bias'])} | {fmt(o['valid_rate'], True)} / "
                     f"{fmt(n['valid_rate'], True)} |")
    if C["crlb"]:
        L += ["", "### Flat wall (set `crlb`): spread with Coates off vs on\n",
              "Robust std = 1.4826 * MAD. Depth words are integer mm, so the median absolute deviation takes few "
              "distinct values (multiples of 1/75 bin) and equal off / on entries are a quantization effect, not "
              "identical spreads; the inlier std column (|err| <= 10 bins) is not quantized.\n",
              "| ambient | lambda_s | sqrt(CRLB) [bin] | inlier std off / on | robust std (MAD) off / on | bias off / on | outliers off / on |",
              "|---|---|---|---|---|---|---|"]
        for r in C["crlb"]:
            L.append(f"| {r['lambda_b']:g} | {r['lambda_s']:g} | {fmt(r['sqrt_crlb_bins'])} | "
                     f"{fmt(r['off_std'])} / {fmt(r['on_std'])} | {fmt(r['off_robust_std'])} / "
                     f"{fmt(r['on_robust_std'])} | {fmt(r['off_bias'])} / {fmt(r['on_bias'])} | "
                     f"{fmt(r['off_outlier'], True)} / {fmt(r['on_outlier'], True)} |")
    if C["emerge"]:
        L += ["", "### Emerge (set `emerge`, ambient 0.5): Coates off vs on\n",
              "| shots | valid rate off / on | outlier rate off / on | inlier MAE off / on [bin] |", "|---|---|---|---|"]
        for r in C["emerge"]:
            L.append(f"| {r['shots']} | {fmt(r['off_valid_rate'], True)} / {fmt(r['valid_rate'], True)} | "
                     f"{fmt(r['off_outlier_rate'], True)} / {fmt(r['outlier_rate'], True)} | "
                     f"{fmt(r['off_inlier_mae'])} / {fmt(r['inlier_mae'])} |")
        L += ["", "Coates amplifies the shot noise of late bins (small D): at low SBR and higher ambient the "
              "outlier rate goes up (flat wall, ambient 0.5, lambda_s <= 0.02; emerge), while the inlier bias "
              "and MAE go down wherever pile-up matters. Enable it per operating point (CTRL is a frame register)."]
    return L


# ----------------------------------------------------------------------------- gates
def git_head():
    try:
        return subprocess.run(["git", "-C", ROOT, "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
    except Exception:
        return None


def sha256_bytes(b):
    import hashlib
    return hashlib.sha256(b).hexdigest()


def sha256(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def freeze(M, data_dir, force):
    if os.path.exists(GATES_PATH) and not force:
        raise QualityError(f"{GATES_PATH} exists (gates are frozen); use --force only to re-freeze deliberately")
    gp = M["gate_population"]
    g = dict(
        frozen_at=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        commit=git_head(),
        note="Frozen from the bit-exact golden model before any RTL output existed. "
             "RTL outputs must equal the golden byte for byte, so the RTL meets these gates iff the golden does "
             "on the same data; the gates guard against silent changes of the data, the golden or the host policy.",
        data=dict(params_sha256=sha256(os.path.join(ROOT, "sim", "params.yaml")),
                  manifest_sha256=sha256(os.path.join(data_dir, "manifest.json"))),
        rule=dict(population=gp["rule"], outlier_definition=f"|depth - true| > {OUTLIER_BINS:g} bins (37.5 mm/bin)",
                  sbr_definition="window SBR = lambda_s / lambda_b (photons per shot, before pile-up)"),
        gates=[dict(id="outlier_rate", metric="outlier_rate", op="<=", threshold=GATE_OUTLIER,
                    golden=gp["outlier_rate"]),
               dict(id="inlier_mae_bins", metric="inlier_mae", op="<=", threshold=GATE_MAE,
                    golden=gp["inlier_mae"])],
        golden_measured=dict(gate_population=gp, per_ambient=M["gate_population_per_ambient"],
                             derisk=M["derisk"], pileup=M["pileup"], crlb=M["crlb"]),
    )
    ok = gp["outlier_rate"] <= GATE_OUTLIER and gp["inlier_mae"] <= GATE_MAE
    os.makedirs(os.path.dirname(GATES_PATH), exist_ok=True)
    json.dump(g, open(GATES_PATH, "w"), indent=1)
    print(f"froze gates -> {GATES_PATH}: golden outlier {gp['outlier_rate']}, MAE {gp['inlier_mae']} "
          f"({'meets' if ok else 'VIOLATES'} its gates)")
    if not ok:
        raise QualityError("golden does not meet the gate rule")


def check_gates(M):
    if not os.path.exists(GATES_PATH):
        raise QualityError(f"{GATES_PATH} missing: gates must be frozen before the quality run")
    g = json.load(open(GATES_PATH))
    res = []
    for gate in g["gates"]:
        v = M["gate_population"][gate["metric"]]
        ok = v is not None and v <= gate["threshold"]
        res.append(dict(id=gate["id"], threshold=gate["threshold"], golden_at_freeze=gate["golden"], rtl=v, ok=ok))
    return g, res


# ----------------------------------------------------------------------------- figures
C1, C2, C3, C4 = "#257de0", "#f47230", "#00b894", "#6a4ce2"
INK, INK2 = "#191919", "#666666"


def style():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({
        "figure.dpi": 110, "savefig.dpi": 130, "font.size": 10, "axes.titlesize": 11,
        "axes.labelsize": 10, "axes.edgecolor": INK2, "axes.labelcolor": INK, "xtick.color": INK2,
        "ytick.color": INK2, "axes.spines.top": False, "axes.spines.right": False,
        "axes.grid": True, "grid.color": "#e4e4e4", "grid.linewidth": 0.7, "legend.frameon": False,
        "lines.linewidth": 2.0, "lines.markersize": 6, "savefig.bbox": "tight", "image.interpolation": "nearest",
    })
    return plt


def figures(M, manifest, data_dir, src, img_dir):
    plt = style()
    from matplotlib.colors import TwoSlopeNorm
    os.makedirs(img_dir, exist_ok=True)
    made = []
    cases = {c["name"]: c for c in manifest["cases"]}

    def save(fig, name):
        fig.savefig(os.path.join(img_dir, name))
        plt.close(fig)
        made.append(f"docs/img/{name}")

    # -- headline maps
    hc = cases["h00_b0p5_n1000"]
    H, W = hc["H"], hc["W"]
    d = decode(load_words(hc, data_dir, src))
    gt = case_truth(hc, data_dir)["gt_mm"]
    dep = d["depth"].astype(float)
    err = (dep - gt) / MMB
    vmax = float(np.percentile(gt, 99.5)) * 1.02
    fig, ax = plt.subplots(2, 2, figsize=(10.5, 7.2))
    im = ax[0, 0].imshow(gt.reshape(H, W), cmap="viridis", vmin=0, vmax=vmax)
    ax[0, 0].set_title("Ground-truth range")
    fig.colorbar(im, ax=ax[0, 0], label="range [mm]", shrink=0.85)
    show = np.ma.masked_where(~d["valid"].reshape(H, W), dep.reshape(H, W))
    cmap = plt.get_cmap("viridis").copy()
    cmap.set_bad("#d9d9d9")
    im = ax[0, 1].imshow(show, cmap=cmap, vmin=0, vmax=vmax)
    ax[0, 1].set_title(f"RTL depth (invalid = grey, {100 * d['valid'].mean():.0f} % valid)")
    fig.colorbar(im, ax=ax[0, 1], label="depth [mm]", shrink=0.85)
    im = ax[1, 0].imshow(d["conf"].reshape(H, W), cmap="Purples", vmin=0, vmax=255)
    ax[1, 0].set_title(f"RTL confidence (CONF_SHIFT = {json.load(open(case_prefix(data_dir, hc) + '.meta.json'))['frame_info'][0]['regs']['CONF_SHIFT']})")
    fig.colorbar(im, ax=ax[1, 0], label="conf [0..255]", shrink=0.85)
    o = np.abs(err) > OUTLIER_BINS
    em = np.ma.masked_where(o.reshape(H, W), np.clip(err * MMB, -150, 150).reshape(H, W))
    ecmap = plt.get_cmap("RdBu_r").copy()
    ecmap.set_bad(INK)
    im = ax[1, 1].imshow(em, cmap=ecmap, norm=TwoSlopeNorm(0, -150, 150))
    ax[1, 1].set_title(f"Depth error, RTL - truth (black = outlier > 10 bins, {100 * o.mean():.0f} %)")
    fig.colorbar(im, ax=ax[1, 1], label="error [mm]", shrink=0.85)
    for a in ax.flat:
        a.set_xticks([]); a.set_yticks([]); a.grid(False)
    fig.suptitle(f"Headline scene 0, {W}x{H}, ambient 0.5 photons/shot, 1000 shots", color=INK)
    save(fig, "headline_maps.png")

    # -- RTL-dumped histograms (.s0.hout) with detected peak
    fig, axs = plt.subplots(1, 3, figsize=(13, 3.6), sharey=False)
    for a, amb in zip(axs, ("0p05", "0p5", "2")):
        c = cases[f"h00_b{amb}_n1000"]
        pre = case_prefix(data_dir, c)
        hb = np.fromfile(pre + (".hexp" if src == "golden" else ".s0.hout"), "<u4")
        hist = (hb & 0xFFFF).astype(float)
        meta = json.load(open(pre + ".meta.json"))
        dbg = meta["frame_info"][0]["regs"]["DBG_PIXEL"]
        w = decode(load_words(c, data_dir, src))
        dmm = w["depth"][dbg]
        t = case_truth(c, data_dir)
        peak_bin = (dmm - 19) / MMB
        true_bin = t["gt_mm"][dbg] / MMB - 0.5
        a.fill_between(np.arange(hist.size + 1), np.r_[hist, hist[-1]], step="post", color=C1, lw=0)
        a.set_xlim(0, hist.size)
        far = np.abs(np.arange(hist.size) - true_bin) > 15
        a.set_ylim(0, max(4.0, 5 * float(np.percentile(hist[far], 99))))   # background view; peak in inset
        a.axvline(peak_bin, color=C2, lw=1.5, label=f"RTL peak k+frac = {peak_bin:.2f}")
        a.axvline(true_bin, color=INK, lw=1.0, ls="--", label=f"truth = {true_bin:.2f}")
        sbr = t["ls"][dbg] / c["lambda_b"]
        a.set_title(f"ambient {c['lambda_b']:g}: pixel {dbg}, SBR {sbr:.2f}, "
                    f"{'valid' if w['valid'][dbg] else 'invalid'}", fontsize=10)
        a.set_xlabel("TDC bin (250 ps)")
        a.legend(fontsize=8, loc="upper left")
        ins = a.inset_axes([0.56, 0.38, 0.4, 0.42])
        lo, hi = int(max(0, true_bin - 12)), int(min(hist.size, true_bin + 13))
        ins.bar(np.arange(lo, hi), hist[lo:hi], width=1.0, color=C1, linewidth=0)
        ins.axvline(peak_bin, color=C2, lw=1.5)
        ins.axvline(true_bin, color=INK, lw=1.0, ls="--")
        ins.tick_params(labelsize=7)
        ins.grid(False)
    axs[0].set_ylabel("counts (1000 shots), peak clipped")
    fig.suptitle("RTL debug histograms (m_axis_hist dump, headline scene 0, 1000 shots); inset: +-12 bins around truth",
                 color=INK, y=1.04)
    save(fig, "debug_histograms.png")

    # -- MAE / outliers vs SBR
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(11, 4))
    for lb, col in ((0.05, C1), (0.5, C2), (2.0, C3)):
        for n, ls_ in ((1000, "-"), (200, ":")):
            rows = [r for r in M["by_sbr"] if r["ambient"] == lb and r["shots"] == n and r["n"] >= 20]
            if not rows:
                continue
            x = [r["sbr_mid"] for r in rows]
            a1.plot(x, [100 * r["outlier_rate"] for r in rows], ls_, color=col, marker="o",
                    label=f"ambient {lb:g}, {n} shots")
            ok = [(xx, r["inlier_mae"]) for xx, r in zip(x, rows) if r["inlier_mae"] is not None]
            a2.plot(*zip(*ok), ls_, color=col, marker="o", label=f"ambient {lb:g}, {n} shots")
    for a in (a1, a2):
        a.set_xscale("log")
        a.axvline(GATE_SBR, color=INK2, lw=1, ls="--")
        a.set_xlabel("window SBR = lambda_s / lambda_b")
    a1.axhline(100 * GATE_OUTLIER, color=INK2, lw=0.8)
    a1.set_ylabel("outlier rate [%]  (|err| > 10 bins)")
    a1.set_title("Outliers vs SBR (headline + bulk, RTL)")
    a2.axhline(GATE_MAE, color=INK2, lw=0.8)
    a2.set_ylabel("inlier MAE [bins]  (1 bin = 37.5 mm)")
    a2.set_title("Inlier MAE vs SBR (gate: SBR >= 0.3, 1000 shots)")
    a2.set_ylim(0, None)
    a2.legend(fontsize=8)
    save(fig, "mae_outliers_vs_sbr.png")

    # -- yardsticks vs SBR (1000 shots)
    if "yardsticks_by_sbr" in M:
        fig, (a1, a2) = plt.subplots(1, 2, figsize=(11, 4))
        names = (("engine", "RTL engine", C1), ("logmf_centroid", "float log-MF + centroid", C2),
                 ("coates_parabolic", "Coates + float parabolic", C3), ("coates_centroid", "Coates + centroid", C4))
        rows = [r for r in M["yardsticks_by_sbr"] if r["n"] >= 20]
        x = [r["sbr_mid"] for r in rows]
        for k, lab, col in names:
            a1.plot(x, [100 * r[k]["outlier_rate"] for r in rows], color=col, marker="o", label=lab)
            pts = [(xx, r[k]["inlier_mae"]) for xx, r in zip(x, rows) if r[k]["inlier_mae"] is not None]
            a2.plot(*zip(*pts), color=col, marker="o", label=lab)
        for a in (a1, a2):
            a.set_xscale("log")
            a.set_xlabel("window SBR")
        a1.set_ylabel("outlier rate [%]")
        a2.set_ylabel("inlier MAE [bins]")
        a2.set_ylim(0, None)
        a1.set_title("RTL vs float yardsticks: outliers (1000 shots)")
        a2.set_title("RTL vs float yardsticks: inlier MAE")
        a2.legend(fontsize=8)
        save(fig, "yardsticks_vs_sbr.png")

    # -- pile-up bias
    pu = M["pileup"]["rows"]
    lam = [r["lambda_s"] for r in pu]
    fig, a = plt.subplots(figsize=(6.4, 4))
    a.plot(lam, [r["engine_bias"] for r in pu], color=C1, marker="o", label="RTL engine (no correction)")
    a.plot(lam, [r["coates_parabolic_bias"] for r in pu], color=C3, marker="s", label="Coates + float parabolic")
    a.plot(lam, [r["logmf_centroid_bias"] for r in pu], color=C2, marker="^", ls=":", label="float log-MF + centroid")
    a.axhline(0, color=INK2, lw=0.8)
    a.set_xscale("log")
    a.set_xlabel("signal photons per shot lambda_s")
    a.set_ylabel("mean range error [bins]  (1 bin = 37.5 mm)")
    a.set_title(f"Pile-up bias (ambient {M['pileup']['ambient']:g}, {M['pileup']['shots']} shots, 64 px/level)")
    a.legend(fontsize=8)
    save(fig, "pileup_bias.png")

    # -- std vs sqrt(CRLB)
    fig, a = plt.subplots(figsize=(6.4, 4))
    for lb, col in ((0.05, C1), (0.5, C2)):
        rr = [r for r in M["crlb"] if r["lambda_b"] == lb]
        s = [r["sbr"] for r in rr]
        a.plot(s, [r["sqrt_crlb_bins"] for r in rr], "--", color=col, label=f"sqrt(CRLB), ambient {lb:g}")
        a.plot(s, [r["engine_std_bins"] for r in rr], "-", color=col, marker="o",
               label=f"RTL std (|err| <= 10 bins), ambient {lb:g}")
    a.set_xscale("log")
    a.set_yscale("log")
    a.set_xlabel("window SBR")
    a.set_ylabel("range std [bins]  (1 bin = 37.5 mm)")
    a.set_title("RTL depth spread vs Cramer-Rao bound (flat wall, 1000 shots)")
    a.legend(fontsize=8)
    save(fig, "std_vs_crlb.png")

    # -- depth emerges GIF
    import imageio.v3 as iio
    em = sorted([c for c in manifest["cases"] if c["set"] == "emerge"], key=lambda c: c["shots"])
    gt = case_truth(em[0], data_dir)["gt_mm"]
    H, W = em[0]["H"], em[0]["W"]
    vmax = float(np.percentile(gt, 99.5)) * 1.02
    frames = []
    for c in em:
        d = decode(load_words(c, data_dir, src))
        fig, ax = plt.subplots(1, 2, figsize=(8.6, 3.4))
        show = np.ma.masked_where(~d["valid"].reshape(H, W), d["depth"].reshape(H, W).astype(float))
        cmap = plt.get_cmap("viridis").copy()
        cmap.set_bad("#d9d9d9")
        im = ax[0].imshow(show, cmap=cmap, vmin=0, vmax=vmax)
        fig.colorbar(im, ax=ax[0], label="depth [mm]", shrink=0.9)
        ax[0].set_title(f"RTL depth, {c['shots']} shots ({100 * d['valid'].mean():.0f} % valid)")
        im = ax[1].imshow(d["conf"].reshape(H, W), cmap="Purples", vmin=0, vmax=255)
        fig.colorbar(im, ax=ax[1], label="conf", shrink=0.9)
        ax[1].set_title("RTL confidence")
        for a in ax:
            a.set_xticks([]); a.set_yticks([]); a.grid(False)
        fig.canvas.draw()
        frames.append(np.asarray(fig.canvas.buffer_rgba())[..., :3].copy())
        plt.close(fig)
    iio.imwrite(os.path.join(img_dir, "depth_emerges.gif"), np.stack(frames), duration=900, loop=0)
    made.append("docs/img/depth_emerges.gif")
    return made


# ----------------------------------------------------------------------------- report
def fmt(x, pct=False, nd=3):
    if x is None:
        return "-"
    if isinstance(x, list):
        return " / ".join(fmt(v, pct, nd) for v in x)
    return f"{100 * x:.1f} %" if pct else f"{x:.{nd}f}"


def write_report(M, gates, gate_res, verify, figs, path, extra=()):
    gp = M["gate_population"]
    L = [f"# Depth quality of the RTL engine\n",
         f"Generated by `scripts/quality.py` (`make quality`) at {dt.datetime.now().strftime('%Y-%m-%d %H:%M')}. "
         f"All numbers are computed from the **RTL output words** (`*.s0.out`), after asserting that all "
         f"{verify['cases']} cases are byte-identical to the golden (`*.exp`, `*.hexp`).\n",
         "Errors in TDC bins (1 bin = 250 ps = 37.5 mm); outlier = |err| > 10 bins; window SBR = lambda_s / lambda_b.\n",
         "## Frozen gates\n",
         f"Frozen {gates['frozen_at']} at commit `{(gates.get('commit') or '?')[:10]}` (before any RTL output existed). "
         f"Population: {gates['rule']['population']} ({gp['n']:,} pixels).\n",
         "| Gate | Threshold | Golden at freeze | RTL | |", "|---|---|---|---|---|"]
    for r in gate_res:
        L.append(f"| {r['id']} | <= {r['threshold']} | {r['golden_at_freeze']} | {r['rtl']} | {'PASS' if r['ok'] else 'FAIL'} |")
    L += ["", "## Gate population per ambient (1000 shots, SBR >= 0.3)\n",
          "| ambient | pixels | outlier rate | inlier MAE [bin] | inlier bias [bin] | valid rate |", "|---|---|---|---|---|---|"]
    for k, v in M["gate_population_per_ambient"].items():
        L.append(f"| {k} | {v['n']} | {fmt(v.get('outlier_rate'), True)} | {fmt(v.get('inlier_mae'))} | "
                 f"{fmt(v.get('inlier_bias'))} | {fmt(v.get('valid_rate'), True)} |")
    L += ["", "## De-risk expectations (from the plan)\n", "| Check | Expected | Measured |", "|---|---|---|"]
    for r in M["derisk"]:
        L.append(f"| {r['check']} | {r['expected']} | {fmt(r['measured'])} |")
    L += ["", "## MAE / outliers / valid rate per SBR bin (headline + bulk, all ambients)\n",
          "| shots | SBR bin | pixels | outlier rate | inlier MAE [bin] | inlier bias [bin] | valid rate | outliers flagged invalid |",
          "|---|---|---|---|---|---|---|---|"]
    for r in M["by_sbr"]:
        if r["ambient"] is None:
            L.append(f"| {r['shots']} | {r['sbr_bin']} | {r['n']} | {fmt(r['outlier_rate'], True)} | {fmt(r['inlier_mae'])} | "
                     f"{fmt(r['inlier_bias'])} | {fmt(r['valid_rate'], True)} | {fmt(r.get('outliers_flagged_invalid'), True)} |")
    L += ["", "Per ambient (1000 shots):\n", "| ambient | SBR bin | pixels | outlier rate | inlier MAE | valid rate |",
          "|---|---|---|---|---|---|"]
    for r in M["by_sbr"]:
        if r["ambient"] is not None and r["shots"] == 1000:
            L.append(f"| {r['ambient']:g} | {r['sbr_bin']} | {r['n']} | {fmt(r['outlier_rate'], True)} | "
                     f"{fmt(r['inlier_mae'])} | {fmt(r['valid_rate'], True)} |")
    L += ["", "Valid-pixel rate per operating point (all pixels):\n", "| operating point | valid |", "|---|---|"]
    L += [f"| {k} | {fmt(v, True)} |" for k, v in M["valid_rate"].items()]
    if "yardsticks_by_sbr" in M:
        L += ["", "## RTL vs float yardsticks (headline + bulk, 1000 shots)\n",
              "| SBR bin | pixels | RTL outl / MAE | log-MF+centroid outl / MAE | Coates+parabolic outl / MAE | Coates+centroid outl / MAE |",
              "|---|---|---|---|---|---|"]
        for r in M["yardsticks_by_sbr"]:
            cells = [f"{fmt(r[k]['outlier_rate'], True)} / {fmt(r[k]['inlier_mae'])}"
                     for k in ("engine", "logmf_centroid", "coates_parabolic", "coates_centroid")]
            L.append(f"| {r['sbr_bin']} | {r['n']} | " + " | ".join(cells) + " |")
    L += ["", f"## Pile-up bias (set `pileup`: ambient {M['pileup']['ambient']:g}, {M['pileup']['shots']} shots, "
              "range 15 m + uniform sub-bin offset, 64 px per level)\n",
          "| lambda_s | P(signal detect)/shot | RTL bias [bin] | RTL std | Coates+parabolic bias | log-MF+centroid bias | Coates+centroid bias | valid |",
          "|---|---|---|---|---|---|---|---|"]
    for r in M["pileup"]["rows"]:
        L.append(f"| {r['lambda_s']:g} | {fmt(r['detect_prob'])} | {fmt(r['engine_bias'])} | {fmt(r['engine_std'])} | "
                 f"{fmt(r['coates_parabolic_bias'])} | {fmt(r['logmf_centroid_bias'])} | {fmt(r['coates_centroid_bias'])} | "
                 f"{fmt(r['valid_rate'], True)} |")
    L += ["", "## RTL spread vs Cramer-Rao bound (set `crlb`: flat wall, t0 = 400.3 bins, 768 px per level, 1000 shots)\n",
          "| ambient | lambda_s | SBR | sqrt(CRLB) [bin] | sqrt(CRLB) [mm] | RTL robust std [bin] | RTL std (inliers) | std/sqrt(CRLB) | float centroid std | RTL bias | outliers | outliers flagged invalid | valid |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in M["crlb"]:
        L.append(f"| {r['lambda_b']:g} | {r['lambda_s']:g} | {r['sbr']:.3g} | {fmt(r['sqrt_crlb_bins'])} | {fmt(r['sqrt_crlb_mm'], nd=1)} | "
                 f"{fmt(r['engine_robust_std_bins'])} | {fmt(r['engine_std_bins'])} | {fmt(r['std_over_crlb'], nd=2)} | "
                 f"{fmt(r['centroid_std_bins'])} | {fmt(r['engine_bias_bins'])} | {fmt(r['outlier_rate'], True)} | "
                 f"{fmt(r['outliers_flagged_invalid'], True)} | {fmt(r['valid_rate'], True)} |")
    L += ["", "## Depth emerging with shot count (set `emerge`: headline scene 0, ambient 0.5, nested shots)\n",
          "| shots | valid rate | outlier rate (all) | outlier rate (valid only) | inlier MAE [bin] |", "|---|---|---|---|---|"]
    for r in M["emerge"]:
        L.append(f"| {r['shots']} | {fmt(r['valid_rate'], True)} | {fmt(r['outlier_rate'], True)} | "
                 f"{fmt(r['outlier_rate_valid_only'], True)} | {fmt(r['inlier_mae'])} |")
    L += list(extra)
    L += ["", "## Figures\n"] + [f"* `{f}`" for f in figs] + [""]
    open(path, "w").write("\n".join(L))


def strip_private(M):
    return {k: v for k, v in M.items() if not k.startswith("_")}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default=os.path.join(ROOT, "build", "data"))
    ap.add_argument("--freeze", action="store_true", help="compute from the golden .exp and freeze the gates")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--img", default=os.path.join(ROOT, "docs", "img"))
    ap.add_argument("--report", default=os.path.join(ROOT, "reports", "quality.md"))
    ap.add_argument("--json", default=os.path.join(ROOT, "reports", "json", "quality.json"))
    ap.add_argument("--fourier", default="", help="Fourier-mode case directory (scripts/gen_fourier_cases.py, "
                    "stretch 2); its outputs are verified and reported, never gated")
    ap.add_argument("--coates", default="", help="Coates-enabled case directory (scripts/gen_coates_cases.py); "
                    "its outputs are verified and reported, never gated")
    a = ap.parse_args(argv)
    try:
        man_path = os.path.join(a.data, "manifest.json")
        if not os.path.exists(man_path):
            raise QualityError(f"{man_path} missing (run `make data`)")
        manifest = json.load(open(man_path))
        if a.freeze:
            M = compute(manifest, a.data, "golden")
            freeze(M, a.data, a.force)
            return 0
        verify = verify_rtl(manifest, a.data)
        print(f"quality: {verify['cases']} cases, RTL .s0.out/.s0.hout byte-identical to golden")
        M = compute(manifest, a.data, "rtl")
        gates, gate_res = check_gates(M)
        hs = dict(params_sha256=sha256(os.path.join(ROOT, "sim", "params.yaml")),
                  manifest_sha256=sha256(os.path.join(a.data, "manifest.json")))
        if hs["manifest_sha256"] != gates["data"]["manifest_sha256"]:
            raise QualityError("data manifest changed since the gates were frozen")
        # sim/params.yaml changed after the freeze only in comments (commit 23f8d3f documents the
        # 2*h0 T_DET floor added in sim/photons.py); recorded, not fatal. Any semantic change fails.
        import yaml
        sem = sha256_bytes(json.dumps(yaml.safe_load(open(os.path.join(ROOT, 'sim', 'params.yaml'))), sort_keys=True).encode())
        if sem != PARAMS_SEMANTIC_AT_FREEZE:
            raise QualityError(f"sim/params.yaml values changed since the gates were frozen ({sem})")
        verify["params_raw_sha256_matches_freeze"] = hs["params_sha256"] == gates["data"]["params_sha256"]
        figs = figures(M, manifest, a.data, "rtl", a.img)
        extra, Cq = [], None
        if a.coates:
            man_c_path = os.path.join(a.coates, "manifest.json")
            if not os.path.exists(man_c_path):
                raise QualityError(f"{man_c_path} missing (run `make verilator_coates`)")
            man_c = json.load(open(man_c_path))
            verify_c = verify_rtl(man_c, a.coates)
            print(f"quality: {verify_c['cases']} Coates cases, RTL outputs byte-identical to the Coates golden")
            Cq = compute_coates(M, man_c, a.coates, manifest, a.data)
            Cq["verify"] = verify_c
            figs.append(coates_figure(Cq, a.img))
            extra = coates_report(Cq, verify_c)
            for r in Cq["pileup"]["rows"]:
                if r["lambda_s"] in (1.0, 4.0):
                    print(f"  pile-up bias lambda_s={r['lambda_s']:g}: RTL off {r['rtl_off_bias']}, "
                          f"RTL Coates {r['rtl_coates_bias']}, float Coates {r['float_coates_bias']} (reported, not gated)")
        Fq = None
        if a.fourier:
            import quality_fourier as qf
            man_f_path = os.path.join(a.fourier, "manifest.json")
            if not os.path.exists(man_f_path):
                raise QualityError(f"{man_f_path} missing (run `make verilator_fourier`)")
            man_f = json.load(open(man_f_path))
            if not man_f.get("fourier"):
                raise QualityError(f"{man_f_path} is not a Fourier manifest")
            Fq = qf.compute_fourier(man_f, a.fourier, manifest, a.data, verify_rtl)
            print(f"quality: {Fq['verify']['cases']} Fourier cases, RTL outputs byte-identical to the Fourier golden")
            figs.append(qf.fourier_figure(Fq, a.img, style, (C1, C2, C3, C4, INK2)))
            extra = list(extra) + qf.fourier_report(Fq)
        write_report(M, gates, gate_res, verify, figs, a.report, extra)
        os.makedirs(os.path.dirname(a.json), exist_ok=True)
        json.dump(dict(strip_private(M), verify=verify, gates=gate_res, figures=figs,
                       **({"coates": Cq} if Cq else {}), **({"fourier": Fq} if Fq else {})),
                  open(a.json, "w"), indent=1)
        for r in gate_res:
            print(f"  gate {r['id']}: RTL {r['rtl']} <= {r['threshold']}: {'PASS' if r['ok'] else 'FAIL'}")
        if not all(r["ok"] for r in gate_res):
            raise QualityError("quality gate violated")
        print(f"quality: PASS -> {a.report}")
        return 0
    except QualityError as e:
        print(f"quality: ERROR: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
