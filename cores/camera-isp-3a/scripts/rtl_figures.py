#!/usr/bin/env python3
"""README figures rendered from *RTL* output (Verilator harness dumps), not from
the twin.  Each run is also a bit-exact check (the harness compares every beat
with golden/isp_ref.py); a figure is only written if its run passed.

  docs/img/hero_real_raw_to_rgb.png   real 12-bit capture: RAW mosaic vs RTL RGB
  docs/img/bilinear_vs_mhc_rtl.png    zipper / false colour, bilinear vs MHC
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "tb", "verilator"), os.path.join(ROOT, "golden"), os.path.join(ROOT, "scripts")]
import run_bitexact as RB  # noqa: E402

import matplotlib  # noqa: E402
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

WORK = os.path.join(ROOT, "build", "rtl_figs")
EXE = os.path.join(ROOT, "build", "verilator", "obj", "Visp_top")
IMG = os.path.join(ROOT, "docs", "img")


def load(name):
    meta = json.load(open(os.path.join(RB.DATA_DIR, name + ".json")))
    raw = np.load(os.path.join(RB.DATA_DIR, meta["raw"])).astype(np.int64)
    return meta, raw


def rtl_rgb(tag, raw, cfg, seed=7, profile="p90", tvalid=85):
    """Run one frame through the RTL (RGB out) and return (H,W,3) uint8 from m_axis."""
    cfg = dict(cfg)
    cfg["CSC_MODE"] = 1
    d = os.path.join(WORK, tag)
    os.makedirs(d, exist_ok=True)
    v = RB.Vec(d, seed, tvalid, profile)
    rng = np.random.default_rng(seed)
    v.frame(raw, cfg, rng)
    v.sync()
    v.close()
    p = subprocess.run([EXE, d], capture_output=True, text=True, timeout=3600)
    ok = p.returncode == 0 and "pass=1" in p.stdout
    print(f"[rtl_figures] {tag}: {'bit-exact PASS' if ok else 'FAIL'}", flush=True)
    if not ok:
        print(p.stdout[-2000:], p.stderr[-2000:])
        raise SystemExit(1)
    out = np.fromfile(os.path.join(d, "dump_out.bin"), np.uint32)
    H, W = raw.shape
    assert out.size == H * W
    r, b, g = (out >> 16) & 255, (out >> 8) & 255, out & 255     # UG934 RGB: [23:16]=R [15:8]=B [7:0]=G
    return np.stack([r, g, b], 1).reshape(H, W, 3).astype(np.uint8)


def mosaic_vis(raw, meta):
    """False-colour view of the Bayer mosaic (each site shown in its own colour)."""
    H, W = raw.shape
    v = np.clip((raw - meta["cfg"]["BL"][0]) / (4095 - meta["cfg"]["BL"][0]), 0, 1)
    v = v ** (1 / 2.2)
    site = __import__("isp_ref").colour_map(H, W, meta["cfg"]["CFA_PHASE"])
    img = np.zeros((H, W, 3))
    for c in range(3):
        img[..., c] = np.where(site == c, v, 0)
    return img


def main():
    if not os.path.exists(EXE):
        subprocess.run(["bash", os.path.join(ROOT, "tb", "verilator", "build.sh")], check=True)
    os.makedirs(IMG, exist_ok=True)
    if os.path.exists(os.path.join(RB.DATA_DIR, "SYNTHETIC_ONLY")):
        print("[rtl_figures] synthetic-only: skipping the real-capture hero figure (build/data/SYNTHETIC_ONLY)")
        real = None
    else:
        real = "real_outdoor4_1920x1080_RGGB_x336_y300"
        if not os.path.exists(os.path.join(RB.DATA_DIR, real + ".json")):
            print(f"[rtl_figures] FAIL: {real} missing from build/data and no SYNTHETIC_ONLY flag (run make data)")
            sys.exit(1)

    # ---------------------------------------------------------------- hero
    if real:
        meta, raw = load(real)
        cfg = RB.data_cfg(meta)
        rgb = rtl_rgb("hero_mhc", raw, cfg)
        fig, ax = plt.subplots(1, 2, figsize=(14, 4.3), dpi=110)
        ax[0].imshow(mosaic_vis(raw, meta)); ax[0].set_title("Input: 12-bit RGGB RAW (Outdoor4 crop 1920x1080), mosaic view")
        ax[1].imshow(rgb); ax[1].set_title("RTL output (MHC, AWB fixed-point gains, CCM, sRGB gamma)")
        for a in ax:
            a.axis("off")
        fig.suptitle("Real sensor RAW through the Verilator-simulated RTL (bit-exact to the Python twin, random back-pressure)",
                     fontsize=11)
        fig.tight_layout()
        fig.savefig(os.path.join(IMG, "hero_real_raw_to_rgb.png"))
        plt.close(fig)

    # ---------------------------------------------------------------- bilinear vs MHC
    scenes = [("syn_zoneplate_640x480_RGGB_r10_6500K_clean", (slice(180, 300), slice(400, 560)), "synthetic zone plate (noise-free)")]
    if real:
        scenes.append((real, (slice(70, 190), slice(1580, 1740)), "real Outdoor4 capture (railing)"))
    fig, axes = plt.subplots(len(scenes), 2, figsize=(10, 4.2 * len(scenes)), dpi=110, squeeze=False)
    for i, (name, (ys, xs), label) in enumerate(scenes):
        meta, raw = load(name)
        for j, mode in enumerate((1, 0)):
            cfg = RB.data_cfg(meta)
            cfg["DEMOSAIC_MODE"] = mode
            rgb = rtl_rgb(f"dem_{name}_m{mode}", raw, cfg)
            ax = axes[i][j]
            ax.imshow(rgb[ys, xs], interpolation="nearest")
            ax.set_title(f"{['MHC', 'bilinear'][mode]} — {label}", fontsize=10)
            ax.axis("off")
    fig.suptitle("Demosaic artefacts from RTL output: bilinear (left, OpenCV-exact) vs Malvar-He-Cutler (right)", fontsize=11)
    fig.tight_layout()
    fig.savefig(os.path.join(IMG, "bilinear_vs_mhc_rtl.png"))
    plt.close(fig)
    # ---------------------------------------------------------------- lens-shading correction
    name = "syn_astronaut_640x480_RGGB_r10_6500K_clean"
    meta, raw = load(name)
    H, W = raw.shape
    bl = meta["cfg"]["BL"][0]
    yy, xx = np.mgrid[0:H, 0:W]
    r2 = (xx - W // 2) ** 2 + (yy - H // 2) ** 2
    a = (1 / 0.45 - 1) / r2.max()                      # corners fall to 0.45x (cos^4-like vignetting)
    vig = bl + np.floor((raw - bl) / (1 + a * r2) + 0.5).astype(np.int64)
    kq = int(round(a * 1024 * 65536))
    cfg = RB.data_cfg(meta)
    off = rtl_rgb("lsc_off", vig, cfg)
    cfg_on = dict(cfg)
    cfg_on.update(LSC_CX=W // 2, LSC_CY=H // 2, LSC_K=[kq] * 4)
    on = rtl_rgb("lsc_on", vig, cfg_on)
    ref = rtl_rgb("lsc_ref", raw, cfg)
    fig, ax = plt.subplots(1, 4, figsize=(16, 3.6), dpi=110, gridspec_kw=dict(width_ratios=[1, 1, 1, 1.2]))
    for i, (im, t) in enumerate([(off, "vignetted RAW, LSC off"), (on, f"LSC on (K = {kq}, centre)"),
                                 (ref, "reference (no vignetting)")]):
        ax[i].imshow(im)
        ax[i].set_title(t, fontsize=10)
        ax[i].axis("off")
    for im, lab, c, ls, lw in [(off, "LSC off", "#e8743b", "-", 1.2), (on, "LSC on", "#2a6fdb", "-", 2.2),
                               (ref, "reference", "#222", "--", 1.0)]:
        ax[3].plot(im[H // 2].astype(float).mean(1), color=c, label=lab, lw=lw, ls=ls)
    ax[3].set_title("centre row, mean of R,G,B (8-bit)", fontsize=10)
    ax[3].set_xlabel("x")
    ax[3].legend(fontsize=8)
    fig.suptitle("Lens-shading correction from RTL output (radial gain 1024 + K*r^2>>16 per CFA position)", fontsize=11)
    fig.tight_layout()
    fig.savefig(os.path.join(IMG, "lsc_rtl.png"))
    plt.close(fig)
    print("[rtl_figures] wrote docs/img/hero_real_raw_to_rgb.png, docs/img/bilinear_vs_mhc_rtl.png, docs/img/lsc_rtl.png")


if __name__ == "__main__":
    main()
