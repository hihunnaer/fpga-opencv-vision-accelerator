"""Image-quality report of the golden twin (RTL is bit-exact to it).

* PSNR of the twin's gamma output (sRGB u8) vs ground-truth sRGB on every
  synthetic frame, MHC and bilinear.
* CIEDE2000 on the 24 patches of the synthetic ColorChecker frames.
* Bilinear vs MHC PSNR on the zone plate (overall and per radial-frequency band).
* Integer twin vs a float pipeline of the same stages.
Writes reports/quality.md (section 'quality') and gate 'quality_report'
(reported, not gated: passed=True).
"""
from __future__ import annotations

import glob
import json
import os
import sys
import time

import numpy as np
from skimage.color import deltaE_ciede2000, rgb2lab

import isp_ref as R
import raw_synth as S
from data_common import DATA, REPORTS, psnr, write_section
from gate import write_gate
from oracle_checks import mhc_float

B = 4   # border excluded from PSNR (window/reflection effects)


def twin_rgb8(raw, cfg, mode):
    c = dict(cfg)
    c["DEMOSAIC_MODE"] = mode
    return R.run_chain(raw, c)["gamma"].transpose(1, 2, 0)


# --------------------------------------------------------------------------
# float pipeline of the same stages (no integer rounding anywhere)
# --------------------------------------------------------------------------
def float_pipeline(raw, cfg, mode=0):
    rb = cfg["RAW_BITS"]
    x = (raw & ((1 << rb) - 1)).astype(np.float64)
    h, w = x.shape
    pos = ((np.arange(h)[:, None] & 1) << 1) | (np.arange(w)[None, :] & 1)
    x = np.maximum(x - np.asarray(cfg["BL"], np.float64)[pos], 0) * (1 << (12 - rb))
    # DPC (same rule, float correction)
    p = np.pad(x, 2, mode="reflect")
    tap = lambda dy, dx: p[2 + dy:2 + dy + h, 2 + dx:2 + dx + w]  # noqa: E731
    nb = np.stack([tap(dy, dx) for dy, dx in R.SAME_COLOUR_8])
    t = cfg["DPC_T"]
    fire = (x > nb.max(0) + t) | (x < nb.min(0) - t)
    o = np.sort(np.stack([tap(dy, dx) for dy, dx in R.ORTHO_4]), 0)
    x = np.where(fire, (o[1] + o[2]) / 2, x)
    # WB
    col = S.cfa_colour(h, w, cfg["CFA_PHASE"])
    x = np.minimum(4095.0, x * (np.asarray(cfg["WB_GAIN"], np.float64) / 256.0)[col])
    # demosaic
    if mode == 0:
        rgb = np.clip(mhc_float(x, cfg["CFA_PHASE"]), 0, 4095)
    else:
        rgb = bilinear_float(x, cfg["CFA_PHASE"])
    m = np.asarray(cfg["CCM"], np.float64).reshape(3, 3) / 1024.0
    rgb = np.clip(np.einsum("ij,jhw->ihw", m, rgb), 0, 4095)
    return (255.0 * R.srgb_oetf(rgb / 4095.0)).transpose(1, 2, 0)


def bilinear_float(x, phase):
    from scipy.ndimage import correlate
    h, w = x.shape
    col = S.cfa_colour(h, w, phase)
    out = []
    kg = np.array([[0, 1, 0], [1, 4, 1], [0, 1, 0]]) / 4.0
    krb = np.array([[1, 2, 1], [2, 4, 2], [1, 2, 1]]) / 4.0
    for c, k in ((0, krb), (1, kg), (2, krb)):
        m = (col == c).astype(np.float64)
        out.append(correlate(x * m, k, mode="mirror"))
    return np.stack(out)


# --------------------------------------------------------------------------
def patch_means(img8, patches, inner=0.5):
    out = []
    for p in patches:
        x0, y0, x1, y1 = p["box"]
        mx, my = (x1 - x0) * (1 - inner) / 2, (y1 - y0) * (1 - inner) / 2
        sl = img8[int(y0 + my):int(y1 - my), int(x0 + mx):int(x1 - mx)].reshape(-1, 3)
        out.append(sl.astype(np.float64).mean(0))
    return np.array(out)


def de2000(rgb8_a, rgb8_b):
    la = rgb2lab(np.asarray(rgb8_a)[None] / 255.0)[0]
    lb = rgb2lab(np.asarray(rgb8_b)[None] / 255.0)[0]
    return deltaE_ciede2000(la, lb)


def main():
    t0 = time.time()
    js = [j for j in sorted(glob.glob(os.path.join(DATA, "*.json")))
          if not j.endswith("manifest.json") and json.load(open(j)).get("kind") == "synthetic"]
    L = ["# Image quality of the golden twin", "",
         "Reported, not gated. The RTL is bit-exact to the twin, so these numbers are the RTL's. "
         f"PSNR over the frame minus a {B}-pixel border, vs the ground-truth sRGB "
         "(`raw_synth`: scene at exposure 0.92 of full scale, noise-free, defect-free). Registers from "
         "each frame's JSON (WB = exact inverse illuminant gains, CCM = sensor CCM, BL).", ""]
    L += ["## PSNR vs ground truth (synthetic frames)", "",
          "| frame | noise+defects | PSNR MHC (dB) | PSNR bilinear (dB) | MHC - bilinear |", "|---|---|---|---|---|"]
    metrics = {}
    rows = []
    de_rows = []
    per_patch = None
    for j in js:
        raw, cfg, rec, gt = S.load_frame(j)
        name = rec["name"]
        o0, o1 = twin_rgb8(raw, cfg, 0), twin_rgb8(raw, cfg, 1)
        g = gt["srgb"]
        p0 = psnr(o0[B:-B, B:-B], g[B:-B, B:-B])
        p1 = psnr(o1[B:-B, B:-B], g[B:-B, B:-B])
        rows.append((name, p0, p1))
        L.append(f"| {name} | {'no' if rec.get('clean') else 'yes'} | {p0:.2f} | {p1:.2f} | {p0 - p1:+.2f} |")
        if "patches" in rec:
            gm = patch_means(g, rec["patches"])
            for mode, o in ((0, o0), (1, o1)):
                de = de2000(patch_means(o, rec["patches"]), gm)
                de_rows.append((name, mode, float(de.mean()), float(np.median(de)), float(de.max()),
                                int(np.argmax(de))))
                if name.startswith("syn_colorchecker_640x480_RGGB") and rec.get("clean") and mode == 0:
                    per_patch = (name, de, rec["patches"], patch_means(o, rec["patches"]), gm)
    p_mhc = [r[1] for r in rows]
    p_bil = [r[2] for r in rows]
    metrics["psnr_mhc_mean_db"] = round(float(np.mean(p_mhc)), 2)
    metrics["psnr_bilinear_mean_db"] = round(float(np.mean(p_bil)), 2)
    metrics["psnr_mhc_min_db"] = round(float(np.min(p_mhc)), 2)
    L += ["", f"Mean over {len(rows)} frames: MHC {np.mean(p_mhc):.2f} dB, bilinear {np.mean(p_bil):.2f} dB.", ""]

    L += ["## CIEDE2000 on the 24 synthetic ColorChecker patches", "",
          "Patch mean over the inner 50 % of each patch box (stored in the frame JSON), output sRGB vs "
          "ground-truth sRGB, `skimage.color.deltaE_ciede2000` (D65 Lab).", "",
          "| frame | demosaic | mean dE00 | median | max | worst patch |", "|---|---|---|---|---|---|"]
    for name, mode, m, md_, mx, worst in de_rows:
        L.append(f"| {name} | {'MHC' if mode == 0 else 'bilinear'} | {m:.2f} | {md_:.2f} | {mx:.2f} | "
                 f"{S.COLORCHECKER_SRGB8[worst][0]} |")
    if de_rows:
        mh = [r for r in de_rows if r[1] == 0]
        metrics["de2000_mean_mhc"] = round(float(np.mean([r[2] for r in mh])), 3)
        metrics["de2000_max_mhc"] = round(float(np.max([r[4] for r in mh])), 3)
    if per_patch:
        name, de, patches, om, gm = per_patch
        L += ["", f"Per patch, `{name}` (noise-free), MHC:", "",
              "| # | patch | GT sRGB | twin sRGB | dE00 |", "|---|---|---|---|---|"]
        for i, p in enumerate(patches):
            L.append(f"| {i + 1} | {p['name']} | {tuple(int(round(v)) for v in gm[i])} | "
                     f"{tuple(int(round(v)) for v in om[i])} | {de[i]:.2f} |")
        L += ["", "The GT here is the exposed scene (white = 0.92 linear), not the published values "
              "themselves. On this noise-free frame each patch is uniform, so the residual is pure fixed-point "
              "error: RAW10 quantisation (1 DN = 4 LSB at 12 bit), WB/CCM rounding and the 8-bit gamma; "
              "one code value on a dark patch is ~1 dE00.", ""]

    # zone plate bands
    L += ["## Bilinear vs MHC on the zone plate", "",
          "PSNR per radial band of local frequency f = r / max(W,H) cycles/pixel (Nyquist = 0.5).", ""]
    zp = sorted(glob.glob(os.path.join(DATA, "syn_zoneplate_*.json")))
    bands = [(0, .1), (.1, .2), (.2, .3), (.3, .4), (.4, .5), (0, .5)]
    L += ["| frame | demosaic | " + " | ".join(f"f {a:.1f}-{b:.1f}" for a, b in bands) + " |",
          "|---|---|" + "---|" * len(bands)]
    for j in zp:
        raw, cfg, rec, gt = S.load_frame(j)
        h, w = raw.shape
        yy, xx = np.mgrid[0:h, 0:w]
        f = np.hypot(xx - (w - 1) / 2, yy - (h - 1) / 2) / max(w, h)
        inner = np.zeros((h, w), bool)
        inner[B:-B, B:-B] = True
        for mode in (0, 1):
            o = twin_rgb8(raw, cfg, mode)
            vals = []
            for a, b in bands:
                m = inner & (f >= a) & (f < b)
                vals.append(psnr(o[m], gt["srgb"][m]) if m.any() else float("nan"))
            L.append(f"| {rec['name']} | {'MHC' if mode == 0 else 'bilinear'} | " +
                     " | ".join(f"{v:.2f}" for v in vals) + " |")
            if rec.get("clean") and w == 640:
                metrics[f"zoneplate_clean_psnr_{'mhc' if mode == 0 else 'bilinear'}_db"] = round(vals[-1], 2)
    L.append("")

    # integer vs float
    L += ["## Integer twin vs float pipeline of the same stages", "",
          "Float pipeline: BLC, same DPC decision with unrounded correction, WB x g/256, float MHC "
          "(own implementation from the paper) or float bilinear, float CCM, exact sRGB OETF; no "
          "intermediate rounding. PSNR(int, float) measures the cost of the fixed-point datapath; "
          "PSNR vs GT for both shows it is negligible next to demosaic/noise error.", "",
          "| frame | demosaic | PSNR(int vs float) | PSNR(int vs GT) | PSNR(float vs GT) | max abs(int-float) |",
          "|---|---|---|---|---|---|"]
    ivf = []
    for j in js:
        rec = json.load(open(j))
        if rec["W"] > 640 or rec["W"] < 320:
            continue
        raw, cfg, rec, gt = S.load_frame(j)
        for mode in (0, 1):
            o = twin_rgb8(raw, cfg, mode).astype(np.float64)
            fl = float_pipeline(raw, cfg, mode)
            sl = (slice(B, -B), slice(B, -B))
            a = psnr(o[sl], fl[sl])
            ivf.append(a)
            L.append(f"| {rec['name']} | {'MHC' if mode == 0 else 'bilinear'} | {a:.2f} | "
                     f"{psnr(o[sl], gt['srgb'][sl]):.2f} | {psnr(fl[sl], gt['srgb'][sl]):.2f} | "
                     f"{np.abs(o[sl] - fl[sl]).max():.2f} |")
    metrics["int_vs_float_psnr_min_db"] = round(float(np.min(ivf)), 2)
    metrics["int_vs_float_psnr_mean_db"] = round(float(np.mean(ivf)), 2)
    L += ["", f"Integer vs float: mean {np.mean(ivf):.2f} dB, min {np.min(ivf):.2f} dB "
          "(an ideal 8-bit rounding of a uniform error gives 10log10(255^2*12) = 58.9 dB).", "",
          f"_Runtime: {time.time() - t0:.1f} s_", ""]
    write_section(os.path.join(REPORTS, "quality.md"), "quality", "\n".join(L))
    write_gate("quality_report", True, metrics, "reported, not gated")
    print(json.dumps(metrics, indent=1))
    print(f"quality: {time.time() - t0:.1f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
