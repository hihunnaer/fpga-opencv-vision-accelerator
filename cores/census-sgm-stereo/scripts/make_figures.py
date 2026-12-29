"""Figures for the README / docs.

Usage (from the repo root):
    python scripts/make_figures.py --rtl-dir build/rtl_out
    python scripts/make_figures.py --golden-only      # golden stands in for the RTL

Writes
    docs/img/hero.png        rows: identical cameras / right camera gamma 0.5;
                             columns: left | right camera | GT | RTL | SGBM | bad-2 maps
    docs/img/error_maps.png  bad-2 error maps of every method, identical cameras
    docs/img/pointcloud.gif  rotating point cloud from the RTL disparity (+median)
    docs/img/pareto.png      Fmax vs bad-2 from reports/pareto.csv (skipped if missing)
"""
import argparse
import csv
import os
import sys

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
for _p in (_HERE, _ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import matplotlib  # noqa: E402
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import Patch  # noqa: E402

import datagen  # noqa: E402
import eval_quality as eq  # noqa: E402

DMAX_SHOW = 63
CMAP = plt.get_cmap("viridis").copy()
CMAP.set_bad("black")
INK = "#222222"
MUTED = "#666666"
# error-map categories (RGB)
C_OUT = (1.0, 1.0, 1.0)        # no GT / x < 64: not scored
C_OK = (0.80, 0.80, 0.80)      # |d - gt| <= 2
C_BAD = (0.84, 0.19, 0.15)     # |d - gt| > 2
C_INV = (0.0, 0.0, 0.0)        # marked invalid (counted bad)

# Approximate calibration from the skimage.data.stereo_motorcycle docstring
# (valid for the bundled 741x500 quarter-resolution images).
F_PX, CX, CY, DOFFS, BASELINE_MM = 994.978, 311.193, 254.877, 31.086, 193.001


def load_rtl(rtl_dir, golden_only, names):
    scns = eq.scenarios()
    out = {}
    for n in names:
        if golden_only:
            out[n] = eq.golden_reference(scns[n])
        else:
            p = os.path.join(rtl_dir, f"{n}.npy")
            if not os.path.exists(p):
                sys.exit(f"missing RTL output {p} (use --golden-only before the RTL exists)")
            out[n] = np.load(p)
    return out, scns


def disp_img(d):
    f = eq.to_float(d)
    return np.ma.masked_invalid(f)


def error_rgb(d, gt, mask):
    f = eq.to_float(d)
    img = np.empty(gt.shape + (3,))
    img[:] = C_OUT
    inv = mask & ~np.isfinite(f)
    err = np.abs(np.nan_to_num(f) - np.nan_to_num(gt, posinf=0, neginf=0))
    img[mask & np.isfinite(f) & (err <= 2)] = C_OK
    img[mask & np.isfinite(f) & (err > 2)] = C_BAD
    img[inv] = C_INV
    return img


def _off(ax):
    ax.set_xticks([])
    ax.set_yticks([])
    for s in ax.spines.values():
        s.set_visible(False)


def _legend(fig, y=0.0):
    handles = [Patch(color=C_OK, label="|d - GT| <= 2"), Patch(color=C_BAD, label="|d - GT| > 2"),
               Patch(color=C_INV, label="invalid (counted bad)"),
               Patch(facecolor=C_OUT, edgecolor="#bbbbbb", label="not scored (no GT or x < 64)")]
    fig.legend(handles=handles, loc="lower center", ncol=4, frameon=False, fontsize=10,
               bbox_to_anchor=(0.5, y))


def hero(rtl, scns, out_path):
    gl, gr, gt, rgb_l, rgb_r = eq._motorcycle()
    mask = eq.moto_mask(gt)
    rows = [("Identical cameras", "motorcycle", gr, rgb_r),
            ("Right camera gamma 0.5", "motorcycle_gamma", scns["motorcycle_gamma"][1], None)]
    # manual grid: 7 equal panels per row, aspect of the 741x500 images
    pw, gap, ml, top_h, title_h, bot_h = 3.0, 0.12, 0.45, 0.55, 0.32, 1.0
    ph = pw * gt.shape[0] / gt.shape[1]
    fw = ml + 7 * pw + 6 * gap + 0.15
    fh = top_h + 2 * (title_h + ph) + 0.1 + bot_h
    fig = plt.figure(figsize=(fw, fh))
    axes = np.empty((2, 7), dtype=object)
    for r in range(2):
        y = fh - top_h - (r + 1) * (title_h + ph) - (0.1 if r else 0.0)
        for c in range(7):
            x = ml + c * (pw + gap)
            axes[r, c] = fig.add_axes([x / fw, y / fh, pw / fw, ph / fh])
    im = None
    for r, (rtitle, name, right, right_rgb) in enumerate(rows):
        d_rtl = rtl[name]
        d_sg = eq.opencv_sgbm(gl, right)
        m_rtl = eq.metrics(d_rtl, gt, mask)["bad2"]
        m_sg = eq.metrics(d_sg, gt, mask)
        ax = axes[r]
        ax[0].imshow(rgb_l)
        ax[0].set_title("Left image", fontsize=11, color=INK)
        ax[1].imshow(right, cmap="gray", vmin=0, vmax=255)
        ax[1].set_title("Right camera (gray, " + ("as captured)" if r == 0 else "gamma 0.5)"),
                        fontsize=11, color=INK)
        ax[2].imshow(disp_img(gt), cmap=CMAP, vmin=0, vmax=DMAX_SHOW)
        ax[2].set_title("Ground truth", fontsize=11, color=INK)
        im = ax[3].imshow(disp_img(d_rtl), cmap=CMAP, vmin=0, vmax=DMAX_SHOW)
        ax[3].set_title(f"RTL census-SGM: bad-2 {m_rtl:.1f}%", fontsize=11, color=INK,
                        fontweight="bold")
        ax[4].imshow(disp_img(d_sg), cmap=CMAP, vmin=0, vmax=DMAX_SHOW)
        ax[4].set_title(f"OpenCV SGBM: bad-2 {m_sg['bad2']:.1f}%", fontsize=11, color=INK)
        ax[5].imshow(error_rgb(d_rtl, gt, mask))
        ax[5].set_title(f"RTL errors ({m_rtl:.1f}%)", fontsize=11, color=INK)
        ax[6].imshow(error_rgb(d_sg, gt, mask))
        ax[6].set_title(f"SGBM errors ({m_sg['bad2']:.1f}%, {m_sg['invalid_pct']:.1f}% invalid)",
                        fontsize=11, color=INK)
        for a in ax:
            _off(a)
        ax[0].set_ylabel(rtitle, fontsize=13, color=INK)
    cax = fig.add_axes([(ml + 2 * (pw + gap) + 0.3) / fw, 0.62 / fh,
                        (3 * pw + 2 * gap - 0.6) / fw, 0.14 / fh])
    cb = fig.colorbar(im, cax=cax, orientation="horizontal")
    cb.set_label("disparity (px); black = invalid / no GT", fontsize=10, color=MUTED)
    cb.outline.set_visible(False)
    cb.ax.tick_params(colors=MUTED, labelsize=9)
    handles = [Patch(color=C_OK, label="<= 2 px"), Patch(color=C_BAD, label="> 2 px"),
               Patch(color=C_INV, label="invalid"),
               Patch(facecolor=C_OUT, edgecolor="#bbbbbb", label="not scored")]
    fig.legend(handles=handles, loc="center",
               bbox_to_anchor=((ml + 5 * (pw + gap) + pw) / fw, 0.69 / fh), ncol=4,
               frameon=False, fontsize=10, handlelength=1.4, columnspacing=1.2)
    fig.suptitle("Census 5x5 + SGM (D=64, P1=4, P2=24, 4 paths) on Middlebury Motorcycle; "
                 "bad-2 on finite GT & x >= 64, invalid counted bad", fontsize=14, color=INK,
                 y=1 - 0.12 / fh, va="top")
    fig.savefig(out_path, dpi=80, facecolor="white")
    plt.close(fig)


def error_maps(rtl, out_path):
    gl, gr, gt, _, _ = eq._motorcycle()
    mask = eq.moto_mask(gt)
    outs, _ = eq.all_methods(gl, gr, rtl=rtl["motorcycle"], rtl_med=rtl["motorcycle_med"])
    fig, axes = plt.subplots(2, 4, figsize=(20, 7.4), layout="constrained")
    axes = axes.ravel()
    axes[0].imshow(disp_img(gt), cmap=CMAP, vmin=0, vmax=DMAX_SHOW)
    axes[0].set_title("Ground truth disparity", fontsize=11, color=INK)
    for ax, (k, d) in zip(axes[1:], outs.items()):
        m = eq.metrics(d, gt, mask)
        ax.imshow(error_rgb(d, gt, mask))
        extra = f", {m['invalid_pct']:.1f}% invalid" if m["invalid_pct"] > 0 else ""
        ax.set_title(f"{eq.METHODS[k]}\nbad-2 {m['bad2']:.2f}%{extra}", fontsize=11, color=INK)
    for a in axes:
        _off(a)
    _legend(fig, y=-0.04)
    fig.suptitle("bad-2 error maps, identical cameras (mask: finite GT & x >= 64)",
                 fontsize=13, color=INK)
    fig.savefig(out_path, dpi=70, facecolor="white", bbox_inches="tight")
    plt.close(fig)


def pointcloud_gif(d_rtl, rgb, out_path, frames=36, size=(480, 360), step=2):
    from PIL import Image, ImageDraw, ImageFont
    import imageio.v2 as imageio
    h, w = d_rtl.shape
    ys, xs = np.mgrid[0:h:step, 0:w:step]
    d = d_rtl[::step, ::step].astype(np.float64)
    valid = (d_rtl[::step, ::step] != 0xFF) & (xs >= eq.D)
    xs, ys, d = xs[valid].astype(np.float64), ys[valid].astype(np.float64), d[valid]
    col = rgb[::step, ::step][valid]
    Z = F_PX * BASELINE_MM / (d + DOFFS)
    X = (xs - CX) * Z / F_PX
    Y = (ys - CY) * Z / F_PX
    keep = Z < np.percentile(Z, 99.5)
    X, Y, Z, col = X[keep], Y[keep], Z[keep], col[keep]
    P = np.stack([X, Y, Z], 1)
    c = np.array([np.median(X), np.median(Y), np.median(Z)])
    P = P - c
    W, H = size
    dist = 2.6 * np.ptp(P[:, 0])
    fpx = 0.9 * W * dist / np.ptp(P[:, 0])
    try:
        font = ImageFont.load_default(size=13)
    except TypeError:
        font = ImageFont.load_default()
    imgs = []
    for k in range(frames):
        yaw = np.deg2rad(35.0 * np.sin(2 * np.pi * k / frames))
        pitch = np.deg2rad(-12.0)
        cy_, sy_ = np.cos(yaw), np.sin(yaw)
        cp, sp = np.cos(pitch), np.sin(pitch)
        Ry = np.array([[cy_, 0, sy_], [0, 1, 0], [-sy_, 0, cy_]])
        Rx = np.array([[1, 0, 0], [0, cp, -sp], [0, sp, cp]])
        Q = P @ (Rx @ Ry).T
        z = Q[:, 2] + dist
        u = np.round(fpx * Q[:, 0] / z + W / 2).astype(np.int64)
        v = np.round(fpx * Q[:, 1] / z + H / 2 + 10).astype(np.int64)
        canvas = np.full((H, W, 3), 18, np.uint8)
        # 2x2 splats with a z-buffer (nearest point per pixel wins)
        uu = np.concatenate([u, u + 1, u, u + 1])
        vv = np.concatenate([v, v, v + 1, v + 1])
        zz = np.tile(z, 4)
        cc = np.tile(col, (4, 1))
        ok = (uu >= 0) & (uu < W) & (vv >= 0) & (vv < H)
        uu, vv, zz, cc = uu[ok], vv[ok], zz[ok], cc[ok]
        idx = vv * W + uu
        order = np.lexsort((zz, idx))
        idx_s = idx[order]
        first = np.ones(len(idx_s), bool)
        first[1:] = idx_s[1:] != idx_s[:-1]
        sel = order[first]
        canvas.reshape(-1, 3)[idx[sel]] = cc[sel]
        im = Image.fromarray(canvas)
        dr = ImageDraw.Draw(im)
        dr.text((8, 6), "RTL census-SGM depth, Motorcycle (approximate calibration)",
                fill=(235, 235, 235), font=font)
        dr.text((8, 23), "Z = f*B/(d + doffs), f=994.978 px, B=193.001 mm, doffs=31.086 px",
                fill=(170, 170, 170), font=font)
        imgs.append(np.asarray(im))
    imageio.mimsave(out_path, imgs, duration=0.08, loop=0)
    return len(X), os.path.getsize(out_path)


def pareto(csv_path, out_path):
    if not os.path.exists(csv_path):
        print(f"pareto: {csv_path} not found, skipping docs/img/pareto.png")
        return False
    with open(csv_path) as f:
        rows = list(csv.DictReader(f))
    if not rows:
        print(f"pareto: {csv_path} is empty, skipping")
        return False
    omitted = [r for r in rows if float(r["bad2"]) > 30]          # e.g. D=32 cannot represent this scene
    rows = [r for r in rows if float(r["bad2"]) <= 30 and r.get("fmax_mhz") not in (None, "", "None")]
    use_rate = all(r.get("mpix_s") not in (None, "", "None") for r in rows)
    yv = np.array([float(r["mpix_s"] if use_rate else r["fmax_mhz"]) for r in rows])
    bad2 = np.array([float(r["bad2"]) for r in rows])
    fig, ax = plt.subplots(figsize=(7.5, 5), layout="constrained")
    ax.scatter(bad2, yv, s=64, color="#2a6fdb", edgecolor="white", linewidth=2, zorder=3)
    for r, x, y in zip(rows, bad2, yv):
        ax.annotate(f"{r['config']} (II={r.get('ii', 1)})\n{int(float(r['lut4']))} LUT4, {float(r['fmax_mhz']):.1f} MHz",
                    (x, y), xytext=(7, 4), textcoords="offset points", fontsize=9, color=INK)
    ax.set_xlabel("bad-2 on Motorcycle (%), lower is better", color=INK)
    ax.set_ylabel("pixel rate (Mpixel/s) = Fmax / II, higher is better" if use_rate else "Fmax (MHz)", color=INK)
    note = ("; omitted: " + ", ".join(f"{r['config']} (bad-2 {float(r['bad2']):.1f} %)" for r in omitted)) if omitted else ""
    ax.set_title("Configuration trade-off: quality vs. throughput" + note, color=INK, loc="left", fontsize=10)
    ax.margins(x=0.18, y=0.12)
    ax.grid(True, color="#e6e6e6", linewidth=0.8, zorder=0)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color("#bbbbbb")
    ax.tick_params(colors=MUTED)
    fig.savefig(out_path, dpi=110, facecolor="white")
    plt.close(fig)
    return True


def main():
    ap = argparse.ArgumentParser(description="Render README figures.")
    ap.add_argument("--rtl-dir", default="build/rtl_out")
    ap.add_argument("--golden-only", action="store_true")
    ap.add_argument("--out", default=os.path.join(_ROOT, "docs", "img"))
    ap.add_argument("--pareto-csv", default=os.path.join(_ROOT, "reports", "pareto.csv"))
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    rtl, scns = load_rtl(a.rtl_dir, a.golden_only,
                         ["motorcycle", "motorcycle_med", "motorcycle_gamma"])
    hero(rtl, scns, os.path.join(a.out, "hero.png"))
    print("wrote", os.path.join(a.out, "hero.png"))
    error_maps(rtl, os.path.join(a.out, "error_maps.png"))
    print("wrote", os.path.join(a.out, "error_maps.png"))
    _, _, _, rgb_l, _ = eq._motorcycle()
    n, sz = pointcloud_gif(rtl["motorcycle_med"], rgb_l, os.path.join(a.out, "pointcloud.gif"))
    print(f"wrote {os.path.join(a.out, 'pointcloud.gif')} ({n} points, {sz / 1e6:.2f} MB)")
    if pareto(a.pareto_csv, os.path.join(a.out, "pareto.png")):
        print("wrote", os.path.join(a.out, "pareto.png"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
