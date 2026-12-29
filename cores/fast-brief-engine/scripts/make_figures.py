#!/usr/bin/env python3
"""Documentation figures (matplotlib, Agg backend).

  docs/img/parity.png        left: camera (t=20, NMS on) with this engine's keypoints overlaid on
                             cv2.FastFeatureDetector keypoints (zoomed crop); right: parity counts
                             read from build/reports/*.json (any report with a keypoint count and a
                             mismatch count).
  docs/img/architecture.svg  (+ .png) block diagram of the streaming pipeline.
"""
import argparse
import glob
import json
import os
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyBboxPatch, Rectangle  # noqa: E402
import numpy as np  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "model"))
from features import get_features, resolve_source  # noqa: E402
from fast_golden import cv2_detect  # noqa: E402

# reference categorical palette (light), slots 1-3; text in neutral inks
C_BLUE, C_ORANGE, C_AQUA = "#257de0", "#f47230", "#00b894"
INK, INK2, GRID = "#191919", "#666666", "#e6e6e6"

plt.rcParams.update({"font.size": 10, "axes.edgecolor": INK2, "axes.labelcolor": INK,
                     "xtick.color": INK2, "ytick.color": INK2, "text.color": INK,
                     "axes.spines.top": False, "axes.spines.right": False,
                     "font.family": "DejaVu Sans"})


def parity_reports():
    """Collect parity gate summaries from build/reports/*.json.

    Each row: dict(name, keypoints, frames, mism, mism_unit, result). Understands the tb gate
    format (frames / mismatching_frames / keypoints / result) and the golden-vs-cv2 format
    (combos / mismatch_combos / keypoints)."""
    rows = []
    for p in sorted(glob.glob(os.path.join(ROOT, "build", "reports", "*.json"))):
        name = os.path.splitext(os.path.basename(p))[0]
        if name in ("quality", "synth", "tracking", "knn_golden"):
            continue
        try:
            d = json.load(open(p))
        except Exception:
            continue
        if not isinstance(d, dict) or "keypoints" not in d:
            continue
        if "mismatching_frames" in d:
            r = dict(name=d.get("gate", name), keypoints=int(d["keypoints"]),
                     frames=int(d.get("frames", 0)), mism=int(d["mismatching_frames"]),
                     mism_unit="frames", result=d.get("result"))
        elif "mismatch_combos" in d:
            r = dict(name=name.replace("_", " "), keypoints=int(d["keypoints"]),
                     frames=int(d.get("combos", 0)), mism=int(d["mismatch_combos"]),
                     mism_unit="frame x setting combos", result="PASS" if d["mismatch_combos"] == 0 else "FAIL")
        else:
            continue
        rows.append(r)
    return rows


def fig_parity(out, source):
    import skimage.data as sd
    img = sd.camera()
    src = resolve_source(source)
    kps, _, _ = get_features(img, 20, True, 25, src)
    ref = cv2_detect(img, 20, True)
    same = (kps.shape == ref.shape) and np.array_equal(kps[:, :2], ref[:, :2]) and \
        np.array_equal(kps[:, 2], ref[:, 2])
    x0, y0, cw = 180, 60, 160                       # zoom crop (head / camera of the photographer)
    reports = parity_reports()

    fig = plt.figure(figsize=(12, 5.4), dpi=110)
    gs = fig.add_gridspec(1, 3, width_ratios=[1, 1.15, 0.8], wspace=0.25)
    ax0 = fig.add_subplot(gs[0])
    ax0.imshow(img, cmap="gray", vmin=0, vmax=255)
    ax0.scatter(kps[:, 0], kps[:, 1], s=1.5, c=C_BLUE, linewidths=0)
    ax0.add_patch(Rectangle((x0, y0), cw, cw, fill=False, ec=C_ORANGE, lw=1.5))
    ax0.set_title(f"camera 512x512, FAST-9 t=20, NMS on\n{len(kps)} keypoints", fontsize=10)
    ax0.axis("off")

    ax1 = fig.add_subplot(gs[1])
    ax1.imshow(img[y0:y0 + cw, x0:x0 + cw], cmap="gray", vmin=0, vmax=255,
               extent=(x0 - .5, x0 + cw - .5, y0 + cw - .5, y0 - .5))
    sel = lambda a: a[(a[:, 0] >= x0) & (a[:, 0] < x0 + cw) & (a[:, 1] >= y0) & (a[:, 1] < y0 + cw)]
    r, k = sel(ref), sel(kps)
    ax1.scatter(r[:, 0], r[:, 1], s=70, facecolors="none", edgecolors=C_ORANGE, linewidths=1.6,
                label=f"cv2.FastFeatureDetector ({len(ref)})")
    ax1.scatter(k[:, 0], k[:, 1], s=12, c=C_BLUE, edgecolors="white", linewidths=0.6,
                label=f"this engine, {src} ({len(kps)})")
    ax1.set_xlim(x0 - .5, x0 + cw - .5)
    ax1.set_ylim(y0 + cw - .5, y0 - .5)
    ax1.set_xticks([])
    ax1.set_yticks([])
    for s in ax1.spines.values():
        s.set_visible(True)
        s.set_color(C_ORANGE)
    ax1.legend(loc="upper center", bbox_to_anchor=(0.5, -0.02), frameon=False, fontsize=9, ncol=1)
    verdict = "identical (x, y, score)" if same else "DIFFERENT"
    ax1.set_title(f"zoom: every dot inside a ring\nkeypoint sets {verdict}", fontsize=10)

    ax2 = fig.add_subplot(gs[2])
    ax2.axis("off")
    ax2.set_title("verification gates (bit-exact vs golden)\nread from build/reports/*.json", fontsize=10)
    if reports:
        step = min(0.2, 0.92 / len(reports))
        for i, r in enumerate(reports):
            y = 0.95 - i * step
            bad = r["mism"] != 0 or (r["result"] not in (None, "PASS"))
            ax2.text(0.0, y, f"{r['name']}" + (f"  [{r['result']}]" if r["result"] else ""),
                     fontsize=9.5, weight="bold", color="#d03b3b" if bad else INK, va="top",
                     transform=ax2.transAxes)
            ax2.text(0.0, y - 0.035, f"{r['keypoints']:,} keypoints, {r['frames']:,} {r['mism_unit'] if r['mism_unit'] != 'frames' else 'frames'}",
                     fontsize=8.5, color=INK2, va="top", transform=ax2.transAxes)
            ax2.text(0.0, y - 0.065, f"{r['mism']} mismatching {r['mism_unit']}", fontsize=8.5,
                     color="#d03b3b" if r["mism"] else INK2, va="top", transform=ax2.transAxes)
    else:
        ax2.text(0.02, 0.9, "no parity reports found in build/reports", color=INK2,
                 transform=ax2.transAxes)
    fig.savefig(out, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return {"source": src, "engine_kp": int(len(kps)), "cv2_kp": int(len(ref)), "identical": bool(same),
            "reports": reports}


def fig_architecture(out_svg):
    fig, ax = plt.subplots(figsize=(15, 6.6), dpi=110)
    ax.set_xlim(0, 150)
    ax.set_ylim(-2, 64)
    ax.axis("off")
    F_IO, F_FAST, F_BRIEF, F_CTL = "#eef4fc", "#e6f7f2", "#fdeee6", "#f2f2f2"

    def box(x, y, w, h, title, sub="", fc="#ffffff", ec=INK2):
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.25,rounding_size=1.2",
                                    fc=fc, ec=ec, lw=1.1))
        ax.text(x + w / 2, y + h / 2 + (1.8 if sub else 0), title, ha="center", va="center",
                fontsize=9.5, weight="bold", color=INK)
        if sub:
            ax.text(x + w / 2, y + h / 2 - 2.0, sub, ha="center", va="center", fontsize=7.8,
                    color=INK2, linespacing=1.15)

    def arrow(p, q, label="", color=INK2, ls="-", dy=1.0):
        ax.annotate("", xy=q, xytext=p, arrowprops=dict(arrowstyle="-|>", color=color, lw=1.2,
                                                        ls=ls, shrinkA=0, shrinkB=0))
        if label:
            ax.text((p[0] + q[0]) / 2 + 1.0, (p[1] + q[1]) / 2 + dy, label, ha="left",
                    va="center", fontsize=7.5, color=INK2)

    yT, yB, h, w = 38, 12, 12, 19
    xs = [44, 67, 90, 113]                   # pipeline columns
    box(1, 25, 15, h, "AXIS in", "8-bit gray\ntuser=SOF\ntlast=EOL", F_IO)
    box(20, 25, 19, h, "Ingress", "protocol check, resync,\n+PADX cols, +PADY row", F_IO)
    arrow((16.5, 31), (19.5, 31))
    ax.text(29.5, 38.5, "pixel-clocked raster\n(adv, pix, px, py)", ha="center", fontsize=7.5,
            color=INK2, style="italic")
    top = [("6 line buffers", "+ 7x7 window\n(DP16KD)"),
           ("FAST-9/16 score", "16 diffs, arc minima,\nmax trees (~6 stages)"),
           ("3x3 NMS", "2 score line buffers,\nstrict > compares"),
           ("Admission", "MAX_KP limit ->\nkeypoint FIFO (1024)")]
    bot = [("5x5 smoothing", "binomial [1 4 6 4 1]^2,\n4 raw line buffers"),
           ("PATCH window", "(PATCH-1) line buffers\nof smoothed pixels"),
           ("256 comparators", "fixed pair table\nbrief_pairs_<P>.svh"),
           ("Output FIFO", "{header, 256-bit desc}\nor footer")]
    for x, (t, s) in zip(xs, top):
        box(x, yT, w, h, t, s, F_FAST)
    for x, (t, s) in zip(xs, bot):
        box(x, yB, w, h, t, s, F_BRIEF)
    for x in xs[:-1]:
        arrow((x + w + 0.5, yT + h / 2), (x + 23 - 0.5, yT + h / 2))
        arrow((x + w + 0.5, yB + h / 2), (x + 23 - 0.5, yB + h / 2))
    arrow((39.5, 34), (43.5, yT + h / 2))
    arrow((39.5, 28), (43.5, yB + h / 2))
    arrow((122.5, yT - 0.5), (122.5, yB + h + 0.5), "pop when window centre\nreaches the keypoint", dy=0)
    ax.text(78, yT + h + 2.5, "FAST-9/16 + NMS: keypoints bit-exact to OpenCV 5.1.0", ha="center",
            fontsize=8.5, color=INK2)
    ax.text(78, yB - 2.8, "BRIEF-256, PATCH = 25 or 31 (parameter)", ha="center", fontsize=8.5,
            color=INK2)
    box(136, yB, 13, h, "Serializer", "5 beats/kp\n(1 if !DESC_EN)", F_IO)
    arrow((132.5, yB + h / 2), (135.5, yB + h / 2))
    box(136, yT, 13, h, "AXIS out", "64-bit beats,\ntlast on footer", F_IO)
    arrow((142.5, yB + h + 0.5), (142.5, yT - 0.5))
    # back-pressure path, routed below the pipeline
    yb = 3.5
    ax.plot([122.5, 122.5, 29.5], [yB - 0.6, yb, yb], color=C_ORANGE, lw=1.1, ls="--")
    ax.annotate("", xy=(29.5, 24.5), xytext=(29.5, yb),
                arrowprops=dict(arrowstyle="-|>", color=C_ORANGE, lw=1.1, ls="--", shrinkA=0, shrinkB=0))
    ax.text(76, yb - 2.2, "almost-full -> adv = 0: output back-pressure stalls the input, nothing is dropped",
            ha="center", fontsize=7.8, color=C_ORANGE)
    box(1, 50, 38, 11, "AXI4-Lite registers", "CTRL, THRESH, W/H, MAX_KP, FIFO limit,\nERR, counters, IRQ frame_done", F_CTL)
    arrow((20, 49.5), (20, 37.5), "config shadowed at SOF", ls=":", dy=2.5)
    fig.savefig(out_svg, bbox_inches="tight", facecolor="white")
    fig.savefig(os.path.splitext(out_svg)[0] + ".png", bbox_inches="tight", facecolor="white")
    plt.close(fig)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default="auto", choices=["auto", "golden", "rtl"])
    ap.add_argument("--outdir", default=os.path.join(ROOT, "docs", "img"))
    a = ap.parse_args()
    os.makedirs(a.outdir, exist_ok=True)
    info = fig_parity(os.path.join(a.outdir, "parity.png"), a.source)
    fig_architecture(os.path.join(a.outdir, "architecture.svg"))
    print("[figures]", json.dumps(info))


if __name__ == "__main__":
    main()
