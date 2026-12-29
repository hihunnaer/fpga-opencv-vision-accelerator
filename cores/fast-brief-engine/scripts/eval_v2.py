#!/usr/bin/env python3
"""v2 evaluation: rotation / scale / perspective robustness of the multi-scale oriented engine.

Methods
  v1      v1 engine: single-scale FAST-9/16 t=20 + 3x3 NMS + un-steered BRIEF-256 PATCH 31
          (model/fbe_golden.golden_frame; v1 RTL == golden is gated by the v1 regressions).
  v2      v2 engine: 3-level cv2.pyrDown pyramid x FAST/NMS x integer 32-bin orientation x
          steered BRIEF-256 (scripts/features_v2.py; source golden or RTL).
  v2_l0   ablation: v2 level 0 only (orientation + steering, no pyramid). Identical to a
          levels=1 run because admission is per level.
  orb8    cv2.ORB_create(nfeatures=200000, scaleFactor=1.2, nlevels=8, fastThreshold=20)
  orb3    cv2.ORB_create(nfeatures=200000, scaleFactor=2.0, nlevels=3, fastThreshold=20)
          (same level count / ratio as v2; ORB uses cv2.resize, Harris ranking, float angles,
          Gaussian 7x7 sigma 2 smoothing, edgeThreshold 31 per level)

Ground truth
  Each base image I1 (bundled skimage / sklearn image, grey, longer side --max-side px) is warped
  with an exactly known matrix H (same canvas, INTER_LINEAR, black border) -> I2:
    rotation : cv2.warpAffine, rotation about the image centre ((w-1)/2, (h-1)/2) by
               0, 15, ..., 345 deg at scale 1;
    scale    : cv2.warpAffine, isotropic scale about the centre, s in {0.5, 0.63, 0.79, 1.0,
               1.26, 1.59, 2.0} at rotation 0;
    perspective : 3 homographies, cv2.warpPerspective.

Keypoint scale. Every keypoint has a position p in level-0 (input-frame) pixels and a scale s:
  v1, v2_l0 : s = 1;  v2 : s = 2**level, p = (x, y) * 2**level (exact for pyrDown, see
  features_v2.py);  ORB : s = scaleFactor**octave, p = kp.pt (OpenCV's own level-0 mapping).
  A keypoint (p1, s1) of I1 is mapped to I2 as q = H p1 with predicted scale
  sq = s1 * sigma(p1), sigma = sqrt(|det J_H(p1)|) (local area scale of H).

Correspondence criterion with tolerance eps (px at level-0 scale):
  (i, j) correspond iff ||q_i - p2_j|| <= eps * max(sq_i, s2_j)       (eps scaled by 2**level)
                    and |log2(s2_j / sq_i)| <= 1                       (scales within one octave)
  The scale gate stops coarse keypoints (8-12 px radius at level 2) from "repeating" by chance
  on any nearby fine-scale corner.

Visibility: a keypoint counts only if it lies >= MARGIN * s px inside both valid regions
  (frame of I1, warped frame of I2; measured with a distance transform), which removes the
  artificial corners of the black warp border, also at coarse levels.

Metrics per (transform, method), micro-averaged (sums over the image set):
  kp            mean number of keypoints in I2 (all levels)
  repeatability #(visible kp1 with a corresponding visible kp2, eps = EPS_REP = 2) / #visible kp1
  matching      descriptors of visible keypoints with a valid descriptor; BFMatcher(NORM_HAMMING)
                knnMatch k=2 + Lowe ratio 0.8 (query I1 -> train I2).
                correct  = match (i, j) satisfying the criterion with eps = EPS_MATCH = 3
                precision = correct / matches
                recall    = correct / #GT correspondences, where GT correspondences = visible,
                            descriptor-valid kp1 having >= 1 corresponding visible, descriptor-valid
                            kp2 (eps = EPS_MATCH). recall <= 1 by construction.
                #correct  = correct matches per image pair.
Outputs: build/reports/eval_v2.json, build/reports/eval_v2.md, docs/img/v2_rotation.png,
docs/img/v2_scale.png, optional docs/img/v2_tracking.gif.
"""
import argparse
import json
import os
import sys
import time

import cv2
import numpy as np
from scipy.spatial import cKDTree

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "model"))
from features_v2 import get_features_v2_batch, resolve_source_v2, RTL_DROPS  # noqa: E402
from brief_golden import words_to_bytes  # noqa: E402
from fbe_golden import golden_frame  # noqa: E402
from datasets import base_images  # noqa: E402

BASE_NAMES = ["camera", "astronaut", "coffee", "chelsea", "rocket", "brick", "coins", "text",
              "china", "flower"]
T = 20
EPS_REP = 2.0
EPS_MATCH = 3.0
RATIO = 0.8
MARGIN = 16
ANGLES = list(range(0, 360, 15))
SCALES = [0.5, 0.63, 0.79, 1.0, 1.26, 1.59, 2.0]
METHODS = {
    "v1": "v1: FAST-9 t=20 + NMS + BRIEF-256 P31, single scale, un-steered",
    "v2": "v2: 3-level pyrDown x FAST/NMS x 32-bin orientation x steered BRIEF",
    "v2_l0": "v2 level 0 only (orientation, no pyramid) - ablation",
    "orb8": "cv2 ORB, 8 levels x1.2, fastThreshold=20 (reference)",
    "orb3": "cv2 ORB, 3 levels x2, fastThreshold=20 (closest to v2)",
}
SHORT = {"v1": "v1", "v2": "v2", "v2_l0": "v2 L0-only", "orb8": "ORB 8x1.2", "orb3": "ORB 3x2"}
# fixed categorical order (reference palette slots 1..5), colour follows the method
COLORS = {"v2": "#257de0", "v1": "#f47230", "v2_l0": "#00b894", "orb8": "#f2a600",
          "orb3": "#ee7fac"}
MARKERS = {"v2": "o", "v1": "s", "v2_l0": "D", "orb8": "^", "orb3": "v"}
LSTYLE = {"v2": "-", "v1": "-", "v2_l0": "-", "orb8": "--", "orb3": "--"}


# ----------------------------------------------------------------------------- transforms
def _centred(M, w, h):
    cx, cy = (w - 1) / 2.0, (h - 1) / 2.0
    C = np.array([[1, 0, cx], [0, 1, cy], [0, 0, 1]], np.float64)
    Ci = np.array([[1, 0, -cx], [0, 1, -cy], [0, 0, 1]], np.float64)
    return C @ M @ Ci


def _rot(deg, s=1.0):
    a = np.deg2rad(deg)
    return np.array([[s * np.cos(a), -s * np.sin(a), 0], [s * np.sin(a), s * np.cos(a), 0],
                     [0, 0, 1]], np.float64)


PERSP = {
    "persp_mild": np.array([[1.0, 0.05, 0], [-0.03, 0.95, 0], [3.5e-4, 2.5e-4, 1]], np.float64),
    "persp_tilt_x": np.array([[1.0, 0, 0], [0, 1.0, 0], [9e-4, 0, 1]], np.float64),
    "persp_tilt_rot30": _rot(30) @ np.array([[1.0, 0, 0], [0, 1.0, 0], [0, 7e-4, 1]], np.float64),
}


def transforms():
    out = []
    for a in ANGLES:
        out.append({"name": f"rot{a}", "group": "rotation", "angle": a, "scale": 1.0,
                    "kind": "affine", "M": _rot(a)})
    for s in SCALES:
        out.append({"name": f"scale{s:g}", "group": "scale", "angle": 0, "scale": s,
                    "kind": "affine", "M": _rot(0, s)})
    for n, M in PERSP.items():
        out.append({"name": n, "group": "perspective", "angle": None, "scale": None,
                    "kind": "persp", "M": M})
    return out


def warp(img, tr):
    h, w = img.shape
    H = _centred(tr["M"], w, h)
    if tr["kind"] == "affine":
        I2 = cv2.warpAffine(img, H[:2], (w, h), flags=cv2.INTER_LINEAR,
                            borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    else:
        I2 = cv2.warpPerspective(img, H, (w, h), flags=cv2.INTER_LINEAR,
                                 borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    return H, I2


def project(H, pts):
    pts = np.asarray(pts, np.float64).reshape(-1, 2)
    if len(pts) == 0:
        return pts
    p = np.c_[pts, np.ones(len(pts))] @ H.T
    return p[:, :2] / p[:, 2:3]


def local_scale(H, pts):
    """sqrt(|det J_H|) at pts (finite differences, exact for affine)."""
    if len(pts) == 0:
        return np.zeros(0)
    a = project(H, pts)
    bx = project(H, pts + [1.0, 0.0]) - a
    by = project(H, pts + [0.0, 1.0]) - a
    return np.sqrt(np.abs(bx[:, 0] * by[:, 1] - bx[:, 1] * by[:, 0]))


def region_dist(H, shape):
    """Distance transforms of the valid regions of I1 (frame) and I2 (warped frame)."""
    h, w = shape
    m1 = np.zeros((h + 2, w + 2), np.uint8)
    m1[1:-1, 1:-1] = 1
    ones = np.ones((h, w), np.uint8)
    m2 = np.zeros((h + 2, w + 2), np.uint8)
    m2[1:-1, 1:-1] = cv2.warpPerspective(ones, H, (w, h), flags=cv2.INTER_NEAREST, borderValue=0)
    d1 = cv2.distanceTransform(m1, cv2.DIST_L2, 5)[1:-1, 1:-1]
    d2 = cv2.distanceTransform(m2, cv2.DIST_L2, 5)[1:-1, 1:-1]
    return d1, d2


def sample(d, pts):
    h, w = d.shape
    xi = np.round(pts[:, 0]).astype(np.int64)
    yi = np.round(pts[:, 1]).astype(np.int64)
    ok = (xi >= 0) & (xi < w) & (yi >= 0) & (yi < h)
    out = np.zeros(len(pts))
    out[ok] = d[yi[ok], xi[ok]]
    return out


# ----------------------------------------------------------------------------- features
def feats_v1(img):
    g = golden_frame(img, t=T, nms=True, desc_en=True, max_kp=(1 << 21) - 1, limit=1 << 30,
                     patch=31)
    k = np.asarray(g["kps"], np.int64).reshape(-1, 3)
    return {"p": k[:, :2].astype(np.float64), "s": np.ones(len(k)),
            "valid": np.asarray(g["valid"], bool), "desc": words_to_bytes(g["words"]),
            "level": np.zeros(len(k), np.int64)}


def feats_from_v2(f, level0_only=False):
    sel = (f["level"] == 0) if level0_only else np.ones(len(f["x"]), bool)
    return {"p": np.c_[f["x0"], f["y0"]][sel].astype(np.float64), "s": f["scale"][sel],
            "valid": f["valid"][sel], "desc": f["desc"][sel], "level": f["level"][sel]}


def feats_orb(img, nlevels, sf):
    orb = cv2.ORB_create(nfeatures=200000, scaleFactor=sf, nlevels=nlevels, edgeThreshold=31,
                         fastThreshold=T, patchSize=31)
    kps, des = orb.detectAndCompute(img, None)
    p = np.array([k.pt for k in kps], np.float64).reshape(-1, 2)
    lv = np.array([k.octave for k in kps], np.int64)
    if des is None:
        des = np.zeros((0, 32), np.uint8)
    return {"p": p, "s": sf ** lv.astype(np.float64), "valid": np.ones(len(p), bool),
            "desc": des, "level": lv}


# ----------------------------------------------------------------------------- metrics
def corr_pairs(q, sq, p2, s2, eps):
    """Return (i, j) arrays of corresponding pairs (criterion in the module docstring)."""
    if len(q) == 0 or len(p2) == 0:
        return np.zeros(0, np.int64), np.zeros(0, np.int64)
    r = eps * max(sq.max(), s2.max())
    sm = cKDTree(q).sparse_distance_matrix(cKDTree(p2), r, output_type="ndarray")
    i, j, d = sm["i"].astype(np.int64), sm["j"].astype(np.int64), sm["v"]
    ok = (d <= eps * np.maximum(sq[i], s2[j])) & (np.abs(np.log2(s2[j] / sq[i])) <= 1.0)
    return i[ok], j[ok]


def pair_ok(q, sq, p2, s2, i, j, eps):
    d = np.hypot(*(q[i] - p2[j]).T)
    return (d <= eps * np.maximum(sq[i], s2[j])) & (np.abs(np.log2(s2[j] / sq[i])) <= 1.0)


def evaluate(f1, f2, H, d1, d2):
    Hi = np.linalg.inv(H)
    p1, s1, p2, s2 = f1["p"], f1["s"], f2["p"], f2["s"]
    q = project(H, p1)
    sq = s1 * local_scale(H, p1)
    s2b = s2 * local_scale(Hi, p2)            # scale of kp2 seen in I1
    vis1 = (sample(d1, p1) >= MARGIN * s1) & (sample(d2, q) >= MARGIN * sq)
    vis2 = (sample(d2, p2) >= MARGIN * s2) & (sample(d1, project(Hi, p2)) >= MARGIN * s2b)
    # repeatability (detector): all visible keypoints
    i1, i2 = np.flatnonzero(vis1), np.flatnonzero(vis2)
    ii, _ = corr_pairs(q[i1], sq[i1], p2[i2], s2[i2], EPS_REP)
    rep_hits = int(len(np.unique(ii)))
    # matching: visible + descriptor-valid
    a1 = np.flatnonzero(vis1 & f1["valid"])
    a2 = np.flatnonzero(vis2 & f2["valid"])
    gi, _ = corr_pairs(q[a1], sq[a1], p2[a2], s2[a2], EPS_MATCH)
    gt = int(len(np.unique(gi)))
    nlev = 3
    res = {"kp1": int(len(p1)), "kp2": int(len(p2)), "vis1": int(vis1.sum()),
           "rep_hits": rep_hits, "desc1": int(len(a1)), "desc2": int(len(a2)), "gt": gt,
           "matches": 0, "correct": 0, "correct_by_level": [0] * nlev,
           "matches_by_level": [0] * nlev}
    if len(a1) >= 2 and len(a2) >= 2:
        bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=False)
        km = bf.knnMatch(np.ascontiguousarray(f1["desc"][a1]),
                         np.ascontiguousarray(f2["desc"][a2]), k=2)
        good = [m[0] for m in km if len(m) == 2 and m[0].distance < RATIO * m[1].distance]
        if good:
            qi = a1[np.array([m.queryIdx for m in good])]
            tj = a2[np.array([m.trainIdx for m in good])]
            ok = pair_ok(q, sq, p2, s2, qi, tj, EPS_MATCH)
            res["matches"], res["correct"] = len(good), int(ok.sum())
            lv = np.minimum(f1["level"][qi], nlev - 1)
            res["correct_by_level"] = [int((ok & (lv == L)).sum()) for L in range(nlev)]
            res["matches_by_level"] = [int((lv == L).sum()) for L in range(nlev)]
    return res


def agg(rows):
    keys = ("kp2", "vis1", "rep_hits", "desc1", "gt", "matches", "correct")
    t = {k: sum(r[k] for r in rows) for k in keys}
    n = max(len(rows), 1)
    cbl = np.sum([r["correct_by_level"] for r in rows], 0).tolist() if rows else [0, 0, 0]
    mbl = np.sum([r["matches_by_level"] for r in rows], 0).tolist() if rows else [0, 0, 0]
    return {"pairs": len(rows), "kp": t["kp2"] / n,
            "repeatability": t["rep_hits"] / max(t["vis1"], 1),
            "precision": t["correct"] / max(t["matches"], 1),
            "recall": t["correct"] / max(t["gt"], 1),
            "correct_per_pair": t["correct"] / n, "matches_per_pair": t["matches"] / n,
            "gt_per_pair": t["gt"] / n, "correct_by_level": cbl, "matches_by_level": mbl}


# ----------------------------------------------------------------------------- figures
def _style():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.size": 10, "axes.edgecolor": "#666666",
                         "axes.labelcolor": "#191919", "xtick.color": "#666666",
                         "ytick.color": "#666666", "text.color": "#191919",
                         "axes.spines.top": False, "axes.spines.right": False,
                         "font.family": "DejaVu Sans", "axes.grid": True,
                         "grid.color": "#e6e6e6", "grid.linewidth": 0.8})
    return plt


def _plot_sweep(plt, xs, data, xlabel, title, path, xticks=None, logx=False, src=""):
    fig, axes = plt.subplots(1, 2, figsize=(11, 4.2), constrained_layout=True)
    for ax, metric, lab in ((axes[0], "precision", "Matching precision"),
                            (axes[1], "recall", "Matching recall")):
        for m in ("v2", "v2_l0", "v1", "orb3", "orb8"):
            ax.plot(xs, [data[x][m][metric] for x in xs], LSTYLE[m], color=COLORS[m],
                    marker=MARKERS[m], ms=5, lw=2, label=SHORT[m], zorder=3 if m == "v2" else 2)
        ax.set_xlabel(xlabel)
        ax.set_ylabel(lab + " (fraction)")
        ax.set_ylim(0, 1.02)
        if logx:
            ax.set_xscale("log", base=2)
            ax.set_xticks(xs)
            ax.set_xticklabels([f"{x:g}" for x in xs])
            ax.minorticks_off()
        elif xticks is not None:
            ax.set_xticks(xticks)
        ax.set_title(lab, loc="left", fontsize=11)
    axes[1].legend(loc="upper left", bbox_to_anchor=(1.01, 1.0), frameon=False,
                   title="method")
    fig.suptitle(title + (f"  [v2 source: {src}]" if src else ""), x=0.01, ha="left",
                 fontsize=12)
    fig.savefig(path, dpi=130)
    plt.close(fig)


def make_gif(img, path, src, n=19):
    """Rotating + zooming sequence: frame k is matched against frame 0, v2 (top) vs v1 (bottom).
    Lines join correct matches (ratio test, GT within 3 px * 2**level)."""
    from PIL import Image
    h, w = img.shape
    frames = []
    f_ref = {"v2": feats_from_v2(get_features_v2_batch([img], T, True, 3, "golden")[0]),
             "v1": feats_v1(img)}
    for k in range(n):
        ang = 180.0 * k / (n - 1)
        sc = 1.0 + 0.6 * np.sin(np.pi * k / (n - 1))
        tr = {"kind": "affine", "M": _rot(ang, sc)}
        H, I2 = warp(img, tr)
        d1, d2 = region_dist(H, img.shape)
        rows = []
        for m in ("v2", "v1"):
            f2 = (feats_from_v2(get_features_v2_batch([I2], T, True, 3, "golden")[0])
                  if m == "v2" else feats_v1(I2))
            f1 = f_ref[m]
            canvas = cv2.cvtColor(np.hstack([img, I2]), cv2.COLOR_GRAY2BGR)
            canvas = (canvas * 0.75).astype(np.uint8)
            q = project(H, f1["p"])
            sq = f1["s"] * local_scale(H, f1["p"])
            a1, a2 = np.flatnonzero(f1["valid"]), np.flatnonzero(f2["valid"])
            nc = nm = 0
            if len(a1) > 1 and len(a2) > 1:
                km = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(f1["desc"][a1], f2["desc"][a2], k=2)
                good = [x[0] for x in km if len(x) == 2 and x[0].distance < RATIO * x[1].distance]
                if good:
                    qi = a1[[g.queryIdx for g in good]]
                    tj = a2[[g.trainIdx for g in good]]
                    ok = pair_ok(q, sq, f2["p"], f2["s"], qi, tj, EPS_MATCH)
                    nc, nm = int(ok.sum()), len(good)
                    rng = np.random.default_rng(0)
                    sel = rng.permutation(len(qi))[:120]
                    for t_ in sel:
                        a = tuple(np.round(f1["p"][qi[t_]]).astype(int))
                        b = tuple((np.round(f2["p"][tj[t_]]) + [w, 0]).astype(int))
                        col = (224, 125, 37) if ok[t_] else (48, 114, 244)   # BGR blue / orange
                        cv2.line(canvas, a, b, col, 1, cv2.LINE_AA)
            lab = "v2 (3 lvl, steered)" if m == "v2" else "v1 (single scale)"
            txt = f"{lab}: {nc}/{nm} correct  rot {ang:5.1f} deg  zoom {sc:.2f}"
            cv2.rectangle(canvas, (0, 0), (2 * w, 18), (25, 25, 25), -1)
            cv2.putText(canvas, txt, (4, 13), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (240, 240, 240), 1,
                        cv2.LINE_AA)
            rows.append(canvas)
        frm = np.vstack(rows)
        frames.append(Image.fromarray(cv2.cvtColor(frm, cv2.COLOR_BGR2RGB)).quantize(32))
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=220, loop=0,
                   optimize=True)


# ----------------------------------------------------------------------------- report
def render_md(meta, S):
    f3 = lambda v: f"{v:.3f}"  # noqa: E731
    ms = list(METHODS)
    L = ["# v2 evaluation: rotation, scale and perspective", "",
         f"v2 feature source: **{meta['v2_source']}** (v1 from `fbe_golden.golden_frame`, which the "
         f"v1 RTL matches bit-exactly). OpenCV {meta['cv2_version']}. {len(meta['images'])} bundled "
         f"images ({', '.join(meta['images'])}), longer side {meta['max_side']} px; "
         f"{meta['n_pairs']} image pairs; FAST threshold {T} for every method. "
         f"Runtime {meta['runtime_s']:.0f} s.", "",
         "Methods:", ""]
    L += [f"* **{SHORT[m]}**: {d}" for m, d in METHODS.items()]
    L += ["", "Protocol (details in the `scripts/eval_v2.py` docstring):", "",
          "* Ground truth: I2 = warp of I1 with a known H (rotation about the centre / isotropic "
          "scale about the centre with `cv2.warpAffine`; homographies with `cv2.warpPerspective`).",
          "* Keypoint scale s: 1 for single-scale methods, 2^level for v2 (level-l sample (x, y) is "
          "at level-0 (x*2^l, y*2^l), exact for pyrDown), scaleFactor^octave for ORB. Tolerances "
          f"are eps*max(s1*sigma_H, s2) in I2 pixels, with eps = {EPS_REP:g} px for repeatability "
          f"and {EPS_MATCH:g} px for matching, and the two scales must agree within one octave.",
          f"* Visibility: >= {MARGIN}*s px inside both valid regions (no warp-border corners).",
          f"* Matching: BFMatcher Hamming, knn k=2, ratio {RATIO}. Precision = correct / matches. "
          "Recall = correct / ground-truth correspondences (visible, descriptor-valid kp1 that have "
          "a corresponding descriptor-valid kp2). `#ok` = correct matches per image pair.", ""]
    # headline
    R, Sc = S["by_transform"], S["by_transform"]
    L += ["## Headline", "",
          "| condition | " + " | ".join(SHORT[m] for m in ms) + " |",
          "|---|" + "---:|" * len(ms)]
    for tn, lab in (("rot30", "rot 30 deg"), ("rot90", "rot 90 deg"), ("rot180", "rot 180 deg"),
                    ("scale0.5", "scale 0.5"), ("scale2", "scale 2.0"),
                    ("persp_tilt_rot30", "persp + rot 30")):
        for met, ml in (("precision", "precision"), ("recall", "recall"),
                        ("correct_per_pair", "#ok")):
            fmt = (lambda v: f"{v:.0f}") if met == "correct_per_pair" else f3
            L.append(f"| {lab} {ml} | " + " | ".join(fmt(R[tn][m][met]) for m in ms) + " |")
    L += ["", "## Rotation sweep (scale 1)", "",
          "Matching precision / recall per angle (15 deg steps).", "",
          "| angle | " + " | ".join(f"prec {SHORT[m]}" for m in ms) + " | "
          + " | ".join(f"rec {SHORT[m]}" for m in ms) + " |",
          "|---:|" + "---:|" * (2 * len(ms))]
    for a in ANGLES:
        d = R[f"rot{a}"]
        L.append(f"| {a} | " + " | ".join(f3(d[m]["precision"]) for m in ms) + " | "
                 + " | ".join(f3(d[m]["recall"]) for m in ms) + " |")
    allrot = S["by_group"]["rotation"]
    L.append("| **all** | " + " | ".join(f3(allrot[m]["precision"]) for m in ms) + " | "
             + " | ".join(f3(allrot[m]["recall"]) for m in ms) + " |")
    L += ["", "Selected angles, all metrics:", "",
          "| angle | method | kp/img | repeat. | precision | recall | #ok |",
          "|---:|---|---:|---:|---:|---:|---:|"]
    for a in (0, 15, 30, 45, 90, 180):
        for m in ms:
            s = R[f"rot{a}"][m]
            L.append(f"| {a} | {SHORT[m]} | {s['kp']:.0f} | {f3(s['repeatability'])} | "
                     f"{f3(s['precision'])} | {f3(s['recall'])} | {s['correct_per_pair']:.0f} |")
    L += ["", "## Scale sweep (rotation 0)", "",
          "| scale | method | kp/img | repeat. | precision | recall | #ok |",
          "|---:|---|---:|---:|---:|---:|---:|"]
    for sc in SCALES:
        for m in ms:
            s = Sc[f"scale{sc:g}"][m]
            L.append(f"| {sc:g} | {SHORT[m]} | {s['kp']:.0f} | {f3(s['repeatability'])} | "
                     f"{f3(s['precision'])} | {f3(s['recall'])} | {s['correct_per_pair']:.0f} |")
    L += ["", "## Perspective", "",
          "`persp_mild` = the v1 quality.md homography; `persp_tilt_x` = strong horizontal "
          "foreshortening (h31 = 9e-4); `persp_tilt_rot30` = vertical tilt (h32 = 7e-4) "
          "followed by a 30 deg rotation.", "",
          "| transform | method | kp/img | repeat. | precision | recall | #ok |",
          "|---|---|---:|---:|---:|---:|---:|"]
    for tn in PERSP:
        for m in ms:
            s = R[tn][m]
            L.append(f"| {tn} | {SHORT[m]} | {s['kp']:.0f} | {f3(s['repeatability'])} | "
                     f"{f3(s['precision'])} | {f3(s['recall'])} | {s['correct_per_pair']:.0f} |")
    L += ["", "## By group", "",
          "| group | method | kp/img | repeat. | precision | recall | #ok |",
          "|---|---|---:|---:|---:|---:|---:|"]
    for g, d in list(S["by_group"].items()) + [("**all**", S["overall"])]:
        for m in ms:
            s = d[m]
            L.append(f"| {g} | {SHORT[m]} | {s['kp']:.0f} | {f3(s['repeatability'])} | "
                     f"{f3(s['precision'])} | {f3(s['recall'])} | {s['correct_per_pair']:.0f} |")
    L += ["", "## Where v2's correct matches come from (query keypoint level)", "",
          "| transform | L0 | L1 | L2 | share from L1+L2 |", "|---|---:|---:|---:|---:|"]
    for tn in ("rot0", "rot30", "rot90", "scale0.5", "scale0.63", "scale1.59", "scale2",
               "persp_tilt_rot30"):
        c = R[tn]["v2"]["correct_by_level"]
        L.append(f"| {tn} | {c[0]} | {c[1]} | {c[2]} | "
                 f"{(c[1] + c[2]) / max(sum(c), 1):.2f} |")
    L += ["", "Figures: `docs/img/v2_rotation.png`, `docs/img/v2_scale.png`"
          + (", `docs/img/v2_tracking.gif` (camera rotating 0-180 deg while zooming 1 -> 1.6 -> 1; "
             "every frame matched to frame 0, v2 top / v1 bottom; blue = correct, orange = wrong, "
             "at most 120 matches drawn; golden features)" if meta.get("gif") else "") + ".", ""]
    L += ["## Reading the numbers", ""] + [f"* {x}" for x in meta["notes"]] + [""]
    return "\n".join(L)


def notes(S):
    R = S["by_transform"]
    g = S["by_group"]
    p = lambda t, m, k="precision": R[t][m][k]  # noqa: E731
    out = [
        f"**Rotation is fixed.** v1 (un-steered BRIEF) collapses beyond ~15 deg (precision "
        f"{p('rot30', 'v1'):.3f} at 30 deg, {p('rot90', 'v1'):.3f} at 90 deg); v2 keeps "
        f"{p('rot30', 'v2'):.3f} / {p('rot90', 'v2'):.3f} / {p('rot180', 'v2'):.3f} at 30 / 90 / "
        f"180 deg. Over the whole rotation sweep v2 precision is {g['rotation']['v2']['precision']:.3f} "
        f"vs {g['rotation']['v1']['precision']:.3f} for v1.",
        f"**Against cv2 ORB under rotation, v2 is on par in precision but lower in recall** "
        f"(sweep precision v2 {g['rotation']['v2']['precision']:.3f}, ORB 3x2 "
        f"{g['rotation']['orb3']['precision']:.3f}, ORB 8x1.2 {g['rotation']['orb8']['precision']:.3f}; "
        f"recall v2 {g['rotation']['v2']['recall']:.3f}, ORB 3x2 {g['rotation']['orb3']['recall']:.3f}, "
        f"ORB 8x1.2 {g['rotation']['orb8']['recall']:.3f}; ORB 8x1.2 also finds about twice as many "
        f"correct matches per pair, {g['rotation']['orb8']['correct_per_pair']:.0f} vs "
        f"{g['rotation']['v2']['correct_per_pair']:.0f}). The main identified cause is the 32 "
        "orientation bins: the pattern is steered by the bin centre (up to +-5.6 deg error) and "
        "keypoints whose angle lies near a bin edge flip bins between the two images, whereas ORB "
        "steers with the exact float angle. A side experiment (not part of this run; level 0 only, 4 "
        "images x 15/30/45/60 deg) that keeps the same integer moments and pairs but steers with "
        "the float atan2 angle raised recall from 0.685 to 0.740 (precision 0.965 -> 0.970). "
        "Further differences that were not isolated: ORB's 7x7 sigma-2 Gaussian vs our 5x5 binomial, "
        "different sampling pairs, and ORB's resize pyramid with per-level edgeThreshold 31.",
        f"**Steering costs something when there is no rotation.** At small scale changes and mild "
        f"perspective, un-steered v1 beats v2 (scale 0.79: precision {p('scale0.79', 'v1'):.3f} vs "
        f"{p('scale0.79', 'v2'):.3f}, recall {p('scale0.79', 'v1', 'recall'):.3f} vs "
        f"{p('scale0.79', 'v2', 'recall'):.3f}; scale 1.26: {p('scale1.26', 'v1'):.3f} vs "
        f"{p('scale1.26', 'v2'):.3f}; persp_mild recall {p('persp_mild', 'v1', 'recall'):.3f} vs "
        f"{p('persp_mild', 'v2', 'recall'):.3f}). The orientation estimate is noisy under resampling, "
        "and a wrong bin rotates the whole pattern. This is the usual invariance vs. "
        "distinctiveness trade-off (ORB 3x2 shows the same drop). An upright mode (bin forced to 0) "
        "would keep v1's behaviour for applications without in-plane rotation.",
        f"**Multiples of 90 deg:** 180 deg about ((w-1)/2, (h-1)/2) is an exact pixel permutation, so "
        f"level 0 is exactly equivariant (v2 L0-only recall {p('rot180', 'v2_l0', 'recall'):.3f}; 180 "
        f"deg is exactly 16 bins). 90 deg is a permutation only for images where w-h is even "
        f"(v2 L0-only recall {p('rot90', 'v2_l0', 'recall'):.3f} over all images). Full v2 recall is "
        f"lower ({p('rot180', 'v2', 'recall'):.3f} at 180 deg) because pyrDown keeps the even "
        "pixels: on an even-sized image the 180 deg flip maps even columns onto odd ones, so levels "
        "1-2 of I2 are sampled half a level-1 pixel off and their keypoints move. The dyadic "
        "pyramid is not exactly rotation-equivariant (a property of pyrDown's even-sample "
        "decimation, not of the integer arithmetic).",
        f"**Scale:** at whole octaves the pyramid does what it is meant to do (scale 0.5 precision v2 "
        f"{p('scale0.5', 'v2'):.3f} vs v2 L0-only {p('scale0.5', 'v2_l0'):.3f} and v1 "
        f"{p('scale0.5', 'v1'):.3f}; scale 2.0: {p('scale2', 'v2'):.3f} vs {p('scale2', 'v2_l0'):.3f} / "
        f"{p('scale2', 'v1'):.3f}; recall at 2.0 v2 {p('scale2', 'v2', 'recall'):.3f} vs ORB 8x1.2 "
        f"{p('scale2', 'orb8', 'recall'):.3f}). Between octaves it does not: ORB 8x1.2 is far better "
        f"at 0.63 ({p('scale0.63', 'orb8'):.3f} vs v2 {p('scale0.63', 'v2'):.3f}) and 1.59 "
        f"({p('scale1.59', 'orb8'):.3f} vs {p('scale1.59', 'v2'):.3f}). A factor-2 pyramid only matches "
        "well when the scale change is close to a power of two; a x1.2 pyramid always has a level "
        "within about 10 %. ORB 3x2 has the same holes, which confirms that the cause is the level "
        "spacing, not the implementation. A finer ratio would need non-dyadic resampling and more "
        "engine instances in hardware.",
        "**Keypoint budget:** v2 keeps every FAST/NMS corner (no Harris ranking, no nfeatures cap). "
        "ORB here also keeps essentially all corners (nfeatures = 200000), but its edgeThreshold of "
        "31 px per level removes more border keypoints. Repeatability rises with keypoint density, "
        "so compare `kp/img` when reading it. In v2, keypoints of the same corner on several levels "
        "also compete in the ratio test, which is why full v2 recall is slightly below L0-only "
        "under pure rotation while it finds more correct matches in total.",
        "**Integer arithmetic is not the bottleneck:** the integer orientation agrees with exact "
        "floor(atan2) bins on 299 998 of 300 000 random moment pairs (the 2 differences lie within "
        "4e-6 bin of a bin edge, where the Q16 tan constants decide) and with cv2.ORB angles on 99.97 % of "
        "keypoints (100 % within +-1 bin) "
        "(`build/reports/golden_v2.json`). The losses above come from the choice of 32 bins and a "
        "3-level dyadic pyramid, not from fixed-point error.",
    ]
    return out


# ----------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", default="golden", choices=["golden", "rtl", "auto"])
    ap.add_argument("--max-side", type=int, default=480)
    ap.add_argument("--images", type=int, default=len(BASE_NAMES))
    ap.add_argument("--gif", action=argparse.BooleanOptionalAction, default=True)
    ap.add_argument("--out", default=os.path.join(ROOT, "build", "reports", "eval_v2"))
    ap.add_argument("--img-dir", default=os.path.join(ROOT, "docs", "img"))
    a = ap.parse_args()
    t0 = time.time()
    cv2.setNumThreads(2)
    src = resolve_source_v2(a.source, verbose=True)
    bases = base_images()
    imgs = []
    for n in BASE_NAMES[:a.images]:
        im = bases[n]
        s = a.max_side / max(im.shape)
        if s < 1:
            im = cv2.resize(im, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        imgs.append((n, np.ascontiguousarray(im)))
    TR = transforms()

    # all frames: base images then warps (one RTL batch for v2 when source = rtl)
    pairs = []
    for bi, (_, im) in enumerate(imgs):
        for tr in TR:
            H, I2 = warp(im, tr)
            pairs.append((bi, tr, H, I2))
    frames = [im for _, im in imgs] + [p[3] for p in pairs]
    tp = time.time()
    v2f = get_features_v2_batch(frames, T, True, 3, a.source)
    src_used = sorted(set(f["source"] for f in v2f))
    print(f"[eval_v2] v2 features ({', '.join(src_used)}): {len(frames)} frames "
          f"in {time.time() - tp:.1f}s")
    tp = time.time()
    F = {"v2": [feats_from_v2(f) for f in v2f], "v2_l0": [feats_from_v2(f, True) for f in v2f],
         "v1": [feats_v1(f) for f in frames],
         "orb8": [feats_orb(f, 8, 1.2) for f in frames],
         "orb3": [feats_orb(f, 3, 2.0) for f in frames]}
    print(f"[eval_v2] other features in {time.time() - tp:.1f}s")
    nb = len(imgs)
    rows = []
    tp = time.time()
    for pi, (bi, tr, H, I2) in enumerate(pairs):
        d1, d2 = region_dist(H, I2.shape)
        for m in METHODS:
            r = evaluate(F[m][bi], F[m][nb + pi], H, d1, d2)
            rows.append(dict(image=imgs[bi][0], transform=tr["name"], group=tr["group"],
                             method=m, **r))
    print(f"[eval_v2] metrics for {len(pairs)} pairs in {time.time() - tp:.1f}s")

    S = {"by_transform": {}, "by_group": {}, "overall": {}}
    for tr in TR:
        S["by_transform"][tr["name"]] = {
            "group": tr["group"], "angle": tr["angle"], "scale": tr["scale"],
            **{m: agg([r for r in rows if r["transform"] == tr["name"] and r["method"] == m])
               for m in METHODS}}
    for g in dict.fromkeys(t["group"] for t in TR):
        S["by_group"][g] = {m: agg([r for r in rows if r["group"] == g and r["method"] == m])
                            for m in METHODS}
    S["overall"] = {m: agg([r for r in rows if r["method"] == m]) for m in METHODS}

    os.makedirs(a.img_dir, exist_ok=True)
    plt = _style()
    srcl = src_used[0] if len(src_used) == 1 else "+".join(src_used)
    _plot_sweep(plt, ANGLES, {x: S["by_transform"][f"rot{x}"] for x in ANGLES},
                "In-plane rotation (deg)",
                f"Matching vs rotation ({len(imgs)} images, scale 1, ratio test {RATIO}, "
                f"GT tol. {EPS_MATCH:g} px x 2^level)",
                os.path.join(a.img_dir, "v2_rotation.png"), xticks=list(range(0, 361, 45)),
                src=srcl)
    _plot_sweep(plt, SCALES, {x: S["by_transform"][f"scale{x:g}"] for x in SCALES},
                "Scale factor I2 / I1 (log2 axis)",
                f"Matching vs scale ({len(imgs)} images, rotation 0, ratio test {RATIO}, "
                f"GT tol. {EPS_MATCH:g} px x 2^level)",
                os.path.join(a.img_dir, "v2_scale.png"), logx=True, src=srcl)
    gif_ok = False
    if a.gif:
        tp = time.time()
        gp = os.path.join(a.img_dir, "v2_tracking.gif")
        cam = dict(imgs).get("camera", imgs[0][1])
        sm = cv2.resize(cam, None, fx=256 / max(cam.shape), fy=256 / max(cam.shape),
                        interpolation=cv2.INTER_AREA)
        make_gif(sm, gp, srcl)
        gif_ok = True
        print(f"[eval_v2] gif {os.path.getsize(gp) / 1e6:.2f} MB in {time.time() - tp:.1f}s")

    meta = {"v2_source": srcl, "v2_source_requested": a.source, "v1_source": "golden",
            "cv2_version": cv2.__version__, "threshold": T, "eps_rep_px": EPS_REP,
            "eps_match_px": EPS_MATCH, "ratio": RATIO, "margin_px": MARGIN,
            "max_side": a.max_side, "images": [n for n, _ in imgs],
            "image_sizes": {n: list(im.shape) for n, im in imgs},
            "n_pairs": len(pairs), "angles_deg": ANGLES, "scales": SCALES,
            "perspective": {k: v.tolist() for k, v in PERSP.items()}, "methods": METHODS,
            "rtl_footer_drops": dict(RTL_DROPS) if srcl == "rtl" else None,
            "gif": gif_ok, "notes": notes(S), "runtime_s": round(time.time() - t0, 1)}
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    json.dump({"meta": meta, "summary": S, "pairs": rows}, open(a.out + ".json", "w"), indent=1)
    md = render_md(meta, S)
    open(a.out + ".md", "w").write(md)
    print(md)
    print(f"[eval_v2] wrote {a.out}.json / .md ({meta['runtime_s']} s)")


if __name__ == "__main__":
    main()
