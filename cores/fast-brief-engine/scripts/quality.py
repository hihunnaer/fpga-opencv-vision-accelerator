#!/usr/bin/env python3
"""Detector repeatability + descriptor matching precision under synthetic homographies.

Compares this engine (FAST-9/16 t=20 + 3x3 NMS + BRIEF-256, PATCH 25 and 31; features from
the RTL simulation or the bit-exact golden model, see scripts/features.py) with OpenCV ORB
(oriented FAST + rotated BRIEF): the default 8-level pyramid and a single-level variant.

Protocol
  * base images: bundled scikit-image / sklearn images, grayscale, resized so the longer
    side is --max-side px (no downloads).
  * each base image I1 is warped with an exactly known homography H (cv2.warpPerspective,
    INTER_LINEAR, same canvas size) -> I2.  Photometric transforms use H = identity.
  * visibility: a point counts only if it lies >= MARGIN px inside the valid region of both
    images (valid region of I2 = warped all-ones mask, eroded), which removes the artificial
    corners created by the black warp border.
  * repeatability = #(visible kp1 whose H-projection has a kp2 within EPS_REP=2 px)
                    / #(visible kp1)
  * matching: descriptors of visible keypoints (engine: desc_valid only); two matchers
      - BFMatcher(NORM_HAMMING, crossCheck=True)
      - knnMatch(k=2) + ratio test d1 < 0.8 * d2
    a match is correct iff ||H*p1 - p2|| <= EPS_MATCH=3 px.
    precision = correct / matches; '#correct' is reported as well.
Results are averaged (micro: sums over pairs) per transform and per transform group.
Outputs build/reports/quality.json and build/reports/quality.md.
"""
import argparse
import json
import os
import sys
import time

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "model"))
from features import get_features_batch, resolve_source, RTL_DROPS  # noqa: E402
from datasets import base_images  # noqa: E402

BASE_NAMES = ["camera", "astronaut", "coffee", "chelsea", "rocket", "brick", "gravel",
              "coins", "china", "flower"]
EPS_REP = 2.0
EPS_MATCH = 3.0
MARGIN = 16
T = 20


def _centred(M, w, h):
    C = np.array([[1, 0, w / 2], [0, 1, h / 2], [0, 0, 1]], np.float64)
    Ci = np.array([[1, 0, -w / 2], [0, 1, -h / 2], [0, 0, 1]], np.float64)
    return C @ M @ Ci


def _rot(deg, s=1.0):
    a = np.deg2rad(deg)
    return np.array([[s * np.cos(a), -s * np.sin(a), 0], [s * np.sin(a), s * np.cos(a), 0],
                     [0, 0, 1]], np.float64)


# name, group, geometric matrix factory (centred), photometric op
TRANSFORMS = [
    ("rot5", "rotation", lambda w, h: _centred(_rot(5), w, h), None),
    ("rot15", "rotation", lambda w, h: _centred(_rot(15), w, h), None),
    ("rot30", "rotation", lambda w, h: _centred(_rot(30), w, h), None),
    ("scale0.7", "scale", lambda w, h: _centred(_rot(0, 0.7), w, h), None),
    ("scale1.3", "scale", lambda w, h: _centred(_rot(0, 1.3), w, h), None),
    ("persp", "perspective", lambda w, h: _centred(np.array(
        [[1.0, 0.05, 0], [-0.03, 0.95, 0], [3.5e-4, 2.5e-4, 1]], np.float64), w, h), None),
    ("bright", "photometric", None, "bright"),
    ("noise8", "photometric", None, "noise"),
]


def make_pair(img, tr, rng):
    name, group, hfun, photo = tr
    h, w = img.shape
    if hfun is None:
        H = np.eye(3)
        I2 = img.copy()
    else:
        H = hfun(w, h)
        I2 = cv2.warpPerspective(img, H, (w, h), flags=cv2.INTER_LINEAR,
                                 borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    if photo == "bright":      # gain 0.85, offset +40 (clipped)
        I2 = np.clip(I2.astype(np.float64) * 0.85 + 40.0, 0, 255).round().astype(np.uint8)
    elif photo == "noise":     # additive Gaussian, sigma = 8 grey levels
        I2 = np.clip(I2.astype(np.float64) + rng.normal(0, 8.0, I2.shape), 0, 255)
        I2 = I2.round().astype(np.uint8)
    return H, I2


def project(H, pts):
    pts = np.asarray(pts, np.float64).reshape(-1, 2)
    if len(pts) == 0:
        return pts
    p = np.c_[pts, np.ones(len(pts))] @ H.T
    return p[:, :2] / p[:, 2:3]


def inside(mask, pts):
    h, w = mask.shape
    xi = np.round(pts[:, 0]).astype(np.int64)
    yi = np.round(pts[:, 1]).astype(np.int64)
    ok = (xi >= 0) & (xi < w) & (yi >= 0) & (yi < h)
    out = np.zeros(len(pts), bool)
    out[ok] = mask[yi[ok], xi[ok]] > 0
    return out


def masks(shape, H):
    h, w = shape
    m1 = np.zeros((h, w), np.uint8)
    m1[MARGIN:h - MARGIN, MARGIN:w - MARGIN] = 1
    ones = np.ones((h, w), np.uint8)
    m2 = cv2.warpPerspective(ones, H, (w, h), flags=cv2.INTER_NEAREST, borderValue=0)
    k = np.ones((2 * MARGIN + 1, 2 * MARGIN + 1), np.uint8)
    m2 = cv2.erode(m2, k, borderType=cv2.BORDER_CONSTANT, borderValue=0)
    return m1, m2


def visible_sets(p1, p2, H, m1, m2):
    Hi = np.linalg.inv(H)
    v1 = inside(m1, p1) & inside(m2, project(H, p1))
    v2 = inside(m2, p2) & inside(m1, project(Hi, p2))
    return v1, v2


def repeat_count(p1, p2, H):
    if len(p1) == 0 or len(p2) == 0:
        return 0
    from scipy.spatial import cKDTree
    d, _ = cKDTree(p2).query(project(H, p1), k=1)
    return int((d <= EPS_REP).sum())


def match_stats(p1, d1, p2, d2, H):
    out = {}
    if len(d1) < 2 or len(d2) < 2:
        return {"cc_matches": 0, "cc_correct": 0, "ratio_matches": 0, "ratio_correct": 0}
    q = project(H, p1)
    bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
    ms = bf.match(d1, d2)
    corr = sum(np.hypot(*(q[m.queryIdx] - p2[m.trainIdx])) <= EPS_MATCH for m in ms)
    out["cc_matches"], out["cc_correct"] = len(ms), int(corr)
    bf2 = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=False)
    km = bf2.knnMatch(d1, d2, k=2)
    good = [m[0] for m in km if len(m) == 2 and m[0].distance < 0.8 * m[1].distance]
    corr = sum(np.hypot(*(q[m.queryIdx] - p2[m.trainIdx])) <= EPS_MATCH for m in good)
    out["ratio_matches"], out["ratio_correct"] = len(good), int(corr)
    return out


def orb_features(img, nlevels):
    orb = cv2.ORB_create(nfeatures=200000, scaleFactor=1.2, nlevels=nlevels,
                         edgeThreshold=31, fastThreshold=T, patchSize=31)
    kps, des = orb.detectAndCompute(img, None)
    pts = np.array([k.pt for k in kps], np.float64).reshape(-1, 2)
    if des is None:
        des = np.zeros((0, 32), np.uint8)
    return pts, des


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", default="auto", choices=["auto", "golden", "rtl"])
    ap.add_argument("--max-side", type=int, default=480)
    ap.add_argument("--images", type=int, default=len(BASE_NAMES))
    ap.add_argument("--out", default=os.path.join(ROOT, "build", "reports", "quality"))
    a = ap.parse_args()
    t0 = time.time()
    src = resolve_source(a.source)
    rng = np.random.default_rng(1234)
    bases = base_images()
    imgs = []
    for n in BASE_NAMES[:a.images]:
        im = bases[n]
        s = a.max_side / max(im.shape)
        if s < 1:
            im = cv2.resize(im, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        imgs.append((n, np.ascontiguousarray(im)))

    pairs = []          # (base_idx, transform, H, I2)
    for bi, (n, im) in enumerate(imgs):
        for tr in TRANSFORMS:
            H, I2 = make_pair(im, tr, rng)
            pairs.append((bi, tr, H, I2))

    # ---- feature extraction (engine: batched, so one RTL sim per PATCH) ----
    all_frames = [im for _, im in imgs] + [p[3] for p in pairs]
    feats = {}
    for patch in (25, 31):
        tp = time.time()
        fl = get_features_batch(all_frames, T, True, patch, src)
        print(f"[quality] engine PATCH={patch}: {len(fl)} frames in {time.time() - tp:.1f}s")
        feats[f"fbe_p{patch}"] = fl
    for nl, key in ((8, "orb8"), (1, "orb1")):
        feats[key] = [orb_features(f, nl) for f in all_frames]

    methods = {
        "fbe_p25": "this engine: FAST-9 t=20 + NMS + BRIEF-256 PATCH=25",
        "fbe_p31": "this engine: FAST-9 t=20 + NMS + BRIEF-256 PATCH=31",
        "orb8": "cv2 ORB, 8 levels x1.2, fastThreshold=20, nfeatures=200000",
        "orb1": "cv2 ORB, 1 level, fastThreshold=20, nfeatures=200000",
    }

    def unpack(key, idx):
        f = feats[key][idx]
        if key.startswith("fbe"):
            kps, desc, valid = f
            return kps[:, :2].astype(np.float64), desc, valid
        pts, des = f
        return pts, des, np.ones(len(pts), bool)

    nb = len(imgs)
    rows = []
    for pi, (bi, tr, H, I2) in enumerate(pairs):
        m1, m2 = masks(imgs[bi][1].shape, H)
        for key in methods:
            p1, d1, val1 = unpack(key, bi)
            p2, d2, val2 = unpack(key, nb + pi)
            v1, v2 = visible_sets(p1, p2, H, m1, m2)
            rep_n = repeat_count(p1[v1], p2[v2], H)
            s1, s2 = v1 & val1, v2 & val2
            ms = match_stats(p1[s1], d1[s1], p2[s2], d2[s2], H)
            rows.append(dict(image=imgs[bi][0], transform=tr[0], group=tr[1], method=key,
                             kp1=int(len(p1)), kp2=int(len(p2)), vis1=int(v1.sum()),
                             vis2=int(v2.sum()), rep_hits=rep_n,
                             desc1=int(s1.sum()), desc2=int(s2.sum()), **ms))

    def agg(sel):
        tot = {k: sum(r[k] for r in sel) for k in ("vis1", "rep_hits", "cc_matches",
                                                     "cc_correct", "ratio_matches",
                                                     "ratio_correct", "kp1", "desc1")}
        n = max(len(sel), 1)
        return {
            "pairs": len(sel),
            "mean_kp": tot["kp1"] / n,
            "repeatability": tot["rep_hits"] / max(tot["vis1"], 1),
            "cc_precision": tot["cc_correct"] / max(tot["cc_matches"], 1),
            "cc_correct_per_pair": tot["cc_correct"] / n,
            "ratio_precision": tot["ratio_correct"] / max(tot["ratio_matches"], 1),
            "ratio_correct_per_pair": tot["ratio_correct"] / n,
            "ratio_matches_per_pair": tot["ratio_matches"] / n,
        }

    summary = {"by_transform": {}, "by_group": {}, "overall": {}}
    for tr in TRANSFORMS:
        summary["by_transform"][tr[0]] = {"group": tr[1], **{m: agg([r for r in rows if r["transform"] == tr[0] and r["method"] == m]) for m in methods}}
    groups = list(dict.fromkeys(t[1] for t in TRANSFORMS))
    for g in groups:
        summary["by_group"][g] = {m: agg([r for r in rows if r["group"] == g and r["method"] == m]) for m in methods}
    summary["overall"] = {m: agg([r for r in rows if r["method"] == m]) for m in methods}

    meta = {"feature_source": src, "cv2_version": cv2.__version__, "threshold": T,
            "eps_rep_px": EPS_REP, "eps_match_px": EPS_MATCH, "margin_px": MARGIN,
            "max_side": a.max_side, "images": [n for n, _ in imgs],
            "image_sizes": {n: list(im.shape) for n, im in imgs},
            "transforms": [{"name": t[0], "group": t[1]} for t in TRANSFORMS],
            "methods": methods, "rtl_footer_drops": dict(RTL_DROPS) if src == "rtl" else None, "runtime_s": round(time.time() - t0, 1)}
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    json.dump({"meta": meta, "summary": summary, "pairs": rows},
              open(a.out + ".json", "w"), indent=1)
    md = render_md(meta, summary, methods)
    open(a.out + ".md", "w").write(md)
    print(md)
    print(f"[quality] wrote {a.out}.json / .md ({meta['runtime_s']} s)")


def render_md(meta, summary, methods):
    short = {"fbe_p25": "FBE P25", "fbe_p31": "FBE P31", "orb8": "ORB 8-lvl", "orb1": "ORB 1-lvl"}
    L = ["# Feature quality under synthetic homographies", "",
         f"Feature source for this engine: **{meta['feature_source']}** "
         f"(OpenCV {meta['cv2_version']}). {len(meta['images'])} bundled images "
         f"(longer side {meta['max_side']} px) x {len(meta['transforms'])} transforms. "
         f"FAST threshold {meta['threshold']} for all methods."
         + (f" RTL footers: {meta['rtl_footer_drops']['drop_fifo']} keypoints dropped by the 1024-entry KP FIFO limit, "
            f"{meta['rtl_footer_drops']['aborted']} aborted frames." if meta.get('rtl_footer_drops') else ""), "",
         f"* Repeatability: fraction of keypoints (visible in both images, >= {meta['margin_px']} px "
         f"inside the valid area) whose ground-truth projection has a detection within "
         f"{meta['eps_rep_px']:g} px. FBE P25 and P31 share the same detector, so their "
         "repeatability is identical.",
         f"* Precision: fraction of matches within {meta['eps_match_px']:g} px of ground truth. "
         "`cc` = BFMatcher Hamming crossCheck, `ratio` = knn k=2 + Lowe ratio 0.8. "
         "`#ok` = correct matches per image pair (ratio test).", "",
         "| group | transform | method | kp/img | repeat. | prec. cc | prec. ratio | #ok ratio |",
         "|---|---|---|---:|---:|---:|---:|---:|"]
    for tn, d in summary["by_transform"].items():
        for m in methods:
            s = d[m]
            L.append(f"| {d['group']} | {tn} | {short[m]} | {s['mean_kp']:.0f} | "
                     f"{s['repeatability']:.3f} | {s['cc_precision']:.3f} | "
                     f"{s['ratio_precision']:.3f} | {s['ratio_correct_per_pair']:.0f} |")
    L += ["", "## By transform group", "",
          "| group | method | repeat. | prec. cc | prec. ratio | #ok ratio |",
          "|---|---|---:|---:|---:|---:|"]
    for g, d in list(summary["by_group"].items()) + [("**all**", summary["overall"])]:
        for m in methods:
            s = d[m]
            L.append(f"| {g} | {short[m]} | {s['repeatability']:.3f} | {s['cc_precision']:.3f} | "
                     f"{s['ratio_precision']:.3f} | {s['ratio_correct_per_pair']:.0f} |")
    L += ["", "## Reading the numbers", "",
          "* BRIEF as implemented here is **not rotation-invariant** (fixed, un-steered sampling "
          "pattern, no orientation). Matching precision is expected to collapse as in-plane rotation "
          "grows (beyond roughly 10-15 deg), where ORB's steered BRIEF keeps working. This is a "
          "design trade-off (no atan2 / pattern rotation in hardware), not a bug.",
          "* The engine is also **single-scale** (no pyramid), so large scale changes hurt it "
          "relative to 8-level ORB; compare with the single-level ORB row for a like-for-like "
          "detector scale.",
          "* Repeatability depends on keypoint density (more keypoints -> more chance hits within "
          "2 px); `kp/img` is shown so densities can be compared. ORB ranks by Harris score but with "
          "nfeatures=200000 it keeps essentially every FAST corner at each level.",
          "* The engine's descriptor is computed on a 5x5 binomial-smoothed image, which helps under "
          "additive noise and is unaffected by a global brightness offset as long as FAST still fires.",
          ""]
    return "\n".join(L)


if __name__ == "__main__":
    main()
