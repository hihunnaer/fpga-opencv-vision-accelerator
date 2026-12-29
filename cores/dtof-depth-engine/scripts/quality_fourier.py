"""Fourier-mode (stretch 2, spec §4.F) section of the quality report. Imported by scripts/quality.py
(--fourier build/fourier); reported, never gated (the frozen gates are evaluated in histogram mode).

Compares, on the existing simulated data sets (same event streams):
  * full histogram   : RTL output of the default run (build/data/*.s0.out, histogram mode)
  * Fourier RTL K=8  : RTL output with CTRL = 2 (build/fourier/*.s0.out), bit-exact to the golden
  * Fourier int K    : the integer golden decode (golden/dtof_ref.py) with K = 4 / 16 / 32 harmonics
                       (what other values of the FOURIER_K design choice would give; not built in RTL)
  * float compressive: exact (float) Fourier coefficients of the same binned photons, global argmax of
                       the band-limited correlation over all B bins, float 3-point parabola (circular)
Errors in TDC bins (37.5 mm), outlier = |err| > 10 bins, as in the rest of reports/quality.md.
"""
from __future__ import annotations

import json
import math
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "golden"), os.path.join(ROOT, "scripts")]
import dtof_ref as golden  # noqa: E402
from gen_fourier_cases import fourier_host_regs  # noqa: E402

MMB = 37.5
OUT = 10.0
K_SWEEP = (4, 8, 16, 32)
W_ACC = 24


def r4(x):
    return None if x is None else round(float(x), 4)


def photons(prefix):
    """(pixel index, tdc) of every photon of a single-frame .evt, and the pixel count."""
    evt = np.fromfile(prefix + ".evt", "<u2").astype(np.int64)
    last = (evt >> 14) & 1
    hp = (evt >> 15) & 1
    pix = np.concatenate(([0], np.cumsum(last)[:-1])).astype(np.int64)
    m = hp == 1
    return pix[m], (evt & 0x3FF)[m], int(last.sum())


def words(prefix, ext):
    w = np.fromfile(prefix + ext, "<u8")
    return dict(depth=(w & np.uint64(0xFFFF)).astype(np.int64), valid=((w >> np.uint64(31)) & np.uint64(1)).astype(bool))


def stats(err, valid=None):
    err = np.asarray(err, float)
    out = np.abs(err) > OUT
    inl = err[~out]
    d = dict(n=int(err.size), outlier=r4(out.mean()), mae=r4(np.abs(inl).mean()) if inl.size else None,
             bias=r4(inl.mean()) if inl.size else None, std=r4(inl.std()) if inl.size > 1 else None)
    if valid is not None:
        d["valid"] = r4(np.asarray(valid, bool).mean())
    return d


def float_compressive(pix, tdc, n, K=8, L=10):
    """Float Fourier coefficients of the binned photons, global argmax over B bins, circular parabola.
    Returns the position in bins (same convention as the integer engine: depth = pos*37.5 mm + OFF)."""
    B = 1 << L
    b = (tdc >> (10 - L)).astype(float)
    k = np.arange(1, K + 1)
    ang = 2 * np.pi * np.outer(b, k) / B
    C = np.zeros((n, K))
    S = np.zeros((n, K))
    np.add.at(C, pix, np.cos(ang))
    np.add.at(S, pix, np.sin(ang))
    t = np.arange(B)
    at = 2 * np.pi * np.outer(k, t) / B
    R = C @ np.cos(at) + S @ np.sin(at)
    c = np.argmax(R, axis=1)
    r = np.arange(n)
    ym, y0, yp = R[r, (c - 1) % B], R[r, c], R[r, (c + 1) % B]
    den = ym - 2 * y0 + yp
    fr = np.where(den != 0, 0.5 * (ym - yp) / np.where(den == 0, 1, den), 0.0)
    return c + np.clip(fr, -0.5, 0.5)


def int_decode(pix, tdc, n, regs, K, lambda_b, shots, cs_hist):
    """Integer golden Fourier decode with K harmonics and the §4.F host policy scaled to K."""
    tdet, cs = fourier_host_regs(lambda_b, shots, cs_hist, 10.0, K)
    L = 10
    C, S, nph = golden.fourier_coefs(pix.astype(np.int64), (tdc >> (10 - L)).astype(np.int64), n, L, K)
    off = regs["OFFSET_MM"] - 0x10000 if regs["OFFSET_MM"] >= 0x8000 else regs["OFFSET_MM"]
    e = golden.Eff(1, 1, L, (0, 0, 0, 0), tdet, regs["MM_PER_BIN"], off, cs, 0, 0, 0, 1)
    d = golden.fourier_decode(C, S, nph, e, K)
    return d["depth"].astype(np.int64), d["valid"].astype(bool)


def memory_table():
    rows = [dict(scheme="full histogram (this engine's banks)", K=None, bits=16 * 1024, note="B = 1024 bins x u16")]
    for K in K_SWEEP:
        rows.append(dict(scheme=f"compressive, K = {K}", K=K, bits=2 * K * W_ACC + 14,
                         note=f"2K x s{W_ACC} (C_k, S_k) + u14 photon counter{' — built in RTL' if K == golden.FK else ''}"))
    for r in rows:
        r["ratio"] = r4(16 * 1024 / r["bits"])
    # accumulator width needed for N photons per pixel without wrap: ceil(log2(N * 1023 + 1)) + 1 (sign)
    wneed = {n: int(math.ceil(math.log2(n * 1023 + 1))) + 1 for n in (1000, 8192, 65535)}
    return dict(rows=rows, w_needed=wneed)


def compute_fourier(man_f, fourier_dir, manifest, data_dir, verify_rtl):
    vf = verify_rtl(man_f, fourier_dir)
    fc = {(c["set"], c["name"]): c for c in man_f["cases"]}
    F = dict(source=os.path.relpath(fourier_dir, ROOT), sets=sorted({c["set"] for c in man_f["cases"]}),
             K_rtl=golden.FK, verify=vf, memory=memory_table())

    def pre(d, c):
        return os.path.join(d, c["set"], c["name"])

    def case_rows(set_name, with_sweep):
        rows = []
        for c in manifest["cases"]:
            if c["set"] != set_name or (set_name, c["name"]) not in fc:
                continue
            ph = pre(data_dir, c)
            meta = json.load(open(ph + ".meta.json"))
            fr = meta["frame_info"][0]
            gt = np.load(ph + ".depth.npy").ravel().astype(np.float64)
            z = np.load(ph + ".npz")
            ls = z["lambda_s_0"].ravel().astype(np.float64)
            hist = words(ph, ".s0.out")
            four = words(pre(fourier_dir, c), ".s0.out")
            pix, tdc, n = photons(ph)
            row = dict(case=c["name"], lambda_b=c["lambda_b"], shots=c["shots"], lambda_s=r4(np.median(ls)),
                       sbr=r4(np.median(ls) / c["lambda_b"]), photons_per_px=r4(pix.size / n),
                       hist=stats((hist["depth"] - gt) / MMB, hist["valid"]),
                       fourier_rtl=stats((four["depth"] - gt) / MMB, four["valid"]))
            if with_sweep:
                pos = float_compressive(pix, tdc, n)
                row["float_k8"] = stats((pos * MMB + 19.0 - gt) / MMB)
                for K in K_SWEEP:
                    if K == golden.FK:
                        continue
                    dep, val = int_decode(pix, tdc, n, fr["regs"], K, float(fr["lambda_b"]), int(fr["shots"]),
                                          int(fr["regs"]["CONF_SHIFT"]))
                    row[f"int_k{K}"] = stats((dep - gt) / MMB, val)
            rows.append(row)
        return rows

    F["crlb"] = sorted(case_rows("crlb", True), key=lambda r: (r["lambda_b"], r["lambda_s"]))
    F["emerge"] = sorted(case_rows("emerge", True), key=lambda r: r["shots"])
    # pile-up sweep: bias per lambda_s level (one row of 64 px each)
    pc = next((c for c in manifest["cases"] if c["set"] == "pileup"), None)
    if pc is not None and ("pileup", pc["name"]) in fc:
        ph = pre(data_dir, pc)
        meta = json.load(open(ph + ".meta.json"))
        gt = np.load(ph + ".depth.npy").ravel().astype(np.float64)
        hist = words(ph, ".s0.out")
        four = words(pre(fourier_dir, pc), ".s0.out")
        pix, tdc, n = photons(ph)
        pos = float_compressive(pix, tdc, n)
        W = pc["W"]
        rows = []
        for i, lam in enumerate(meta["rows_lambda_s"]):
            sl = slice(i * W, (i + 1) * W)
            rows.append(dict(lambda_s=float(lam), hist=stats(((hist["depth"] - gt) / MMB)[sl]),
                             fourier_rtl=stats(((four["depth"] - gt) / MMB)[sl]),
                             float_k8=stats(((pos * MMB + 19.0 - gt) / MMB)[sl])))
        F["pileup"] = rows
    # scenes (headline): per shots x ambient, all pixels and window SBR >= 0.3
    sc = []
    by = {}
    for c in manifest["cases"]:
        if c["set"] != "headline" or ("headline", c["name"]) not in fc:
            continue
        ph = pre(data_dir, c)
        gt = np.load(ph + ".depth.npy").ravel().astype(np.float64)
        ls = np.load(ph + ".npz")["lambda_s_0"].ravel().astype(np.float64)
        hist = words(ph, ".s0.out")
        four = words(pre(fourier_dir, c), ".s0.out")
        e = by.setdefault((c["shots"], c["lambda_b"]), dict(eh=[], ef=[], vh=[], vf=[], sbr=[]))
        e["eh"].append((hist["depth"] - gt) / MMB)
        e["ef"].append((four["depth"] - gt) / MMB)
        e["vh"].append(hist["valid"])
        e["vf"].append(four["valid"])
        e["sbr"].append(ls / c["lambda_b"])
    for (n, lb), e in sorted(by.items()):
        S = np.concatenate(e["sbr"])
        for rule, m in (("all", np.ones(S.size, bool)), ("SBR >= 0.3", S >= 0.3)):
            sc.append(dict(shots=n, ambient=lb, rule=rule, pixels=int(m.sum()),
                           hist=stats(np.concatenate(e["eh"])[m], np.concatenate(e["vh"])[m]),
                           fourier_rtl=stats(np.concatenate(e["ef"])[m], np.concatenate(e["vf"])[m])))
    F["headline"] = sc
    return F


def _f(x, pct=False):
    if x is None:
        return "–"
    return f"{100 * x:.1f} %" if pct else f"{x:.3f}"


def fourier_figure(F, img_dir, style, colors):
    plt = style()
    C1, C2, C3, C4, INK2 = colors
    fig, axs = plt.subplots(1, 2, figsize=(11, 4))
    for a, lb in zip(axs, sorted({r["lambda_b"] for r in F["crlb"]})):
        rr = [r for r in F["crlb"] if r["lambda_b"] == lb]
        x = [r["lambda_s"] for r in rr]
        for key, lab, col, mk in (("hist", "full histogram (RTL)", C1, "o"), ("fourier_rtl", "Fourier K=8 (RTL)", C2, "D"),
                                  ("float_k8", "float compressive K=8", C3, "s"), ("int_k16", "integer K=16 (golden)", C4, "^")):
            a.plot(x, [r[key]["outlier"] for r in rr], color=col, marker=mk, label=lab)
        a.set_xscale("log")
        a.set_xlabel("signal photons per shot lambda_s")
        a.set_ylabel("outlier rate (|err| > 10 bins)")
        a.set_title(f"flat wall, ambient {lb:g}/shot, 1000 shots")
        a.legend(fontsize=7)
    os.makedirs(img_dir, exist_ok=True)
    fig.savefig(os.path.join(img_dir, "fourier_vs_hist_crlb.png"))
    plt.close(fig)
    return "docs/img/fourier_vs_hist_crlb.png"


def fourier_report(F):
    v = F["verify"]
    L = ["", "## Compressive Fourier mode (stretch 2; added after the gate freeze — reported, not gated)\n",
         f"RTL run with `CTRL = 2` (FOURIER_EN, spec §4.F, K = {F['K_rtl']} harmonics) and the Fourier host policy "
         f"for T_DET / CONF_SHIFT on the sets {', '.join(F['sets'])} (`{F['source']}`, `scripts/gen_fourier_cases.py`, "
         f"same event streams). All {v['cases']} Fourier cases are byte-identical to the Fourier golden "
         f"(`*.s0.out`/`*.s0.hout` and {v['extra_seed_files']} further seed files). Columns: full histogram = this "
         "engine's histogram mode (RTL); Fourier RTL = K = 8 in RTL; integer K = 4/16/32 = the same integer decode "
         "with another number of harmonics (golden only, not built); float K = 8 = exact coefficients + global "
         "argmax over all 1024 bins + float parabola. Outlier: |err| > 10 bins; MAE / bias over inliers, in bins "
         "(1 bin = 37.5 mm).\n",
         "### Memory per pixel (B = 1024)\n",
         "| scheme | bits / pixel | vs histogram |", "|---|---:|---:|"]
    for r in F["memory"]["rows"]:
        L.append(f"| {r['scheme']} ({r['note']}) | {r['bits']:,} | {r['ratio']:g}x smaller |"
                 if r["K"] else f"| {r['scheme']} ({r['note']}) | {r['bits']:,} | 1x |")
    w = F["memory"]["w_needed"]
    L += ["", "Not like-for-like: the compressive state is exact only up to 8,192 photons per pixel (beyond that the "
          "pixel's word is 0, spec §4.F step 3), whereas the u16 histogram bins saturate individually at 65,535 counts "
          "per bin and never invalidate a pixel. For first-photon data the envelope is 8,192 shots per pixel.",
          f"Coefficient width needed without wrap for N photons per pixel: N = 1000 -> {w[1000]} bit, "
          f"N = 8192 -> {w[8192]} bit (the RTL's s24 = envelope of §4.F step 3), N = 65535 -> {w[65535]} bit. "
          "In this engine the histogram banks are still present (Fourier mode is per frame); the table is the "
          "per-pixel state a compressive-only array would need, which is what scales to many parallel pixels. "
          "RTL storage of the unit: 384 accumulator bits + 14-bit photon counter + 384 bits in the decode register H0 (+ cfg), vs. "
          "2 x 16 Kbit histogram banks.\n",
          "### Flat wall (set `crlb`, 1000 shots): error vs signal level\n",
          "| ambient | lambda_s | SBR | photons/px | outliers: hist / Fourier RTL K=8 / float K=8 / int K=4 / int K=16 / int K=32 | "
          "inlier MAE [bin]: hist / Fourier RTL / float K=8 / int K=16 | valid hist / Fourier |",
          "|---|---|---|---|---|---|---|"]
    for r in F["crlb"]:
        L.append(f"| {r['lambda_b']:g} | {r['lambda_s']:g} | {r['sbr']:g} | {r['photons_per_px']:.0f} | "
                 f"{_f(r['hist']['outlier'], True)} / {_f(r['fourier_rtl']['outlier'], True)} / "
                 f"{_f(r['float_k8']['outlier'], True)} / {_f(r['int_k4']['outlier'], True)} / "
                 f"{_f(r['int_k16']['outlier'], True)} / {_f(r['int_k32']['outlier'], True)} | "
                 f"{_f(r['hist']['mae'])} / {_f(r['fourier_rtl']['mae'])} / {_f(r['float_k8']['mae'])} / "
                 f"{_f(r['int_k16']['mae'])} | {_f(r['hist']['valid'], True)} / {_f(r['fourier_rtl']['valid'], True)} |")
    L += ["", "### Photon count (set `emerge`, headline scene 0, ambient 0.5)\n",
          "| shots | photons/px | outliers: hist / Fourier RTL / float K=8 / int K=16 / int K=32 | inlier MAE: hist / Fourier RTL / float K=8 | valid hist / Fourier |",
          "|---|---|---|---|---|"]
    for r in F["emerge"]:
        L.append(f"| {r['shots']} | {r['photons_per_px']:.0f} | {_f(r['hist']['outlier'], True)} / "
                 f"{_f(r['fourier_rtl']['outlier'], True)} / {_f(r['float_k8']['outlier'], True)} / "
                 f"{_f(r['int_k16']['outlier'], True)} / {_f(r['int_k32']['outlier'], True)} | "
                 f"{_f(r['hist']['mae'])} / {_f(r['fourier_rtl']['mae'])} / {_f(r['float_k8']['mae'])} | "
                 f"{_f(r['hist']['valid'], True)} / {_f(r['fourier_rtl']['valid'], True)} |")
    if F.get("pileup"):
        L += ["", "### Pile-up (set `pileup`, ambient 0.05, 1000 shots): inlier bias [bin] per lambda_s\n",
              "| lambda_s | hist | Fourier RTL | float K=8 | outliers hist / Fourier RTL |", "|---|---|---|---|---|"]
        for r in F["pileup"]:
            L.append(f"| {r['lambda_s']:g} | {_f(r['hist']['bias'])} | {_f(r['fourier_rtl']['bias'])} | "
                     f"{_f(r['float_k8']['bias'])} | {_f(r['hist']['outlier'], True)} / {_f(r['fourier_rtl']['outlier'], True)} |")
    L += ["", "### Scenes (set `headline`): histogram vs Fourier RTL\n",
          "| shots | ambient | pixels | outliers hist / Fourier | inlier MAE hist / Fourier [bin] | valid hist / Fourier |",
          "|---|---|---|---|---|---|"]
    for r in F["headline"]:
        L.append(f"| {r['shots']} | {r['ambient']:g} ({r['rule']}) | {r['pixels']} | {_f(r['hist']['outlier'], True)} / "
                 f"{_f(r['fourier_rtl']['outlier'], True)} | {_f(r['hist']['mae'])} / {_f(r['fourier_rtl']['mae'])} | "
                 f"{_f(r['hist']['valid'], True)} / {_f(r['fourier_rtl']['valid'], True)} |")
    L += ["", "Reading (measured above): for the same outlier rate the K = 8 compressive mode needs roughly 2-5x the "
          "signal of the full histogram (flat wall: hist reaches <= 0.3 % outliers at lambda_s = 0.01 / 0.02 for "
          "ambient 0.05 / 0.5, Fourier K = 8 at 0.02-0.05 / 0.1). Its inlier error is clearly larger: 1.5-6x at "
          "ambient 0.05 and 4-20x at ambient 0.5 on the flat wall, 5-20x on the headline scenes; the shot-limited "
          "precision of a matched filter over 7 bins is not reached by an 8-harmonic band-limited correlation. "
          "K = 16 roughly halves the inlier error and K = 32 brings the outlier rate close to the histogram's, at "
          "2x / 4x the memory (still ~21x / ~11x below the histogram, within the 8,192-photon envelope). The integer RTL decode tracks the float "
          "compressive yardstick (same outlier rates within ~1.6 %-points; inlier MAE within 0.02 bin wherever "
          "outliers are rare). With the host policy of spec §4.F the Fourier valid flag is conservative at moderate "
          "SBR (e.g. 4.6 % valid at ambient 0.5, lambda_s = 0.05, where 96.5 % of the pixels are inliers): the "
          "threshold assumes a uniform background, and the piled-up background has non-zero low harmonics; that "
          "and the circular window are the two systematic effects of first-photon data in this mode. Fourier mode "
          "is a per-frame register choice; the frozen gates are unaffected."]
    return L
