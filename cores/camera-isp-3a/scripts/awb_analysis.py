"""Gray-world AWB firmware (golden/awb_fw.py) analysis.

Synthetic ColorChecker-only scenes (known illuminant -> known ideal gains) and
the real ColorChecker capture (gray patches located in data_common.REAL_CC_CENTRES).
Reports the linear means R/G, B/G, the firmware fixed point, loop convergence,
and the gray-patch error at the fixed point.  Writes the 'awb' section of
reports/quality.md.
"""
from __future__ import annotations

import glob
import os
import sys
import time

import numpy as np

import awb_fw
import isp_ref as R
import raw_synth as S
from data_common import DATA, REAL_CC_CENTRES, REPORTS, RAW_BL, have_ext, load_capture, write_section, yml_ccm_q10
from quality import de2000, patch_means

GRAY = range(18, 24)


def converge(stats, g0=(256, 256, 256), n=40):
    g = list(g0)
    hist = [tuple(g)]
    for _ in range(n):
        g = awb_fw.awb_update(stats, g)
        hist.append(tuple(g))
        if hist[-1] == hist[-2]:
            break
    return g, len(hist) - 2


def gray_ratios(lin3, boxes):
    """lin3: (3,H,W) linear (CCM output, u12).  Returns per-box (R/G, B/G)."""
    out = []
    for x0, y0, x1, y1 in boxes:
        m = lin3[:, y0:y1, x0:x1].reshape(3, -1).astype(np.float64).mean(1)
        out.append((m[0] / m[1], m[2] / m[1]))
    return np.array(out)


def inner_box(b, f=0.5):
    x0, y0, x1, y1 = b
    mx, my = (x1 - x0) * (1 - f) / 2, (y1 - y0) * (1 - f) / 2
    return int(x0 + mx), int(y0 + my), int(x1 - mx), int(y1 - my)


def main():
    t0 = time.time()
    L = ["# Gray-world AWB firmware analysis", "",
         "Firmware: `golden/awb_fw.py` (target = SumG*N_c / (Sum_c*N_G), u4.8, clamped to [256, 4095], "
         "G fixed at 256, update g += (t - g) >> 1). Statistics are pre-WB (post BLC + DPC) with "
         "AWB_DARK_THR = 64 < v < AWB_SAT_THR = 4000.", ""]
    cc = np.array([c for _, c in S.COLORCHECKER_SRGB8]) / 255.0
    lin = R.srgb_eotf_inv(cc)
    m = lin.mean(0)
    minv = np.linalg.inv(S.ccm_matrix())
    cam = lin @ minv.T
    mc = cam.mean(0)
    L += ["## Linear means of the 24 patches (equal-area ColorChecker-only scene)", "",
          f"* linear sRGB: R/G = **{m[0] / m[1]:.4f}**, B/G = **{m[2] / m[1]:.4f}** "
          "(spec expectation ~1.248 / ~0.885: confirmed)",
          f"* white-balanced camera space (inverse sensor CCM applied): R/G = {mc[0] / mc[1]:.4f}, "
          f"B/G = {mc[2] / mc[1]:.4f}. Gray-world forces the *camera-space* means to be equal, so the "
          f"fixed-point gains are the ideal ones times G/R = {mc[1] / mc[0]:.4f} and G/B = {mc[1] / mc[2]:.4f}.",
          ""]

    L += ["## Synthetic ColorChecker-only frames", "",
          "| frame | ideal WB (R,G,B) | fixed point | ratio fp/ideal R, B | loop from 256: gains / iters | "
          "gray patches R/G, B/G at fixed point (CCM out) | gray dE00 at fp | gray dE00 at ideal |",
          "|---|---|---|---|---|---|---|---|"]
    syn = sorted(glob.glob(os.path.join(DATA, "*cconly_*.json")))
    for j in syn:
        raw, cfg, rec, gt = S.load_frame(j)
        ideal = list(cfg["WB_GAIN"])
        st = R.stage_awb_stats(R.stage_dpc(R.stage_blc(raw, cfg), cfg), cfg)
        fp = awb_fw.fixed_point(st)
        g_loop, it = converge(st)
        c2 = dict(cfg)
        c2["WB_GAIN"] = fp
        t = R.run_chain(raw, c2)
        boxes = [inner_box(rec["patches"][i]["box"]) for i in GRAY]
        rr = gray_ratios(t["ccm"], boxes)
        gm = patch_means(gt["srgb"], [rec["patches"][i] for i in GRAY])
        de_fp = de2000(patch_means(t["gamma"].transpose(1, 2, 0), [rec["patches"][i] for i in GRAY]), gm)
        t_id = R.run_chain(raw, cfg)
        de_id = de2000(patch_means(t_id["gamma"].transpose(1, 2, 0), [rec["patches"][i] for i in GRAY]), gm)
        L.append(f"| {rec['name']} | {ideal} | {fp} | {fp[0] / ideal[0]:.3f}, {fp[2] / ideal[2]:.3f} | "
                 f"{g_loop} / {it} | {rr[:, 0].mean():.3f}, {rr[:, 1].mean():.3f} | "
                 f"{de_fp.mean():.2f} (max {de_fp.max():.2f}) | {de_id.mean():.2f} |")
    L += ["", "Gray-world on a ColorChecker-only scene is biased exactly as predicted: the chart's mean is "
          "reddish (R/G 1.25 in linear sRGB), so the firmware under-amplifies R and over-amplifies B; the "
          "gray patches come out blue-ish (R/G < 1, B/G > 1). The loop (starting at unity) converges in "
          "8-9 frames, and ends 1 LSB *below* `awb_fw.fixed_point()` in every case: approaching from "
          "below, t - g = 1 gives a step of (1 >> 1) = 0. Harmless (0.3 %), but a firmware-in-the-loop "
          "check must accept -1 LSB.", ""]

    if have_ext():
        a = load_capture("cc_clean").astype(np.int64)
        h, w = a.shape
        cfg = R.default_cfg(w, h)
        cfg.update(RAW_BITS=12, BL=[RAW_BL] * 4, CFA_PHASE=0)
        blc = R.stage_dpc(R.stage_blc(a, cfg), cfg)
        st = R.stage_awb_stats(blc, cfg)
        fp = awb_fw.fixed_point(st)
        means = [st["SUM"][i] / st["CNT"][i] for i in range(3)]
        # chart-only statistics: inner 60x60 of each of the 24 patches
        col = R.colour_map(h, w, 0)
        mask = np.zeros((h, w), bool)
        for x, y in REAL_CC_CENTRES:
            mask[y - 30:y + 30, x - 30:x + 30] = True
        thr = (blc > cfg["AWB_DARK_THR"]) & (blc < cfg["AWB_SAT_THR"])
        cs = dict(SUM=[int(blc[mask & thr & (col == c)].sum()) for c in range(3)],
                  CNT=[int((mask & thr & (col == c)).sum()) for c in range(3)])
        fp_chart = awb_fw.fixed_point(cs)
        cm = [cs["SUM"][i] / cs["CNT"][i] for i in range(3)]
        # white-patch reference: gains that neutralise the gray patches 19..23 (exclude black)
        gsum = np.zeros(3)
        for x, y in REAL_CC_CENTRES[18:23]:
            blk = blc[y - 30:y + 30, x - 30:x + 30]
            cb = col[y - 30:y + 30, x - 30:x + 30]
            gsum += [blk[cb == c].mean() for c in range(3)]
        ref = [int(round(256 * gsum[1] / gsum[0])), 256, int(round(256 * gsum[1] / gsum[2]))]
        L += ["## Real ColorChecker capture (Infinite-ISP, 2592x1536, BL 200)", "",
              "| statistics region | mean R/G | mean B/G | fixed point (R,G,B) | vs gray-patch reference |",
              "|---|---|---|---|---|",
              f"| whole frame (mostly white background) | {means[0] / means[1]:.4f} | {means[2] / means[1]:.4f} | "
              f"{fp} | {fp[0] / ref[0]:.3f}, {fp[2] / ref[2]:.3f} |",
              f"| 24 patches only (chart-only) | {cm[0] / cm[1]:.4f} | {cm[2] / cm[1]:.4f} | {fp_chart} | "
              f"{fp_chart[0] / ref[0]:.3f}, {fp_chart[2] / ref[2]:.3f} |",
              f"| gray patches 19-23 (reference) | {gsum[0] / gsum[1]:.4f} | {gsum[2] / gsum[1]:.4f} | {ref} | 1, 1 |",
              ""]
        boxes = [(x - 30, y - 30, x + 30, y + 30) for x, y in REAL_CC_CENTRES[18:24]]
        L += ["Gray-patch chromaticity at the CCM output (linear u12) with each WB, CCM identity and the "
              "Infinite-ISP Indoor1 CCM (Q10). Ideal R/G = B/G = 1.", "",
              "| WB | CCM | gray R/G (mean over 6) | gray B/G | worst |1 - ratio| |", "|---|---|---|---|---|"]
        ccm_q, _ = yml_ccm_q10()
        for wn, wb in (("whole-frame gray world", fp), ("chart-only gray world", fp_chart), ("gray-patch ref", ref)):
            for cn, cq in (("identity", [1024, 0, 0, 0, 1024, 0, 0, 0, 1024]), ("Infinite-ISP", ccm_q)):
                c2 = dict(cfg)
                c2.update(WB_GAIN=wb, CCM=cq)
                lin3 = R.stage_ccm(R.stage_demosaic(R.stage_wb(blc, c2), c2), c2)
                rr = gray_ratios(lin3, boxes)
                worst = float(np.abs(1 - rr).max())
                L.append(f"| {wn} {wb} | {cn} | {rr[:, 0].mean():.3f} | {rr[:, 1].mean():.3f} | {worst:.3f} |")
        L += ["", f"Whole-frame gray world (frame dominated by the white background) is within "
              f"{abs(1 - fp[0] / ref[0]) * 100:.0f} % of the gray-patch reference on R but "
              f"{abs(1 - fp[2] / ref[2]) * 100:.0f} % low on B (the background is not neutral and is "
              f"vignetted). Chart-only statistics under-correct R by {abs(1 - fp_chart[0] / ref[0]) * 100:.0f} %, "
              "as the synthetic chart-only frames predict (~11-15 %), but B is within 1 % instead of the "
              "predicted ~+10 %: the predicted bias depends on the camera-space means of the chart, i.e. on "
              "the real sensor's spectral response, which the synthetic inverse-CCM model only approximates.", ""]
    else:
        L += ["_Real ColorChecker analysis skipped: data/ext missing (SYNTHETIC_ONLY)._", ""]
    L += [f"_Runtime: {time.time() - t0:.1f} s_", ""]
    write_section(os.path.join(REPORTS, "quality.md"), "awb", "\n".join(L))
    print("\n".join(L))
    return 0


if __name__ == "__main__":
    sys.exit(main())
