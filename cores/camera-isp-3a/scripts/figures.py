"""Figures from the golden twin.

docs/img/real_raw_to_rgb.png      real Indoor1 crop: RAW mosaic vs ISP output
docs/img/bilinear_vs_mhc_golden.png zone plate + real crop zooms, bilinear vs MHC
"""
from __future__ import annotations

import glob
import os
import sys
import time

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import Rectangle  # noqa: E402
import numpy as np  # noqa: E402

import isp_ref as R  # noqa: E402
import raw_synth as S  # noqa: E402
from data_common import DATA, IMG  # noqa: E402

TXT, TXT2, ACC = "#191919", "#666666", "#f47230"


def rgb_out(raw, cfg, mode=None):
    c = dict(cfg)
    if mode is not None:
        c["DEMOSAIC_MODE"] = mode
    return R.run_chain(raw, c)["gamma"].transpose(1, 2, 0).astype(np.uint8)


def mosaic_vis(raw12, phase):
    """CFA visualisation: each sample shown in its own colour (linear, normalised, display gamma)."""
    h, w = raw12.shape
    col = S.cfa_colour(h, w, phase)
    v = raw12.astype(np.float64) / max(np.percentile(raw12, 99.5), 1)
    out = np.zeros((h, w, 3))
    for c in range(3):
        out[..., c] = np.where(col == c, v, 0)
    return np.clip(out, 0, 1) ** (1 / 2.2)


def first(pattern):
    g = sorted(glob.glob(os.path.join(DATA, pattern)))
    return g[0] if g else None


def fig_real():
    j = first("real_indoor1_1920x1080_RGGB_*.json")
    if j is None:
        print("figures: no real crops (SYNTHETIC_ONLY) - real_raw_to_rgb.png skipped")
        return
    raw, cfg, rec, _ = S.load_frame(j)
    # exposure for display: scale WB so the 99th percentile of G lands near 90 % (G gain > 256)
    blc = R.stage_blc(raw, cfg)
    g99 = np.percentile(blc[S.cfa_colour(*blc.shape, cfg["CFA_PHASE"]) == 1], 99)
    k = min(4095 * 0.9 / g99, 3.0)
    c2 = dict(cfg)
    c2["WB_GAIN"] = [min(4095, int(round(g * k))) for g in cfg["WB_GAIN"]]
    out = rgb_out(raw, c2)
    fig, axs = plt.subplots(2, 2, figsize=(12, 7.6), dpi=110,
                            gridspec_kw=dict(height_ratios=[1, 1], hspace=0.16, wspace=0.04,
                                             top=0.90, bottom=0.03, left=0.02, right=0.98))
    zx, zy, zw, zh = 600, 760, 96, 64     # zoom window in crop coordinates (chart corner)
    vis = mosaic_vis(blc, cfg["CFA_PHASE"])
    for ax, im, t in ((axs[0, 0], blc / max(np.percentile(blc, 99.5), 1), "RAW mosaic after BLC (grey, display gamma)"),
                      (axs[0, 1], out, "ISP output (golden twin = RTL), sRGB 8-bit")):
        ax.imshow(np.clip(im, 0, 1) ** (1 / 2.2) if im.ndim == 2 else im,
                  cmap="gray" if im.ndim == 2 else None, interpolation="lanczos")
        ax.add_patch(Rectangle((zx, zy), zw, zh, fill=False, ec=ACC, lw=1.5))
        ax.set_title(t, fontsize=10, color=TXT)
        ax.axis("off")
    axs[1, 0].imshow(vis[zy:zy + zh, zx:zx + zw], interpolation="nearest")
    axs[1, 0].set_title(f"zoom {zw}x{zh}: RAW samples in their CFA colour", fontsize=10, color=TXT)
    axs[1, 1].imshow(out[zy:zy + zh, zx:zx + zw], interpolation="nearest")
    axs[1, 1].set_title(f"zoom {zw}x{zh}: ISP output (MHC demosaic)", fontsize=10, color=TXT)
    for ax in axs[1]:
        ax.axis("off")
    fig.suptitle(f"Real capture through the ISP: Infinite-ISP Indoor1 (12-bit RGGB), 1920x1080 crop at "
                 f"{tuple(rec['offset'])}\nBL 200, DPC_T 256, WB = gray-world firmware fixed point "
                 f"{cfg['WB_GAIN']} x {k:.2f} display exposure = {c2['WB_GAIN']}, CCM = Infinite-ISP config "
                 f"(Q10), sRGB gamma LUT", fontsize=10, color=TXT)
    fig.savefig(os.path.join(IMG, "real_raw_to_rgb.png"))
    plt.close(fig)


def fig_demosaic():
    rows = []
    j = first("syn_zoneplate_640x480_RGGB_*_clean.json")
    raw, cfg, rec, gt = S.load_frame(j)
    y0, x0, s = 192, 410, 96                      # local f ~ 0.14-0.30 cycles/pixel
    rows.append(("zone plate (synthetic, noise-free)", gt["srgb"][y0:y0 + s, x0:x0 + s],
                 rgb_out(raw, cfg, 1)[y0:y0 + s, x0:x0 + s], rgb_out(raw, cfg, 0)[y0:y0 + s, x0:x0 + s],
                 "ground truth"))
    jr = first("real_outdoor4_1920x1080_RGGB_*.json")
    if jr:
        raw, cfg, rec, _ = S.load_frame(jr)
        blc = R.stage_blc(raw, cfg)
        k = min(4095 * 0.9 / np.percentile(blc, 99), 3.0)
        cfg["WB_GAIN"] = [min(4095, int(round(g * k))) for g in cfg["WB_GAIN"]]
        y0, x0, s = 20, 1760, 96                  # stair handrails against siding
        rows.append(("Outdoor4 stair railing (real)", mosaic_vis(blc[y0:y0 + s, x0:x0 + s], cfg["CFA_PHASE"]),
                     rgb_out(raw, cfg, 1)[y0:y0 + s, x0:x0 + s], rgb_out(raw, cfg, 0)[y0:y0 + s, x0:x0 + s],
                     "RAW (CFA colours)"))
    fig, axs = plt.subplots(len(rows), 3, figsize=(10.5, 3.7 * len(rows)), dpi=110, squeeze=False,
                            gridspec_kw=dict(hspace=0.18, wspace=0.04, top=0.86, bottom=0.02, left=0.02, right=0.98))
    for r, (name, ref, bil, mhc, reflab) in enumerate(rows):
        for c, (im, t) in enumerate(((ref, f"{name}\n{reflab}"), (bil, "bilinear (DEMOSAIC_MODE=1)"),
                                     (mhc, "Malvar-He-Cutler (DEMOSAIC_MODE=0)"))):
            axs[r, c].imshow(im, interpolation="nearest")
            axs[r, c].set_title(t, fontsize=9, color=TXT)
            axs[r, c].axis("off")
    fig.suptitle("Bilinear vs MHC demosaic on the golden twin, 96x96 zooms (nearest-neighbour)\n"
                 "zone plate (local frequency 0.14-0.30 cy/px): bilinear shows strong false colour and zipper, "
                 "MHC much less;\nreal handrail edge: MHC slightly sharper with less colour fringing (subtle at this "
                 "noise level)", fontsize=10, color=TXT)
    fig.savefig(os.path.join(IMG, "bilinear_vs_mhc_golden.png"))
    plt.close(fig)


def main():
    t0 = time.time()
    os.makedirs(IMG, exist_ok=True)
    fig_real()
    fig_demosaic()
    print(f"figures: {time.time() - t0:.1f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
