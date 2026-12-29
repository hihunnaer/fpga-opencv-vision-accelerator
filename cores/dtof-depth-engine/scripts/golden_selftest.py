#!/usr/bin/env python3
"""Self-test of the bit-exact golden model (golden/dtof_ref.py).

1. Exhaustive small-operand check of argmax + divider/frac rule + depth + conf against exact Python
   integer / fractions.Fraction math (truncation toward zero, clamp to +-128, den == 0 -> 0).
2. Random large-operand check of the same, and of the matched filter against np.convolve.
3. dtype asserts (int64 internals, u64 / u32 outputs).
4. Cross-check golden vs the float SciPy reference (golden/float_ref.py) on every generated case:
   identical histograms and k (except exact ties), |frac/256 - f| < 1/256, |depth_int - depth_float|
   < 1 + MM/65536 mm, identical valid / conf (with the spec's integer background).
5. Golden CLI round trip on one case (byte-identical to build/data/*.exp).
6. Coates correction (spec §4.2a): exhaustive LNQ (all 65,536 inputs) vs float ln (max error,
   monotonicity), committed RTL ROM == generator output, golden coates() vs an independent scalar
   pure-Python implementation (random + corner histograms), and vs the float Coates yardstick.
Writes reports/golden_selftest.md and reports/json/golden_selftest.json. Exit 1 on any failure.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from fractions import Fraction

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "golden")]
import coates_lut as cl  # noqa: E402
import fourier_lut as fl  # noqa: E402
import dtof_ref as g  # noqa: E402
import float_ref as fr  # noqa: E402
import yardsticks as ys  # noqa: E402

I64 = np.int64
FAIL = []


def check(cond, msg):
    if not cond:
        FAIL.append(msg)
        print("FAIL:", msg)
    return cond


def trunc_div(num: int, den: int) -> int:
    """Spec §4.7 via Fraction: truncation toward zero, clamp [-128, 128], den == 0 -> 0."""
    if den == 0:
        return 0
    q = Fraction(num, den)
    t = int(q)                       # int() of a Fraction truncates toward zero
    return max(-128, min(128, t))


def ref_peak_row(y: list, PC: int, e: g.Eff) -> dict:
    """Pure-Python integer reference of spec §4.4-4.9 for one pixel."""
    B = len(y)
    ymax, k = -1, 0
    for i, v in enumerate(y):
        if v > ymax:
            ymax, k = v, i
    y0 = y[k]
    ym1 = y[k - 1] if k > 0 else 0
    yp1 = y[k + 1] if k < B - 1 else 0
    sumh = e.h[0] + 2 * (e.h[1] + e.h[2] + e.h[3])
    bg = (PC >> e.L) * sumh
    diff = y0 - bg
    valid = 1 if diff > e.T_DET else 0
    frac = trunc_div(256 * (ym1 - yp1), 2 * (ym1 - 2 * y0 + yp1))
    P = (k * 256 + frac) * e.MM
    S = int(Fraction(P, 65536).__floor__())
    depth = max(0, min(65535, S + e.OFF))
    conf = 0 if diff <= 0 else min(diff >> e.CS, 255)
    return dict(k=k, frac=frac, depth=depth, conf=conf, valid=valid,
                word=(valid << 31) | (conf << 16) | depth)


def compare_peak(Y: np.ndarray, PC: np.ndarray, e: g.Eff, tag: str, stride: int = 1) -> int:
    pk = g.peak(Y.astype(I64), PC.astype(I64), e)
    for kname, arr in pk.items():
        check(arr.dtype == I64, f"{tag}: peak()['{kname}'] dtype {arr.dtype} != int64")
    bad = 0
    for r in range(0, Y.shape[0], stride):
        ref = ref_peak_row([int(v) for v in Y[r]], int(PC[r]), e)
        for kk in ("k", "frac", "depth", "conf", "valid", "word"):
            if int(pk[kk][r]) != ref[kk]:
                bad += 1
                if bad <= 5:
                    print(f"  {tag} row {r} y={Y[r][:8].tolist()} {kk}: golden {int(pk[kk][r])} ref {ref[kk]}")
                break
    check(bad == 0, f"{tag}: {bad} mismatching rows")
    return Y.shape[0] // stride


def eff(L=10, h=(255, 155, 35, 3), T=2000, MM=9600, OFF=19, CS=8):
    return g.Eff(W=32, H=24, L=L, h=h, T_DET=T, MM=MM, OFF=OFF, CS=CS, DBG=0)


def unit_tests(rng) -> dict:
    stats = {}
    # (1) exhaustive: all triples 0..N on a B=3 row -> every k position (0, 1, 2), ties, den == 0,
    # frac = +-128 (y0 == neighbour), sign combinations; several MM/OFF incl. clamps.
    N = 40
    a = np.arange(N + 1)
    Y = np.stack(np.meshgrid(a, a, a, indexing="ij"), -1).reshape(-1, 3)
    n = 0
    for (MM, OFF) in ((9600, 19), (65535, -32768), (1, 32767), (0, 0), (38400, -500)):
        n += compare_peak(Y, np.zeros(len(Y), I64), eff(L=4, MM=MM, OFF=OFF), f"exh3 MM={MM} OFF={OFF}")
    stats["exhaustive_triples"] = n
    # frac rule alone over all (num, den) the pipeline can produce from these triples
    fr_cnt = 0
    for t in Y[:: 7]:
        ym1, y0, yp1 = (int(v) for v in t)
        num, den = 256 * (ym1 - yp1), 2 * (ym1 - 2 * y0 + yp1)
        if den != 0:
            q = min(abs(num) // abs(den), 128)
            exp = -q if ((num < 0) != (den < 0)) and num != 0 else q
            check(exp == trunc_div(num, den), f"spec frac rule vs Fraction at {num}/{den}")
            fr_cnt += 1
    stats["frac_rule_pairs"] = fr_cnt
    # (2) random large operands: B = 1024 rows with a random peak triple at a random k (incl. edges),
    # random PC (bg), T_DET, CS, MM, OFF.
    rows = 3000
    Y = rng.integers(0, 1 << 20, size=(rows, 1024)).astype(I64)
    ks = np.concatenate([[0, 1, 1022, 1023], rng.integers(0, 1024, rows - 4)])
    for r, k in enumerate(ks):
        top = int(rng.integers(1 << 22, (1 << 27) - 1))
        Y[r, k] = top
        if k > 0:
            Y[r, k - 1] = int(rng.integers(0, top + 1))
        if k < 1023:
            Y[r, k + 1] = int(rng.integers(0, top + 1))
    for j in range(4):
        e = eff(L=10, T=int(rng.integers(0, 1 << 32)), MM=int(rng.integers(0, 65536)),
                OFF=int(rng.integers(-32768, 32768)), CS=int(rng.integers(0, 32)),
                h=tuple(int(x) for x in rng.integers(0, 256, 4)))
        PC = rng.integers(0, 1 << 20, rows).astype(I64)
        compare_peak(Y, PC, e, f"rand1024 #{j}", stride=1)
    stats["random_rows"] = rows * 4
    # matched filter vs np.convolve (exact in float64 for these magnitudes)
    for j in range(50):
        h = tuple(int(x) for x in rng.integers(0, 256, 4))
        B = int(rng.choice([16, 64, 1024]))
        Hc = rng.integers(0, 65536 if j % 2 else 50, size=(3, B)).astype(I64)
        y = g.matched_filter(Hc, h)
        kern = np.array([h[3], h[2], h[1], h[0], h[1], h[2], h[3]], float)
        for r in range(3):
            ref = np.convolve(Hc[r].astype(float), kern, mode="same")
            check(np.array_equal(y[r], ref.astype(I64)), f"matched_filter vs np.convolve (h={h}, B={B})")
    # histograms saturate at 65535 and PC at 2^20-1
    pix = np.zeros(70000, I64)
    Hc, PC = g.histograms(pix, np.full(70000, 5, I64), 1, 16)
    check(Hc[0, 5] == 65535 and PC[0] == 70000 and Hc.dtype == I64, "histogram saturation")
    _, PC = g.histograms(np.zeros((1 << 20) + 5, I64), np.zeros((1 << 20) + 5, I64), 1, 16)
    check(PC[0] == (1 << 20) - 1, "PC saturation at 2^20-1")
    # stream level: SOF on non-first beat ignored, empty pixel, dtypes
    evt = np.array([0x8000 | 0x2000 | 5, 0x2000 | 0x8000 | 7 | 0x4000, 0x4000, 0x8000 | 9 | 0x4000], np.uint16)
    res = g.run(evt, {0: [(0x08, 3), (0x0C, 1)]})
    check(res.exp.dtype == np.uint64 and res.hexp.dtype == np.uint32, "run() output dtypes")
    check(len(res.exp) == 3 and ((res.exp >> np.uint64(32)) & np.uint64(1)).tolist() == [1, 0, 0],
          "stream: SOF only on first pixel; SOF on non-first beat ignored")
    check(((res.exp >> np.uint64(33)) & np.uint64(1)).tolist() == [0, 0, 1], "stream: TLAST at column W-1")
    stats["checks_failed"] = len(FAIL)
    return stats


def cross_check(manifest) -> dict:
    tot = dict(pixels=0, k_mismatch=0, k_tie=0, frac_viol=0, depth_viol=0, valid_mismatch=0,
               conf_mismatch=0, hist_mismatch=0, word_mismatch=0, max_frac_err=0.0, max_depth_err_mm=0.0,
               valid_bgfloat_diff=0, cases=0)
    for c in manifest["cases"]:
        pre = os.path.join(ROOT, c["prefix"])
        evt = np.fromfile(pre + ".evt", "<u2")
        writes = g.parse_regs(pre + ".regs")
        gr = g.run(evt, writes, keep_detail=True)
        exp_file = np.fromfile(pre + ".exp", "<u8")
        check(np.array_equal(gr.exp, exp_file), f"{c['name']}: golden rerun != stored .exp")
        fl = fr.run_float(evt, writes)
        check(len(fl) == len(gr.detail), f"{c['name']}: segment count")
        for gd, fd in zip(gr.detail, fl):
            n = gd["k"].size
            tot["pixels"] += n
            tot["hist_mismatch"] += int((gd["Hc"] != fd["Hc"].astype(I64)).any(axis=1).sum())
            km = gd["k"] != fd["k"]
            r = np.arange(n)
            tie = km & (gd["y"][r, gd["k"]] == fd["y"][r, fd["k"]])
            tot["k_mismatch"] += int(km.sum())
            tot["k_tie"] += int(tie.sum())
            same = ~km
            ferr = np.abs(gd["frac"][same] / 256.0 - fd["f"][same])
            tot["frac_viol"] += int((ferr >= 1 / 256).sum())
            tot["max_frac_err"] = max(tot["max_frac_err"], float(ferr.max(initial=0)))
            MM = gd["eff"].MM
            unclamped = (fd["depth"] > 0) & (fd["depth"] < 65535)
            derr = np.abs(gd["depth"] - fd["depth"])[same & unclamped]
            tot["depth_viol"] += int((derr >= 1 + MM / 65536).sum())
            tot["max_depth_err_mm"] = max(tot["max_depth_err_mm"], float(derr.max(initial=0)))
            if MM == 9600:
                tot["max_depth_err_mm_mm9600"] = max(tot.get("max_depth_err_mm_mm9600", 0.0),
                                                     float(derr.max(initial=0)))
            tot["valid_mismatch"] += int((gd["valid"].astype(bool) != fd["valid"]).sum())
            tot["conf_mismatch"] += int((gd["conf"] != fd["conf"].astype(I64)).sum())
            tot["valid_bgfloat_diff"] += int((gd["valid"].astype(bool) != fd["valid_bgfloat"]).sum())
        tot["cases"] += 1
    check(tot["hist_mismatch"] == 0, "histograms golden vs float")
    check(tot["k_mismatch"] == tot["k_tie"], f"k mismatches that are not exact ties: {tot['k_mismatch'] - tot['k_tie']}")
    check(tot["frac_viol"] == 0, f"frac outside 1/256 truncation: {tot['frac_viol']}")
    check(tot["depth_viol"] == 0, f"depth outside 1 + MM/65536 mm: {tot['depth_viol']}")
    check(tot["valid_mismatch"] == 0, f"valid mismatches: {tot['valid_mismatch']}")
    check(tot["conf_mismatch"] == 0, f"conf mismatches: {tot['conf_mismatch']}")
    return tot


def cli_roundtrip(manifest) -> bool:
    c = next(c for c in manifest["cases"] if c["set"] == "multiframe")
    pre = os.path.join(ROOT, c["prefix"])
    with tempfile.TemporaryDirectory() as td:
        subprocess.run([sys.executable, os.path.join(ROOT, "golden", "dtof_ref.py"), "--evt", pre + ".evt",
                        "--regs", pre + ".regs", "--exp", f"{td}/x.exp", "--hexp", f"{td}/x.hexp"],
                       check=True, capture_output=True)
        ok = (open(f"{td}/x.exp", "rb").read() == open(pre + ".exp", "rb").read()
              and open(f"{td}/x.hexp", "rb").read() == open(pre + ".hexp", "rb").read())
    check(ok, f"golden CLI round trip on {c['name']}")
    return ok


def lnq_scalar(x: int) -> int:
    """Independent scalar LNQ (spec §4.2a) using only the generator's T / DT / E tables."""
    if x == 0:
        return 0
    e = x.bit_length() - 1
    f = ((x << 15) >> e) - (1 << 15)
    k, r = f >> 7, f & 127
    return cl.E[e] + cl.T[k] + ((cl.DT[k] * r + 64) >> 7)


def coates_scalar(h: list, N: int) -> list:
    out, D = [], N
    for hi in h:
        Dn = max(D - hi, 0)
        lam = lnq_scalar(D) - lnq_scalar(Dn)
        out.append(min((N * lam + (1 << 15)) >> 16, 65535))
        D = Dn
    return out


def coates_tests(rng) -> dict:
    res = {}
    lt = cl.selftest()
    res["lnq"] = lt
    check(lt["monotone"], "LNQ not monotone")
    check(lt["max_abs_err_lsb"] < 2.0, f"LNQ error {lt['max_abs_err_lsb']} LSB >= 2")
    x = np.arange(1 << 16, dtype=I64)
    vv = cl.lnq(x)
    check(all(int(vv[i]) == lnq_scalar(i) for i in range(0, 1 << 16, 7)) and lnq_scalar(65535) == int(vv[-1]),
          "LNQ vectorized != scalar")
    sv = open(os.path.join(ROOT, "rtl", "coates_ln_rom.sv")).read()
    res["rom_matches_generator"] = sv == cl.gen_sv()
    check(res["rom_matches_generator"], "rtl/coates_ln_rom.sv differs from golden/coates_lut.py output")
    # golden coates() vs scalar on random + corner histograms
    rows, n_bins = 0, 0
    for it in range(400):
        B = int(rng.choice([16, 64, 1024]))
        N = int(rng.choice([0, 1, 2, 3, 5, 100, 1000, 4096, 65535, rng.integers(0, 65536)]))
        H = np.zeros((4, B), I64)
        for r in range(4):
            tot = int(rng.integers(0, max(N, 1) * 2 + 3))
            if r == 0:
                tot = min(tot, N)                                   # D never negative
            p = rng.dirichlet(np.ones(B) * float(rng.choice([0.05, 1.0])))
            H[r] = rng.multinomial(tot, p)
        if it % 50 == 0:
            H[0, 0] = N                                             # h = D at bin 0
            H[1, :] = 0; H[1, B - 1] = N                            # D - h = 0 at the last bin
            H[2, 3] = 65535                                         # saturated bin
        H = np.minimum(H, 65535)
        C = g.coates(H, N)
        for r in range(4):
            ref = coates_scalar([int(v) for v in H[r]], N)
            check(C[r].tolist() == ref, f"coates() != scalar (B={B}, N={N}, row {r})")
        rows += 4
        n_bins += 4 * B
    res["scalar_rows"] = rows
    res["scalar_bins"] = n_bins
    # vs the float yardstick on first-photon histograms (bins with D - h > 0 only: the integer rule
    # maps D - h = 0 to ln(2D), the float one to ln(D + 1))
    maxd, maxrel, nb = 0.0, 0.0, 0
    for N in (100, 1000, 10000, 65535):
        for lam in (0.05, 0.5, 2.0, 8.0):
            p = np.full(1024, 0.3 / 1024)
            p[400:405] += lam * np.array([0.06, 0.24, 0.4, 0.24, 0.06])
            # per-shot first arrival among Poisson rates p: geometric thinning
            surv = np.exp(-np.concatenate([[0.0], np.cumsum(p)[:-1]]))
            q = surv * (1 - np.exp(-p))
            Hn = rng.multinomial(N, np.append(q, max(0.0, 1 - q.sum())))[:1024][None, :].astype(I64)
            Ci = g.coates(np.minimum(Hn, 65535), N)[0].astype(float)
            Cf = ys.coates(Hn.astype(float), N)[0]
            D = N - (np.cumsum(Hn[0]) - Hn[0])
            m = (D - Hn[0]) > 0
            Cf = np.minimum(Cf, 65535.0)                            # integer C is u16-saturated
            d = np.abs(Ci - Cf)[m]
            maxd = max(maxd, float(d.max()))
            big = Cf[m] >= 10
            if big.any():
                maxrel = max(maxrel, float((d[big] / Cf[m][big]).max()))
            nb += int(m.sum())
    res["vs_float_bins"] = nb
    res["vs_float_max_abs_diff_counts"] = round(maxd, 4)
    res["vs_float_max_rel_diff_C_ge_10"] = round(maxrel, 6)
    check(maxd <= 1.0 + 65535 * 4 / 65536, f"coates int vs float diff {maxd} counts")
    return res


# ----------------------------------------------------------------------------- Fourier mode (§4.F)
def fourier_scalar(bins: list, L: int, e: g.Eff, K: int = 8) -> int:
    """Independent scalar Python of spec §4.F (plain ints, math.cos via the table only)."""
    from fractions import Fraction
    T = fl.TRIG
    TD = fl.TRIG_D
    s = 10 - L
    B = 1 << L
    C = [0] * (K + 1)
    S = [0] * (K + 1)
    for b in bins:
        p = b << s
        for k in range(1, K + 1):
            C[k] += T[(k * p) % 1024]
            S[k] += T[(k * p - 256) % 1024]
    if len(bins) > 8192:
        return 0

    def R(t):
        ph = t << s
        return sum(C[k] * TD[(k * ph) % 1024] + S[k] * TD[(k * ph - 256) % 1024] for k in range(1, K + 1))
    G = max(B >> (K.bit_length() - 1 + 2), 1)
    c, best = None, None
    for t in range(0, B, G):
        v = R(t)
        if best is None or v > best:
            c, best = t, v
    st = G // 2
    while st >= 1:
        for t in ((c - st) % B, (c + st) % B):
            v = R(t)
            if v > best:
                c, best = t, v
        st //= 2
    y0, ym1, yp1 = best, R((c - 1) % B), R((c + 1) % B)
    num, den = 256 * (ym1 - yp1), 2 * (ym1 - 2 * y0 + yp1)
    frac = 0 if den == 0 else max(-128, min(128, int(Fraction(num, den))))
    P = (c * 256 + frac) * e.MM
    depth = min(max((P >> 16) + e.OFF, 0), 65535)
    Y = y0 >> 15
    valid = int(Y > e.T_DET)
    conf = 0 if Y <= 0 else min(Y >> e.CS, 255)
    return (valid << 31) | (conf << 16) | depth


def fourier_tests(rng) -> dict:
    res = dict(lut=fl.selftest())
    lut = res["lut"]
    check(lut["max_abs_err_cos_lsb"] <= 0.5 and lut["even_symmetry"] and lut["half_wave_antisym"], "Fourier LUT")
    res["rom_matches_generator"] = all(open(os.path.join(ROOT, "rtl", nm + ".sv")).read() == fl.gen_sv(nm)
                                       for nm in ("fourier_rom", "fourier_drom"))
    check(res["rom_matches_generator"], "rtl/fourier_rom.sv / fourier_drom.sv differ from golden/fourier_lut.py output")
    # golden (vectorized) vs scalar on random pixels, incl. empty, single photons at the window edges,
    # ties, the 8192 / 8193 photon overflow boundary and random registers
    n_px = 0
    for trial in range(60):
        L = int(rng.choice((4, 5, 6, 7, 8, 9, 10)))
        B = 1 << L
        pxs = [[], [0], [B - 1], [1] * 3 + [B // 2] * 3]
        for _ in range(6):
            n = int(rng.choice((1, 2, 5, 40, 300)))
            c = rng.uniform(0, B)
            sig = np.clip(np.round(rng.normal(c, 1.0, n)), 0, B - 1).astype(int)
            pxs.append([int(x) for x in np.concatenate([sig, rng.integers(0, B, int(rng.integers(0, 200)))])])
        if trial < 3:
            pxs += [[int(rng.integers(0, B))] * 8192, [int(rng.integers(0, B))] * 8193]
        off = int(rng.integers(-32768, 32768))
        e = g.Eff(1, 1, L, (0, 0, 0, 0), int(rng.integers(0, 1 << 32)) if trial % 2 else int(rng.integers(0, 1 << 22)),
                  int(rng.integers(0, 1 << 16)), off, int(rng.integers(0, 32)), 0, 0, 0, 1)
        pix = np.concatenate([np.full(len(b), i, np.int64) for i, b in enumerate(pxs)]).astype(np.int64)
        bins = np.concatenate([np.array(b, np.int64) for b in pxs]).astype(np.int64)
        C, S, nph = g.fourier_coefs(pix, bins, len(pxs), L)
        w = g.fourier_decode(C, S, nph, e)["word"]
        for i, b in enumerate(pxs):
            ref = fourier_scalar(b, L, e)
            check(int(w[i]) == ref, f"fourier golden != scalar (L={L}, {len(b)} photons): {int(w[i]):#x} vs {ref:#x}")
            n_px += 1
    res["scalar_pixels"] = n_px
    # integer decode vs float compressive (exact cos/sin, global argmax, float parabola) on clean peaks:
    # the loss of the fixed point (table, truncated fraction, coarse-to-fine search)
    d_max, d_sum, n_f, sr_max = 0.0, 0.0, 0, 0.0
    for trial in range(400):
        L = 10
        B = 1 << L
        t0 = rng.uniform(5, B - 5)
        n = int(rng.integers(20, 2000))
        bins = np.clip(np.floor(rng.normal(t0, 1.0, n)), 0, B - 1).astype(np.int64)
        C, S, nph = g.fourier_coefs(np.zeros(n, np.int64), bins, 1, L)
        e = g.Eff(1, 1, L, (0, 0, 0, 0), 0, 65535, 0, 0, 0, 0, 0, 1)
        d = g.fourier_decode(C, S, nph, e)
        pos_i = (int(d["c"][0]) * 256 + int(d["frac"][0])) / 256.0
        k = np.arange(1, 9)
        ang = 2 * np.pi * np.outer(bins, k) / B
        Cf, Sf = np.cos(ang).sum(0), np.sin(ang).sum(0)
        at = 2 * np.pi * np.outer(k, np.arange(B)) / B
        Rf = Cf @ np.cos(at) + Sf @ np.sin(at)
        c = int(np.argmax(Rf))
        ym, y0, yp = Rf[(c - 1) % B], Rf[c], Rf[(c + 1) % B]
        den = ym - 2 * y0 + yp
        pos_f = c + (0.5 * (ym - yp) / den if den != 0 else 0.0)
        dd = abs((pos_i - pos_f + B / 2) % B - B / 2)
        d_max, d_sum, n_f = max(d_max, dd), d_sum + dd, n_f + 1
        sr_max = max(sr_max, float(np.abs(d["R"][0] - Rf * 1023 * 32767).max() / (n * 8 * 1023 * 32767)))
    res.update(vs_float_pixels=n_f, vs_float_max_pos_diff_bins=d_max, vs_float_mean_pos_diff_bins=d_sum / n_f,
               R_max_rel_err=sr_max)
    check(d_max <= 0.02, f"Fourier integer vs float position differs by {d_max:.4f} bin")
    return res


def main():
    t0 = time.time()
    rng = np.random.default_rng(12345)
    man_path = os.path.join(ROOT, "build", "data", "manifest.json")
    if not os.path.exists(man_path):
        print("ERROR: build/data/manifest.json missing (run `make data`)", file=sys.stderr)
        return 1
    manifest = json.load(open(man_path))
    unit = unit_tests(rng)
    print(f"unit tests: {unit}")
    xc = cross_check(manifest)
    print(f"cross-check: {xc}")
    cli = cli_roundtrip(manifest)
    co = coates_tests(np.random.default_rng(777))
    print(f"coates: {co}")
    fo = fourier_tests(np.random.default_rng(4242))
    print(f"fourier: {fo}")
    lq = co["lnq"]
    dt = time.time() - t0
    res = dict(passed=not FAIL, failures=FAIL, unit=unit, cross_check=xc, cli_roundtrip=cli, coates=co, fourier=fo,
               seconds=round(dt, 1))
    os.makedirs(os.path.join(ROOT, "reports", "json"), exist_ok=True)
    json.dump(res, open(os.path.join(ROOT, "reports", "json", "golden_selftest.json"), "w"), indent=1)
    md = f"""# Golden model self-test

Generated by `scripts/golden_selftest.py` (`make golden_selftest`), {time.strftime('%Y-%m-%d %H:%M:%S')}, {dt:.1f} s.
**Result: {'PASS' if not FAIL else 'FAIL'}**

## 1. Integer rules vs exact Python arithmetic

| Check | Operands | Result |
|---|---|---|
| argmax (first max) + frac + depth + conf + word, B = 3 rows | all {unit['exhaustive_triples']:,} triples (y in 0..40)^3 x 5 (MM, OFF) incl. MM=65535/OFF=-32768, MM=0 | {'pass' if not FAIL else 'see failures'} |
| frac rule (floor of magnitudes + sign) vs `int(Fraction(num, den))` (truncation toward zero), clamp +-128, den = 0 -> 0 | {unit['frac_rule_pairs']:,} (num, den) pairs | pass |
| full peak() on B = 1024 rows, random 27-bit y, random T_DET/CS/MM/OFF/taps/PC | {unit['random_rows']:,} rows, peaks at k = 0, 1, 1022, 1023 + random | pass |
| matched filter vs `np.convolve` (exact), B in {{16, 64, 1024}} | 150 rows | pass |
| saturation: Hc at 65535, PC at 2^20-1; dtypes int64 (internals), u64/u32 (outputs) | | pass |
| stream: SOF on a non-first beat ignored, empty pixel, TLAST at column W-1 | | pass |

Note: because y0 is the (first) maximum, den = 2(ym1 - 2 y0 + yp1) <= 0 and |num| <= 128 |den|
always, so the clamp at +-128 is reached only with y0 == ym1 or y0 == yp1 (|frac| = 128 exactly) and
never truncates a larger quotient; the clamp is a safety net only.

## 2. Golden vs float SciPy reference on all generated data

{xc['cases']} cases, {xc['pixels']:,} pixels (`golden/float_ref.py`: np.histogram2d, scipy.signal.correlate,
float parabolic vertex, float depth).

| Quantity | Result |
|---|---|
| histograms identical | {xc['pixels'] - xc['hist_mismatch']:,} / {xc['pixels']:,} |
| k identical | {xc['pixels'] - xc['k_mismatch']:,} / {xc['pixels']:,} ({xc['k_tie']} exact ties) |
| max abs(frac/256 - f_float) (bound 1/256 = 0.00391) | {xc['max_frac_err']:.5f} bin |
| max abs(depth_int - depth_float), MM = 9600 (bound 1 + 9600/65536 = 1.146 mm) | {xc['max_depth_err_mm_mm9600']:.3f} mm |
| max abs(depth_int - depth_float), any MM (multiframe uses up to 65535; bound 1 + MM/65536) | {xc['max_depth_err_mm']:.3f} mm |
| valid / conf identical (spec integer background) | {xc['valid_mismatch']} / {xc['conf_mismatch']} mismatches |
| valid flips if bg were the exact float mean PC/B * sum(h) | {xc['valid_bgfloat_diff']:,} pixels (informational) |

## 3. Golden CLI round trip
`golden/dtof_ref.py --evt --regs --exp --hexp` reproduces the stored `.exp`/`.hexp`: {'pass' if cli else 'FAIL'}.

## 4. Coates correction (spec §4.2a; stretch, added after the gate freeze)

| Check | Result |
|---|---|
| LNQ(x) vs float ln(2x) * 2^16, exhaustive x = 1..65535 | max error {lq['max_abs_err_lsb']:.3f} LSB = {lq['max_abs_err']:.2e} (mean {lq['mean_err_lsb']:+.3f} LSB), monotone: {lq['monotone']} |
| LNQ max (u20) | {lq['lnq_max']:,} < 2^20 |
| single-photon lambda = LNQ(D) - LNQ(D-1) vs -ln(1 - 1/D) | rel. error {lq['lam1_rel_err_D1000']:.4f} at D = 1000, max {lq['lam1_max_rel_err_D_le_4096']:.4f} for D <= 4096 |
| `rtl/coates_ln_rom.sv` == `golden/coates_lut.py` output | {co['rom_matches_generator']} |
| golden `coates()` (NumPy) vs independent scalar Python | {co['scalar_rows']:,} rows, {co['scalar_bins']:,} bins identical (N in 0..65535, D - h = 0, h > N, saturated bins) |
| integer vs float Coates (`yardsticks.coates`), first-photon histograms N = 100..65535, bins with D - h > 0 | {co['vs_float_bins']:,} bins: max abs diff {co['vs_float_max_abs_diff_counts']:.3f} counts, max rel diff {co['vs_float_max_rel_diff_C_ge_10']:.2e} (C >= 10) |

## 5. Compressive Fourier mode (spec §4.F; stretch 2, added after the gate freeze)

| Check | Result |
|---|---|
| TRIG[i] = round(1023 cos(2 pi i / 1024)) (accumulation) vs float, exhaustive i = 0..1023 | max error {fo['lut']['max_abs_err_cos_lsb']:.3f} LSB (cos and sin = TRIG[i - 256]), rms {fo['lut']['rms_err_lsb']:.3f} LSB; even / half-wave symmetric: {fo['lut']['even_symmetry']} / {fo['lut']['half_wave_antisym']}; phase of a table phasor within {fo['lut']['max_phase_err_rad']:.2e} rad ({fo['lut']['max_phase_err_bins_B1024']:.3f} bin at B = 1024) |
| TRIG_D[i] = round(32767 cos(2 pi i / 1024)) (decoder) vs float | max error {fo['lut']['max_abs_err_d_lsb']:.3f} LSB = {fo['lut']['max_rel_err_d']:.2e} relative |
| `rtl/fourier_rom.sv`, `rtl/fourier_drom.sv` == `golden/fourier_lut.py` output | {fo['rom_matches_generator']} |
| golden `fourier_coefs` / `fourier_decode` (NumPy) vs independent scalar Python of §4.F (Fraction truncation, plain loops) | {fo['scalar_pixels']:,} pixels identical (L = 4..10, empty, window edges, ties, 8192 / 8193 photons, random T_DET / MM / OFF / CS) |
| integer decode vs float compressive (exact cos/sin, global argmax over 1024 bins, float parabola), clean Gaussian peaks, 20..2000 photons, L = 10 | {fo['vs_float_pixels']} pixels: max position difference {fo['vs_float_max_pos_diff_bins']:.4f} bin (mean {fo['vs_float_mean_pos_diff_bins']:.4f}; bound checked: 0.02 bin); max relative error of R vs 1023 x 32767 x float R: {fo['R_max_rel_err']:.2e} |

{'## Failures' + chr(10) + chr(10).join('* ' + f for f in FAIL) if FAIL else ''}
"""
    open(os.path.join(ROOT, "reports", "golden_selftest.md"), "w").write(md)
    print(f"golden_selftest: {'PASS' if not FAIL else 'FAIL'} ({dt:.1f} s)")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
