"""External-oracle checks of the integer golden model (golden/isp_ref.py), run
BEFORE the RTL is compared against it.  Writes reports/oracle_checks.md and the
gates oracle_demosaic, oracle_csc, oracle_mhc, oracle_window, oracle_stages.

Oracles are independent implementations: OpenCV (bilinear demosaic, YCrCb),
a float Malvar-He-Cutler written here from the paper's kernels,
colour_demosaicing (second MHC opinion), np.pad, and plain per-pixel loops.
"""
from __future__ import annotations

import glob
import os
import sys
import time

import cv2
import numpy as np
from scipy.ndimage import correlate

import isp_ref as R
from data_common import DATA, REPORTS
from gate import write_gate

RNG = np.random.default_rng(20261204)
PHASES = ["RGGB", "GRBG", "GBRG", "BGGR"]
CV_NEW = {p: getattr(cv2, f"COLOR_Bayer{p}2RGB") for p in PHASES}
# OpenCV's legacy names describe the 2x2 block starting at (1,1): RGGB <-> BG, etc.
CV_LEGACY = {"RGGB": cv2.COLOR_BayerBG2RGB, "GRBG": cv2.COLOR_BayerGB2RGB,
             "GBRG": cv2.COLOR_BayerGR2RGB, "BGGR": cv2.COLOR_BayerRG2RGB}
MD = []


def md(s=""):
    MD.append(s)


def cfg_for(h, w, phase, mode):
    c = R.default_cfg(w, h)
    c["CFA_PHASE"], c["DEMOSAIC_MODE"] = phase, mode
    return c


def real_frames(n=4):
    """A few 12-bit real crops (or synthetic if SYNTHETIC_ONLY) as (name, int64 raw-after-BLC 12-bit)."""
    out = []
    # one crop per (capture, phase) step so different captures and phases are covered
    js = sorted(glob.glob(os.path.join(DATA, "real_*_640x480_*.json")))[::3][:n]
    if not js:
        from gate import synthetic_only
        if not synthetic_only():
            raise FileNotFoundError("no real 640x480 crops in build/data and no build/data/SYNTHETIC_ONLY flag "
                                    "(run make data)")
        js = sorted(glob.glob(os.path.join(DATA, "syn_*_640x480_*.json")))[:n]
    import raw_synth as S
    for j in js:
        raw, cfg, rec, _ = S.load_frame(j)
        out.append((rec["name"], R.stage_blc(raw, cfg), rec["phase"]))
    return out


# --------------------------------------------------------------------------
# (a) bilinear demosaic vs OpenCV
# --------------------------------------------------------------------------
def check_demosaic():
    md("## (a) Bilinear demosaic vs `cv2.cvtColor(COLOR_Bayer*2RGB)`")
    md("")
    md("Interior only (1-pixel border excluded: OpenCV's border handling differs). Golden = "
       "`stage_demosaic` with DEMOSAIC_MODE=1.  Legacy aliases (`COLOR_BayerBG2RGB` = RGGB, "
       "`GB` = GRBG, `GR` = GBRG, `RG` = BGGR) must produce identical output.")
    md("")
    md("| data | depth | frames x phases | pixels compared | mismatches | legacy alias diffs |")
    md("|---|---|---|---|---|---|")
    tot_mm = tot_alias = tot_px = 0
    sets = []
    for depth, dt, vmax in (("uint8", np.uint8, 255), ("10-bit in uint16", np.uint16, 1023),
                            ("16-bit", np.uint16, 65535)):
        rnd = [RNG.integers(0, vmax + 1, size=s) for s in ((48, 64), (29, 37), (120, 160), (7, 6))]
        sets.append(("random", depth, dt, rnd))
        real = []
        for _, b12, _ in real_frames(2):
            if vmax == 255:
                real.append(b12 >> 4)
            elif vmax == 1023:
                real.append(b12 >> 2)
            else:
                real.append(b12 << 4 | (b12 >> 8))
        sets.append(("real" if glob.glob(os.path.join(DATA, "real_*")) else "synthetic", depth, dt, real))
    for kind, depth, dt, imgs in sets:
        mm = alias = px = 0
        for img in imgs:
            img = np.asarray(img, dtype=np.int64)
            h, w = img.shape
            for ph, pn in enumerate(PHASES):
                g = R.stage_demosaic(img, cfg_for(h, w, ph, 1))          # (3,H,W)
                src = img.astype(dt)
                cv = cv2.cvtColor(src, CV_NEW[pn]).astype(np.int64)    # (H,W,3) RGB
                cl = cv2.cvtColor(src, CV_LEGACY[pn]).astype(np.int64)
                alias += int((cv != cl).sum())
                gi = g[:, 1:-1, 1:-1].transpose(1, 2, 0)
                ci = cv[1:-1, 1:-1]
                mm += int((gi != ci).sum())
                px += gi.size
        md(f"| {kind} | {depth} | {len(imgs)} x 4 | {px} | {mm} | {alias} |")
        tot_mm += mm
        tot_alias += alias
        tot_px += px
    ok = tot_mm == 0 and tot_alias == 0
    md("")
    md(f"**Result: {'PASS' if ok else 'FAIL'}** — {tot_mm} mismatching samples of {tot_px}; "
       f"{tot_alias} alias differences.")
    md("")
    write_gate("oracle_demosaic", ok, dict(samples=tot_px, mismatches=tot_mm, alias_diffs=tot_alias),
               f"{tot_mm} mismatches / {tot_px} samples vs cv2 bilinear (u8/u10/u16, 4 phases)")
    return ok


# --------------------------------------------------------------------------
# (b) CSC vs OpenCV on all 2^24 colours
# --------------------------------------------------------------------------
def check_csc():
    md("## (b) CSC vs `cv2.cvtColor(COLOR_RGB2YCrCb)` on all 16,777,216 colours")
    md("")
    v = np.arange(1 << 24, dtype=np.uint32)
    rgb8 = np.stack([(v >> 16) & 255, (v >> 8) & 255, v & 255], -1).astype(np.uint8).reshape(4096, 4096, 3)
    cv = cv2.cvtColor(rgb8, cv2.COLOR_RGB2YCrCb).reshape(-1, 3)
    mism = [0, 0, 0]
    maxd = 0
    for c0 in range(0, 1 << 24, 1 << 20):
        sl = slice(c0, c0 + (1 << 20))
        r, g, b = (rgb8.reshape(-1, 3)[sl, i].astype(np.int64) for i in range(3))
        cfg = R.default_cfg(1 << 10, 1 << 10)
        out = R.stage_csc(np.stack([r, g, b]).reshape(3, 1024, 1024), cfg).reshape(3, -1)
        for i in range(3):
            d = out[i] - cv[sl, i].astype(np.int64)
            mism[i] += int((d != 0).sum())
            maxd = max(maxd, int(np.abs(d).max()))
    ok = sum(mism) == 0
    md(f"Mismatches Y / Cr / Cb: {mism[0]} / {mism[1]} / {mism[2]} (max |diff| {maxd}). "
       f"**{'PASS' if ok else 'FAIL'}**")
    md("")
    write_gate("oracle_csc", ok, dict(colours=1 << 24, mism_y=mism[0], mism_cr=mism[1], mism_cb=mism[2], max_abs=maxd),
               f"{sum(mism)} mismatches over 2^24 colours vs cv2 RGB2YCrCb")
    return ok


# --------------------------------------------------------------------------
# (c) MHC vs own float implementation and colour_demosaicing
# --------------------------------------------------------------------------
# Malvar, He, Cutler, "High-quality linear interpolation for demosaicing of
# Bayer-patterned color images", ICASSP 2004, Fig. 2 (all kernels x 1/8).
K_G_AT_RB = np.array([[0, 0, -1, 0, 0], [0, 0, 2, 0, 0], [-1, 2, 4, 2, -1], [0, 0, 2, 0, 0], [0, 0, -1, 0, 0]]) / 8.0
K_RB_AT_G_ROW = np.array([[0, 0, .5, 0, 0], [0, -1, 0, -1, 0], [-1, 4, 5, 4, -1], [0, -1, 0, -1, 0], [0, 0, .5, 0, 0]]) / 8.0
K_RB_AT_G_COL = K_RB_AT_G_ROW.T.copy()
K_RB_AT_BR = np.array([[0, 0, -1.5, 0, 0], [0, 2, 0, 2, 0], [-1.5, 0, 6, 0, -1.5], [0, 2, 0, 2, 0], [0, 0, -1.5, 0, 0]]) / 8.0


def mhc_float(cfa, phase):
    """Own float MHC: returns (3,H,W) float64, unclamped.  'mirror' = reflect-101."""
    f = cfa.astype(np.float64)
    h, w = f.shape
    y = np.arange(h)[:, None]
    x = np.arange(w)[None, :]
    ry = (y & 1) ^ (phase >> 1)
    rx = (x & 1) ^ (phase & 1)
    isR = (ry == 0) & (rx == 0)
    isB = (ry == 1) & (rx == 1)
    isGr = (ry == 0) & (rx == 1)      # G on an R row: R neighbours left/right
    isGb = (ry == 1) & (rx == 0)      # G on a B row: B neighbours left/right
    c = lambda k: correlate(f, k, mode="mirror")  # noqa: E731
    g_rb, hrow, vcol, diag = c(K_G_AT_RB), c(K_RB_AT_G_ROW), c(K_RB_AT_G_COL), c(K_RB_AT_BR)
    Rr = np.where(isR, f, np.where(isGr, hrow, np.where(isGb, vcol, diag)))
    Gg = np.where(isR | isB, g_rb, f)
    Bb = np.where(isB, f, np.where(isGb, hrow, np.where(isGr, vcol, diag)))
    return np.stack([Rr, Gg, Bb])


def check_mhc():
    md("## (c) MHC integer golden vs float Malvar-He-Cutler")
    md("")
    md("Own float MHC from the paper's Fig. 2 kernels (scipy `correlate`, mode `mirror` = reflect-101), "
       "clamped to [0, 4095] like the golden, rounded half-up.  Interior = 2-pixel border excluded. "
       "Requirement: |golden - float| <= 1 everywhere and exact wherever the float value is not "
       "within 1e-9 of a .5 tie.  Second opinion: `colour_demosaicing.demosaicing_CFA_Bayer_Malvar2004` "
       "(float, *no* clipping, `scipy.ndimage.convolve(mode='mirror')`, kernels identical up to the 1/8 "
       "scale); we clamp its output to [0, 4095] before comparing.")
    md("")
    from colour_demosaicing import demosaicing_CFA_Bayer_Malvar2004 as cd_mhc
    frames = [("random u12", RNG.integers(0, 4096, size=(48, 64))),
              ("random u12", RNG.integers(0, 4096, size=(121, 163))),
              ("ramp-ish u12", (np.add.outer(np.arange(96) * 20, np.arange(128) * 13) % 4096))]
    from gate import synthetic_only
    reals = real_frames(4)
    n_real = sum(1 for n, _, _ in reals if n.startswith(("real_", "icarus_real_")))
    frames += [(n, b, None) for n, b, _ in reals]
    md("| frame | phase | interior samples | ties | max abs(golden-own) | non-tie mismatches | "
       "max abs(golden-colour) | frac within 1 LSB (colour) |")
    md("|---|---|---|---|---|---|---|---|")
    tot = dict(samples=0, ties=0, nontie_mm=0, max_own=0, max_cd=0.0, cd_within=0)
    for fr in frames:
        name, img = fr[0], np.asarray(fr[1], dtype=np.int64)
        h, w = img.shape
        for ph in range(4):
            g = R.stage_demosaic(img, cfg_for(h, w, ph, 0))[:, 2:-2, 2:-2]
            fl = np.clip(mhc_float(img, ph), 0, 4095)[:, 2:-2, 2:-2]
            frac = fl - np.floor(fl)
            tie = np.abs(frac - 0.5) < 1e-9
            ref = np.floor(fl + 0.5)
            d = g - ref
            nt_mm = int(((d != 0) & ~tie).sum())
            mx = int(np.abs(g - np.rint(fl)).max())
            mx = max(mx, int(np.abs(d).max()))
            cd = cd_mhc(img.astype(np.float64), PHASES[ph]).transpose(2, 0, 1)
            cd = np.clip(cd, 0, 4095)[:, 2:-2, 2:-2]
            dcd = np.abs(g - cd)
            within = int((dcd <= 1.0 + 1e-9).sum())
            md(f"| {name} {w}x{h} | {PHASES[ph]} | {g.size} | {int(tie.sum())} | {mx} | {nt_mm} | "
               f"{dcd.max():.4f} | {within / g.size:.6f} |")
            tot["samples"] += g.size
            tot["ties"] += int(tie.sum())
            tot["nontie_mm"] += nt_mm
            tot["max_own"] = max(tot["max_own"], mx)
            tot["max_cd"] = max(tot["max_cd"], float(dcd.max()))
            tot["cd_within"] += within
    ok = tot["nontie_mm"] == 0 and tot["max_own"] <= 1 and tot["cd_within"] == tot["samples"]
    tot["real_frames"] = n_real
    tot["synthetic_only"] = synthetic_only()
    ok = ok and (n_real >= 1 or tot["synthetic_only"])
    tot["cd_frac_within_1"] = tot["cd_within"] / tot["samples"]
    md("")
    md(f"**Result: {'PASS' if ok else 'FAIL'}** — {tot['samples']} samples, {tot['ties']} exact .5 ties "
       f"(golden rounds them up, as `(k+8)>>4` must), {tot['nontie_mm']} non-tie mismatches, "
       f"max |golden-own float| {tot['max_own']}; colour_demosaicing max |diff| {tot['max_cd']:.4f}, "
       f"fraction within 1 LSB {tot['cd_frac_within_1']:.6f}.")
    md("")
    write_gate("oracle_mhc", ok, tot, f"{tot['nontie_mm']} non-tie mismatches, {tot['ties']} ties, "
               f"colour_demosaicing max diff {tot['max_cd']:.3f}, {n_real} real crops"
               + (" (synthetic-only: real crops absent)" if n_real == 0 and tot["synthetic_only"] else ""))
    return ok


# --------------------------------------------------------------------------
# (d) window semantics
# --------------------------------------------------------------------------
def my_reflect(i, n):
    """Independent reflect-101 by repeated folding."""
    while i < 0 or i >= n:
        if i < 0:
            i = -i
        if i >= n:
            i = 2 * (n - 1) - i
    return i


def check_window():
    md("## (d) Window semantics (reflect-101)")
    md("")
    bad_idx = bad_win = bad_par = 0
    n_frames = 0
    for n in range(2, 12):
        ref = np.pad(np.arange(n), 2, mode="reflect")
        for k, i in enumerate(range(-2, n + 2)):
            a, b, c = R.reflect101_index(i, n), int(ref[k]), my_reflect(i, n)
            bad_idx += (a != b) + (a != c)
            bad_par += (a & 1) != (i & 1)
    for h in range(2, 10):
        for w in range(2, 8):
            n_frames += 1
            img = RNG.integers(0, 4096, size=(h, w)).astype(np.int64)
            win = R.Win5(img)
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    exp = np.array([[img[my_reflect(y + dy, h), my_reflect(x + dx, w)] for x in range(w)]
                                    for y in range(h)])
                    bad_win += int((win(dy, dx) != exp).sum())
    ok = bad_idx == 0 and bad_win == 0 and bad_par == 0
    md(f"`reflect101_index` vs `np.pad(mode='reflect')` vs an independent fold loop for N = 2..11, "
       f"i = -2..N+1: {bad_idx} disagreements; CFA parity violations: {bad_par}. `Win5` taps vs a "
       f"per-pixel loop on all {n_frames} frames 2x2..9x7 (25 taps each): {bad_win} mismatches. "
       f"(N=2: index -2 -> {R.reflect101_index(-2, 2)}, 3 -> {R.reflect101_index(3, 2)}.) "
       f"**{'PASS' if ok else 'FAIL'}**")
    md("")
    write_gate("oracle_window", ok, dict(index_disagreements=bad_idx, parity_violations=bad_par,
                                         window_mismatches=bad_win, frames=n_frames),
               f"{bad_idx + bad_win + bad_par} disagreements on 2x2..9x7")
    return ok


# --------------------------------------------------------------------------
# (e) + (f) per-stage loops and gamma LUT
# --------------------------------------------------------------------------
def loop_dpc(img, t, phase_unused=None):
    h, w = img.shape
    out = img.copy()
    fire = np.zeros_like(img, dtype=bool)
    for y in range(h):
        for x in range(w):
            px = lambda dy, dx: int(img[my_reflect(y + dy, h), my_reflect(x + dx, w)])  # noqa: E731
            nb = [px(dy, dx) for dy in (-2, 0, 2) for dx in (-2, 0, 2) if (dy, dx) != (0, 0)]
            c = int(img[y, x])
            if c > max(nb) + t or c < min(nb) - t:
                o = sorted([px(-2, 0), px(2, 0), px(0, -2), px(0, 2)])
                out[y, x] = (o[1] + o[2] + 1) // 2
                fire[y, x] = True
    return out, fire


def colour_at(y, x, phase):
    ry = (y & 1) ^ (phase >> 1)
    rx = (x & 1) ^ (phase & 1)
    return [0, 1, 1, 2][ry * 2 + rx]


def check_stages():
    md("## (e) DPC / BLC / WB / CCM / gamma / AWB-stats vs straightforward per-pixel loops")
    md("")
    md("| stage | cases | samples | mismatches |")
    md("|---|---|---|---|")
    res = {}

    def row(name, cases, n, mm):
        res[name] = dict(cases=cases, samples=n, mismatches=mm)
        md(f"| {name} | {cases} | {n} | {mm} |")

    # DPC
    n = mm = cases = 0
    for (h, w) in ((2, 2), (5, 7), (12, 16), (24, 20)):
        for t in (0, 16, 256, 1024):
            base = RNG.normal(1500, 60, size=(h, w)).round().clip(0, 4095).astype(np.int64)
            k = max(1, h * w // 20)
            ii = RNG.choice(h * w, k, replace=False)
            base.flat[ii] = RNG.choice([0, 4095, 3000, 200], size=k)
            for img in (base, RNG.integers(0, 4096, size=(h, w)).astype(np.int64)):
                cfg = R.default_cfg(w, h)
                cfg["DPC_T"] = t
                go, gf = R.stage_dpc(img, cfg, return_fire=True)
                lo, lf = loop_dpc(img, t)
                mm += int((go != lo).sum() + (gf != lf).sum())
                n += img.size
                cases += 1
    row("DPC (out + fire map)", cases, n, mm)
    # BLC
    n = mm = cases = 0
    for rb in (10, 12):
        for byp in (0, 1):
            h, w = 9, 11
            raw = RNG.integers(0, 1 << 16, size=(h, w)).astype(np.int64)
            cfg = R.default_cfg(w, h)
            cfg.update(RAW_BITS=rb, BL=[int(v) for v in RNG.integers(0, 300, 4)])
            cfg["BYPASS"] = dict(cfg["BYPASS"], blc=byp)
            g = R.stage_blc(raw, cfg)
            for y in range(h):
                for x in range(w):
                    v = int(raw[y, x]) % (1 << rb)
                    e = v << (12 - rb) if byp else max(v - cfg["BL"][(y % 2) * 2 + x % 2], 0) * (1 << (12 - rb))
                    mm += int(g[y, x] != e)
                    n += 1
            cases += 1
    row("BLC (RAW10/12, bypass)", cases, n, mm)
    # WB
    n = mm = cases = 0
    for ph in range(4):
        h, w = 6, 8
        img = RNG.integers(0, 4096, size=(h, w)).astype(np.int64)
        cfg = R.default_cfg(w, h)
        cfg.update(CFA_PHASE=ph, WB_GAIN=[int(v) for v in RNG.integers(0, 4096, 3)])
        g = R.stage_wb(img, cfg)
        for y in range(h):
            for x in range(w):
                e = min(4095, (int(img[y, x]) * cfg["WB_GAIN"][colour_at(y, x, ph)] + 128) // 256)
                mm += int(g[y, x] != e)
                n += 1
        cases += 1
    row("WB", cases, n, mm)
    # CCM
    n = mm = cases = 0
    for trial in range(6):
        h, w = 5, 6
        rgb = RNG.integers(0, 4096, size=(3, h, w)).astype(np.int64)
        cfg = R.default_cfg(w, h)
        cfg["CCM"] = [int(v) for v in RNG.integers(-32768, 32768, 9)] if trial else [1690, -484, -182, -246, 1442, -172, 30, -476, 1470]
        g = R.stage_ccm(rgb, cfg)
        for y in range(h):
            for x in range(w):
                for i in range(3):
                    s = sum(cfg["CCM"][3 * i + j] * int(rgb[j, y, x]) for j in range(3))
                    e = min(4095, max(0, (s + 512) // 1024))   # // == arithmetic shift (floor)
                    mm += int(g[i, y, x] != e)
                    n += 1
        cases += 1
    row("CCM (random s16)", cases, n, mm)
    # gamma
    lut = R.srgb_gamma_lut()
    rgb = np.stack([np.arange(4096)] * 3).reshape(3, 64, 64).astype(np.int64)
    g = R.stage_gamma(rgb, R.default_cfg(64, 64))
    mm = sum(int(g[i].flat[v] != lut[v]) for i in range(3) for v in range(4096))
    row("gamma (LUT lookup)", 1, 3 * 4096, mm)
    # AWB stats
    n = mm = 0
    for ph in range(4):
        h, w = 10, 12
        img = RNG.integers(0, 4096, size=(h, w)).astype(np.int64)
        cfg = R.default_cfg(w, h)
        cfg["CFA_PHASE"] = ph
        st = R.stage_awb_stats(img, cfg)
        s, c = [0, 0, 0], [0, 0, 0]
        for y in range(h):
            for x in range(w):
                v = int(img[y, x])
                if cfg["AWB_DARK_THR"] < v < cfg["AWB_SAT_THR"]:
                    k = colour_at(y, x, ph)
                    s[k] += v
                    c[k] += 1
        mm += int(s != st["SUM"]) + int(c != st["CNT"])
        n += 6
    row("AWB stats", 4, n, mm)
    # (f) gamma LUT vs float formula
    i = np.arange(4096)
    fl = 255.0 * R.srgb_oetf(i / 4095.0)
    gd = float(np.abs(lut - fl).max())
    mono = bool(np.all(np.diff(lut) >= 0))
    md("")
    md("## (f) sRGB gamma LUT vs float formula")
    md("")
    md(f"max |LUT[i] - 255*oetf(i/4095)| = {gd:.6f} (limit 0.5 + 1e-9); monotonic: {mono}; "
       f"LUT[0] = {lut[0]}, LUT[4095] = {lut[4095]}.")
    md("")
    tot_mm = sum(v["mismatches"] for v in res.values())
    ok = tot_mm == 0 and gd <= 0.5 + 1e-9 and mono
    res["gamma_lut_max_abs_err"] = gd
    write_gate("oracle_stages", ok, res, f"{tot_mm} loop mismatches; gamma LUT max err {gd:.4f}")
    md(f"**oracle_stages: {'PASS' if ok else 'FAIL'}**")
    md("")
    return ok


def main():
    t0 = time.time()
    md("# External-oracle checks of the golden model")
    md("")
    md(f"Generated by `scripts/oracle_checks.py` ({time.strftime('%Y-%m-%d %H:%M')}); "
       f"OpenCV {cv2.__version__}, NumPy {np.__version__}.")
    md("")
    oks = [check_window(), check_demosaic(), check_csc(), check_mhc(), check_stages()]
    md(f"_Runtime: {time.time() - t0:.1f} s_")
    os.makedirs(REPORTS, exist_ok=True)
    open(os.path.join(REPORTS, "oracle_checks.md"), "w").write("\n".join(MD) + "\n")
    print(f"oracle_checks: {'PASS' if all(oks) else 'FAIL'} in {time.time() - t0:.1f} s")
    return 0 if all(oks) else 1


if __name__ == "__main__":
    sys.exit(main())
