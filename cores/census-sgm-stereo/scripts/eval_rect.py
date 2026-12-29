#!/usr/bin/env python3
"""v2.0 evaluation: raw camera pair -> RTL rectification -> RTL disparity, against known ground truth.

Inputs: build/rtl_out_rect/*.npy written by scripts/run_rect.py motorcycle.
Three columns (D=64, P1/P2 = 4/24, 4 paths, no median, invalid counted bad):
  unrectified        SGM on the raw pair. Two ways to score it, both reported:
                       (a) against the rectified-frame ground truth (what a user who skips rectification gets)
                       (b) against the true horizontal offset xL_raw - xR_raw of every scene point, in the raw
                           left frame
                       (c) as (b), after the best constant integer shift (dx, dy) of the right image, chosen
                           with the ground truth: removes the constant row offset and the offsets that fall
                           outside the 0..63 search range. The most favourable baseline without a warp.
  RTL rectified      stereo_top output
  original           the v1.x result on the original rectified pair
Masks: `main` = finite GT & x >= 64 (as in v1.x); `common` = main and every pixel's bilinear source (both
cameras) inside the raw image, i.e. without the border the cameras never saw.
Writes reports/rectify_quality.{json,md} and docs/img/rectify.png.
"""
import json
import os
import sys

import cv2
import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
from golden import rectify_ref as ref  # noqa: E402
from golden.sgm_ref import load_motorcycle, sgm  # noqa: E402
from scripts.raw_pair import raw_position  # noqa: E402
from scripts.rtl_hash import rtl_sha256  # noqa: E402

OUT = os.path.join(ROOT, "build", "rtl_out_rect")


def bad(d, gt, mask, t=2.0):
    d = np.where(d == 0xFF, np.nan, d.astype(np.float64))
    return round(100.0 * float(((~np.isfinite(d) | (np.abs(d - gt) > t)) & mask).sum()) / float(mask.sum()), 2)


def raw_left_gt(gt, cams):
    """True raw offsets xL - xR, y_L - y_R in the raw left frame (nearest splat, larger disparity wins)."""
    h, w = gt.shape
    ys, xs = np.nonzero(np.isfinite(gt))
    d = gt[ys, xs]
    o = np.argsort(d)
    ys, xs, d = ys[o], xs[o], d[o]
    pl = raw_position(cams[0], np.stack([xs, ys], -1).astype(np.float64))
    pr = raw_position(cams[1], np.stack([xs - d, ys], -1).astype(np.float64))
    u, v = np.rint(pl[:, 0]).astype(int), np.rint(pl[:, 1]).astype(int)
    ok = (u >= 0) & (u < w) & (v >= 0) & (v < h)
    off = np.full((h, w), np.nan)
    off[v[ok], u[ok]] = (pl - pr)[ok, 0]
    return off, (pl - pr)[:, 1]


def main():
    gl, gr, gt, _, _ = load_motorcycle()
    gt = np.where(np.isfinite(gt), gt, np.nan)
    h, w = gl.shape
    cams = ref.camera_pair(w, h)
    raw = [np.load(os.path.join(OUT, f"raw_{c}.npy")) for c in "lr"]
    rect = [np.load(os.path.join(OUT, f"rect_{c}.npy")) for c in "lr"]
    disp = np.load(os.path.join(OUT, "disp.npy"))
    disp_m = np.load(os.path.join(OUT, "disp_median.npy"))
    s = [ref.absolute(ref.decompress(ref.nodes_from_camera(c, w, h), h, w)) for c in cams]
    # end-to-end bit-exactness, re-checked here from the saved RTL maps
    gold = [cv2.remap(i, *ref.to_cv_maps(m), cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
            for i, m in zip(raw, s)]
    mm_rect = int(sum((a != b).sum() for a, b in zip(rect, gold)))
    mm_disp = int((disp != sgm(*gold)).sum() + (disp_m != sgm(*gold, median=True)).sum())

    base = sgm(gl, gr)
    base_m = sgm(gl, gr, median=True)
    unrect = sgm(*raw)
    unrect_m = sgm(*raw, median=True)
    xx = np.arange(w)[None, :].repeat(h, 0)
    main_mask = np.isfinite(gt) & (xx >= 64)
    seen = np.ones((h, w), bool)
    for m in s:
        ix, iy = m[..., 0] >> 5, m[..., 1] >> 5
        seen &= (ix >= 0) & (ix + 1 < w) & (iy >= 0) & (iy + 1 < h)
    common = main_mask & seen
    off, vert = raw_left_gt(gt, cams)
    raw_mask = np.isfinite(off) & (xx >= 64)
    res = dict(
        rtl_rect_vs_cv2_mismatch=mm_rect, rtl_disp_vs_golden_mismatch=mm_disp,
        mask_main_px=int(main_mask.sum()), mask_common_px=int(common.sum()),
        vertical_misalignment_raw_px=dict(mean_abs=round(float(np.abs(vert).mean()), 2), max_abs=round(float(np.abs(vert).max()), 2)),
        rectified_input_mean_abs_diff_px=[round(float(np.abs(a.astype(int) - b.astype(int))[seen].mean()), 2)
                                          for a, b in zip(rect, (gl, gr))],
        bad2=dict(
            unrectified=dict(main=bad(unrect, gt, main_mask), common=bad(unrect, gt, common),
                             raw_frame_true_offset=bad(unrect, off, raw_mask), main_median=bad(unrect_m, gt, main_mask)),
            rtl_rectified=dict(main=bad(disp, gt, main_mask), common=bad(disp, gt, common),
                               main_median=bad(disp_m, gt, main_mask), common_median=bad(disp_m, gt, common)),
            original=dict(main=bad(base, gt, main_mask), common=bad(base, gt, common),
                          main_median=bad(base_m, gt, main_mask), common_median=bad(base_m, gt, common))))
    b = res["bad2"]
    best = None
    for dy in range(6, 13, 1):
        for dx in (12, 18, 24):
            sh = cv2.warpAffine(raw[1], np.float32([[1, 0, dx], [0, 1, dy]]), (w, h), borderMode=cv2.BORDER_REPLICATE)
            v = bad(sgm(raw[0], sh), off - dx, raw_mask)
            if best is None or v < best["bad2"]:
                best = dict(bad2=v, dx=dx, dy=dy)
    b["unrectified"]["best_constant_shift"] = best["bad2"]
    res["best_constant_shift"] = best
    res["true_raw_offset_above_search_range_pct"] = round(100.0 * float((off[raw_mask] > 63).mean()), 1)
    res["rtl_sha256"] = rtl_sha256()
    # sensitivity: how much residual row misalignment SGM tolerates (original pair, right image shifted down)
    res["bad2_vs_vertical_shift_px"] = {
        str(v): bad(sgm(gl, cv2.warpAffine(gr, np.float32([[1, 0, 0], [0, 1, v]]), (w, h), flags=cv2.INTER_CUBIC,
                                           borderMode=cv2.BORDER_REPLICATE)), gt, main_mask) for v in (0.5, 1, 2, 4)}
    # self-check of the ground-truth projection used for (b): same positions as OpenCV's rectification map
    g = np.stack(np.meshgrid(np.arange(0, w, 37), np.arange(0, h, 41)), -1).reshape(-1, 2)
    res["projection_check_max_px"] = round(max(
        float(np.abs(raw_position(c, g.astype(np.float64)) * 32 - ref.from_cv_maps(*ref.cv_fixed_map(c, w, h))[g[:, 1], g[:, 0]]).max())
        for c in cams) / 32, 4)
    res["pass"] = bool(mm_rect == 0 and mm_disp == 0 and res["projection_check_max_px"] < 0.05)
    with open(os.path.join(ROOT, "reports", "rectify_quality.json"), "w") as f:
        json.dump(res, f, indent=1)
    md = ["# v2.0: raw pair -> rectification -> disparity (RTL output, Motorcycle, D=64, P1/P2 = 4/24)", "",
          f"RTL rectified pair vs cv2.remap: {mm_rect} mismatches. RTL disparity vs golden: {mm_disp} mismatches.",
          f"Vertical misalignment of the raw pair: mean {res['vertical_misalignment_raw_px']['mean_abs']} px, "
          f"max {res['vertical_misalignment_raw_px']['max_abs']} px.", "",
          "| bad-2 % (invalid = bad) | unrectified | RTL rectified | original rectified pair |", "|---|---:|---:|---:|",
          f"| main mask (GT known, x >= 64) | {b['unrectified']['main']} | {b['rtl_rectified']['main']} | {b['original']['main']} |",
          f"| common mask (source pixels inside both raw images) | {b['unrectified']['common']} | "
          f"{b['rtl_rectified']['common']} | {b['original']['common']} |",
          f"| main mask, 3x3 median | {b['unrectified']['main_median']} | {b['rtl_rectified']['main_median']} | {b['original']['main_median']} |",
          "", f"Fairer scores for the unrectified pair: against the true horizontal offset in the raw left frame "
          f"{b['unrectified']['raw_frame_true_offset']} % ({res['true_raw_offset_above_search_range_pct']} % of those offsets lie "
          f"above the 0..63 search range); after the best constant shift of the right image "
          f"(dx = {best['dx']}, dy = {best['dy']}, picked with the ground truth) **{b['unrectified']['best_constant_shift']} %**. "
          "That last number is what rotation and distortion alone cost.", "",
          "Sensitivity, original pair with the right image shifted down by v px, bad-2 on the main mask: "
          + ", ".join(f"{k} px -> {v} %" for k, v in res["bad2_vs_vertical_shift_px"].items()) + ".", "",
          "The raw pair is synthetic: the rectified Motorcycle pair is pushed through the inverse camera model with "
          "bicubic sampling, so the rectified input is resampled twice compared with the original "
          f"(mean |difference| {res['rectified_input_mean_abs_diff_px'][0]} / {res['rectified_input_mean_abs_diff_px'][1]} grey levels, left / right)."]
    with open(os.path.join(ROOT, "reports", "rectify_quality.md"), "w") as f:
        f.write("\n".join(md) + "\n")
    print("\n".join(md))
    figure(raw, rect, unrect, disp, base, gt, b)
    return 0 if res["pass"] else 1


def figure(raw, rect, unrect, disp, base, gt, b):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(2, 3, figsize=(15, 7.6), constrained_layout=True)

    def ana(a, l, r, title):
        a.imshow(np.stack([l, r, r], -1))
        for y in range(50, l.shape[0], 75):
            a.axhline(y, color="yellow", lw=0.5, alpha=0.7)
        a.set_title(title)
    ana(ax[0, 0], raw[0], raw[1], "raw input pair (red = left, cyan = right)")
    ana(ax[0, 1], rect[0], rect[1], "after RTL rectification")
    cm = plt.get_cmap("turbo").copy()
    cm.set_bad("black")
    ax[0, 2].imshow(np.ma.masked_invalid(gt), cmap=cm, vmin=0, vmax=63)
    ax[0, 2].set_title("ground-truth disparity")
    for a, d, t in ((ax[1, 0], unrect, f"SGM without rectification: bad-2 {b['unrectified']['main']} %"),
                    (ax[1, 1], disp, f"RTL rectification + SGM: bad-2 {b['rtl_rectified']['main']} %"),
                    (ax[1, 2], base, f"SGM on the original rectified pair: bad-2 {b['original']['main']} %")):
        im = a.imshow(np.ma.masked_equal(d, 255), cmap=cm, vmin=0, vmax=63)
        a.set_title(t)
    for a in ax.ravel():
        a.set_xticks([])
        a.set_yticks([])
    fig.colorbar(im, ax=ax[:, 2], shrink=0.8, label="disparity (px)")
    fig.savefig(os.path.join(ROOT, "docs", "img", "rectify.png"), dpi=110)
    plt.close(fig)


if __name__ == "__main__":
    sys.exit(main())
