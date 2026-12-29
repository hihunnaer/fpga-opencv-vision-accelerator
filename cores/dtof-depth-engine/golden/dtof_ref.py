#!/usr/bin/env python3
"""Bit-exact integer golden model of the dToF photon-to-depth engine (docs/spec.md).

NumPy int64 only. This file *is* the contract the RTL is checked against.

CLI:
  python golden/dtof_ref.py --evt case.evt [--regs case.regs] --exp case.exp [--hexp case.hexp]
                            [--log2b-max 10]
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field, replace

import numpy as np

try:
    from . import coates_lut          # noqa: F401  (package import)
    from . import fourier_lut         # noqa: F401
except ImportError:                   # script / sys.path import
    import coates_lut
    import fourier_lut

I64 = np.int64

# ---------------------------------------------------------------- registers
ADDR = {
    "W": 0x08, "H": 0x0C, "LOG2B": 0x10, "TAPS": 0x14, "T_DET": 0x18,
    "MM_PER_BIN": 0x1C, "OFFSET_MM": 0x20, "CONF_SHIFT": 0x24, "DBG_PIXEL": 0x28,
    "CTRL": 0x30, "SHOTS": 0x34,
}
NAME_OF = {v: k for k, v in ADDR.items()}
ADDR_MASK = 0xFF          # dtof_top's s_axil_awaddr is 8 bits wide


@dataclass
class Regs:
    W: int = 32
    H: int = 24
    LOG2B: int = 10
    TAPS: int = (3 << 24) | (35 << 16) | (155 << 8) | 255
    T_DET: int = 2000
    MM_PER_BIN: int = 9600
    OFFSET_MM: int = 19
    CONF_SHIFT: int = 8
    DBG_PIXEL: int = 0
    CTRL: int = 0             # bit0: Coates (§4.2a); bit1: Fourier mode (§4.F); bit2: top-2 peaks (§4.T)
    SHOTS: int = 1000         # N = laser shots per pixel (u16), Coates only

    def write(self, addr: int, value: int) -> "Regs":
        # word-addressed (spec §2): 8-bit AXI-Lite address bus, addr[1:0] ignored
        name = NAME_OF.get((addr & ADDR_MASK) & ~3)
        if name is None:
            return self
        return replace(self, **{name: int(value) & 0xFFFFFFFF})


@dataclass
class Eff:
    """Effective (decoded) values of the active register set."""
    W: int
    H: int
    L: int
    h: tuple
    T_DET: int
    MM: int
    OFF: int
    CS: int
    DBG: int
    COATES: int = 0
    N: int = 1000
    FOURIER: int = 0
    TOP2: int = 0

    @staticmethod
    def of(r: Regs, log2b_max: int, fourier_p: int = 0, top2_p: int = 0) -> "Eff":
        w = max(r.W & 0xFFF, 1)
        hh = max(r.H & 0xFFF, 1)
        L = min(max(r.LOG2B & 0xF, 4), log2b_max)
        t = r.TAPS
        h = (t & 0xFF, (t >> 8) & 0xFF, (t >> 16) & 0xFF, (t >> 24) & 0xFF)
        off = r.OFFSET_MM & 0xFFFF
        if off >= 0x8000:
            off -= 0x10000
        return Eff(w, hh, L, h, r.T_DET & 0xFFFFFFFF, r.MM_PER_BIN & 0xFFFF, off,
                   r.CONF_SHIFT & 0x1F, r.DBG_PIXEL & 0xFFFFFF, r.CTRL & 1, r.SHOTS & 0xFFFF,
                   ((r.CTRL >> 1) & 1) if fourier_p else 0, ((r.CTRL >> 2) & 1) if top2_p else 0)


# ---------------------------------------------------------------- per-pixel math (vectorized over pixels)
def histograms(pix_idx: np.ndarray, bins: np.ndarray, n_pix: int, B: int):
    """pix_idx/bins: int64 arrays of photon events. Returns (Hc[n_pix,B], PC[n_pix])."""
    assert pix_idx.dtype == I64 and bins.dtype == I64
    flat = np.bincount(pix_idx * B + bins, minlength=n_pix * B).astype(I64)
    Hc = np.minimum(flat.reshape(n_pix, B), 65535)
    PC = np.minimum(np.bincount(pix_idx, minlength=n_pix).astype(I64), (1 << 20) - 1)
    return Hc, PC


def coates(Hc: np.ndarray, N: int) -> np.ndarray:
    """Integer Coates pile-up correction (spec §4.2a). Hc: (n, B) int64 counts (u16), N: shots (u16).
    D_i = max(N - sum_{j<i} Hc_j, 0); lam_i = LNQ(D_i) - LNQ(D_{i+1}) (u20, Q4.16);
    C_i = min((N * lam_i + 2^15) >> 16, 65535)."""
    assert Hc.dtype == I64 and 0 <= N < (1 << 16)
    n, B = Hc.shape
    cs = np.cumsum(Hc, axis=1)
    D = np.maximum(I64(N) - np.concatenate([np.zeros((n, 1), I64), cs], axis=1), 0)   # D_0 .. D_B
    ln = coates_lut.lnq(D)
    lam = ln[:, :-1] - ln[:, 1:]
    assert (lam >= 0).all() and (lam < (1 << 20)).all()
    C = np.minimum((I64(N) * lam + (1 << 15)) >> 16, 65535)
    assert C.dtype == I64
    return C


def matched_filter(Hc: np.ndarray, h: tuple) -> np.ndarray:
    assert Hc.dtype == I64
    n, B = Hc.shape
    P = np.zeros((n, B + 6), dtype=I64)
    P[:, 3:3 + B] = Hc
    h0, h1, h2, h3 = (I64(x) for x in h)
    y = (h0 * P[:, 3:3 + B]
         + h1 * (P[:, 2:2 + B] + P[:, 4:4 + B])
         + h2 * (P[:, 1:1 + B] + P[:, 5:5 + B])
         + h3 * (P[:, 0:0 + B] + P[:, 6:6 + B]))
    assert y.dtype == I64 and (y >= 0).all() and (y < (1 << 27)).all()
    return y


def _fine(k, y0, ym1, yp1, bg, e: Eff):
    """Steps 4.6-4.10 for a peak at bin k with values (ym1, y0, yp1): valid, frac, depth, conf, word."""
    diff = y0 - bg
    valid = (diff > I64(e.T_DET)).astype(I64)
    num = I64(256) * (ym1 - yp1)
    den = I64(2) * (ym1 - 2 * y0 + yp1)
    safe = np.where(den == 0, 1, den)
    q = np.minimum(np.abs(num) // np.abs(safe), 128)
    neg = (num < 0) != (den < 0)
    frac = np.where(den == 0, 0, np.where(neg & (num != 0), -q, q)).astype(I64)
    Pm = (k * 256 + frac) * I64(e.MM)
    assert (np.abs(Pm) < (I64(1) << 35)).all()
    S = Pm >> 16                                   # arithmetic (floor)
    depth = np.clip(S + I64(e.OFF), 0, 65535)
    conf = np.where(diff <= 0, 0, np.minimum(np.maximum(diff, 0) >> I64(e.CS), 255)).astype(I64)
    word = (valid << 31) | (conf << 16) | depth
    return diff, valid, frac, depth, conf, word


def peak(y: np.ndarray, PC: np.ndarray, e: Eff):
    """Returns dict of int64 arrays: k, y0, ym1, yp1, bg, diff, valid, frac, depth, conf, word."""
    n, B = y.shape
    k = np.argmax(y, axis=1).astype(I64)          # first maximum (y>=0, y_max init -1)
    r = np.arange(n)
    y0 = y[r, k]
    ym1 = np.where(k > 0, y[r, np.maximum(k - 1, 0)], 0).astype(I64)
    yp1 = np.where(k < B - 1, y[r, np.minimum(k + 1, B - 1)], 0).astype(I64)
    sumh = I64(e.h[0] + 2 * (e.h[1] + e.h[2] + e.h[3]))
    bg = (PC >> I64(e.L)) * sumh
    diff, valid, frac, depth, conf, word = _fine(k, y0, ym1, yp1, bg, e)
    return dict(k=k, y0=y0, ym1=ym1, yp1=yp1, bg=bg, diff=diff, valid=valid, frac=frac,
                depth=depth, conf=conf, word=word)


# ---------------------------------------------------------------- top-2 peaks (spec §4.T)
T2_GUARD = 4            # second peak: |k2 - k1| >= T2_GUARD bins
T2_MARK = 1 << 30       # second depth word marker (bit 30)
T2_FOUND = 1 << 29      # second depth word: a second peak exists (bit 29)


def top2(y: np.ndarray, pk: dict, e: Eff) -> dict:
    """Second peak (spec §4.T): k2 = first maximum of y over the local peaks j (y[j] > y[j-1] and
    y[j] >= y[j+1], y[-1] = y[B] = 0) with |j - k1| >= 4; word2 = {valid2, 1, found, 5'b0, conf2, depth2}
    (all fields but the marker 0 when no such peak exists)."""
    n, B = y.shape
    P = np.zeros((n, B + 2), I64)
    P[:, 1:B + 1] = y
    ym1a, yp1a = P[:, 0:B], P[:, 2:B + 2]
    lp = (y > ym1a) & (y >= yp1a)
    j = np.arange(B, dtype=I64)[None, :]
    allowed = lp & (np.abs(j - pk["k"][:, None]) >= T2_GUARD)
    cand = np.where(allowed, y, -1)
    k2 = np.argmax(cand, axis=1).astype(I64)       # first maximum
    r = np.arange(n)
    found = (cand[r, k2] >= 0).astype(I64)
    y0, ym1, yp1 = y[r, k2], ym1a[r, k2], yp1a[r, k2]
    diff, valid, frac, depth, conf, _ = _fine(k2, y0, ym1, yp1, pk["bg"], e)
    valid, conf, depth = valid * found, conf * found, depth * found
    word2 = (valid << 31) | I64(T2_MARK) | (found << 29) | (conf << 16) | depth
    return dict(k2=k2, found2=found, y02=y0, ym12=ym1, yp12=yp1, diff2=diff, valid2=valid, frac2=frac,
                depth2=depth, conf2=conf, word2=word2)


# ---------------------------------------------------------------- compressive Fourier mode (spec §4.F)
FK = 8                  # harmonics k = 1..FK of the RTL (FOURIER_P = 1); other K only for analysis
F_NPH_MAX = 8192        # photons per pixel without accumulator overflow (8192 * 1023 < 2^23)
F_ACC_W = 24            # coefficient accumulator width (signed)


def fourier_coefs(ppix: np.ndarray, pbin: np.ndarray, n_pix: int, L: int, K: int = FK):
    """Per-pixel coefficients C_k = sum TRIG[k p], S_k = sum TRIG[k p - 256] (p = bin << (10 - L)),
    k = 1..K, and the photon count. Returns (C[n,K], S[n,K], nph[n]) as int64. Exact sums (the RTL
    accumulators wrap at 24 bit, but only pixels with nph > F_NPH_MAX can wrap and their output is
    forced to 0, so the wrapped values never matter)."""
    assert ppix.dtype == I64 and pbin.dtype == I64
    p = pbin << I64(10 - L)
    C = np.zeros((n_pix, K), I64)
    S = np.zeros((n_pix, K), I64)
    for k in range(1, K + 1):
        ph = (I64(k) * p) & 1023
        # float64 bincount sums are exact here (|sum| < 2^53)
        C[:, k - 1] = np.rint(np.bincount(ppix, weights=fourier_lut.cos_q(ph).astype(np.float64),
                                          minlength=n_pix)).astype(I64)
        S[:, k - 1] = np.rint(np.bincount(ppix, weights=fourier_lut.sin_q(ph).astype(np.float64),
                                          minlength=n_pix)).astype(I64)
    nph = np.bincount(ppix, minlength=n_pix).astype(I64)
    return C, S, nph


def fourier_R(C: np.ndarray, S: np.ndarray, L: int) -> np.ndarray:
    """R(t) = sum_k C_k TRIG_D[k (t << s)] + S_k TRIG_D[k (t << s) - 256] for every bin t = 0..B-1
    (decoder table TRIG_D, s16)."""
    n, K = C.shape
    B = 1 << L
    tp = np.arange(B, dtype=I64) << I64(10 - L)
    idx = (np.arange(1, K + 1, dtype=I64)[:, None] * tp[None, :]) & 1023
    Mc, Ms = fourier_lut.cos_d(idx), fourier_lut.sin_d(idx)
    R = C @ Mc + S @ Ms
    assert R.dtype == I64 and (np.abs(R) < (I64(1) << 42)).all()
    return R


def fourier_search(R: np.ndarray, K: int = FK) -> np.ndarray:
    """Coarse grid (step G = max(B >> (log2 K + 2), 1)) first maximum, then halving refinement:
    candidates [c, c - s, c + s] (mod B), strict '>' (first maximum), s = G/2 .. 1."""
    n, B = R.shape
    r = np.arange(n)
    G = max(B >> (int(K).bit_length() - 1 + 2), 1)
    cand = np.arange(0, B, G, dtype=I64)
    c = cand[np.argmax(R[:, cand], axis=1)]
    st = G // 2
    while st >= 1:
        cs = np.stack([c, (c - st) % B, (c + st) % B], axis=1)
        c = cs[r, np.argmax(R[r[:, None], cs], axis=1)]
        st //= 2
    return c.astype(I64)


def fourier_decode(C: np.ndarray, S: np.ndarray, nph: np.ndarray, e: "Eff", K: int = FK) -> dict:
    """Integer decode (spec §4.F): band-limited correlation R, coarse-to-fine argmax, circular
    3-point sub-bin fraction (same rule as §4.7), depth like §4.8, detect / conf on Y = y0 >> 15."""
    n = C.shape[0]
    L = e.L
    B = 1 << L
    # overflow rule first (spec §4.F step 3): a pixel with more than 8192 photons outputs word 0
    # whatever its (in the RTL: wrapped) coefficients, so they are not decoded here (the width
    # asserts below hold only inside the envelope)
    ovf = nph > F_NPH_MAX
    C = np.where(ovf[:, None], 0, C).astype(I64)
    S = np.where(ovf[:, None], 0, S).astype(I64)
    R = fourier_R(C, S, L)
    c = fourier_search(R, K)
    r = np.arange(n)
    y0 = R[r, c]
    ym1 = R[r, (c - 1) % B]
    yp1 = R[r, (c + 1) % B]
    num = I64(256) * (ym1 - yp1)
    den = I64(2) * (ym1 - 2 * y0 + yp1)
    assert (np.abs(num) < (I64(1) << 51)).all() and (np.abs(den) < (I64(1) << 45)).all()
    safe = np.where(den == 0, 1, den)
    q = np.minimum(np.abs(num) // np.abs(safe), 128)
    neg = (num < 0) != (den < 0)
    frac = np.where(den == 0, 0, np.where(neg & (num != 0), -q, q)).astype(I64)
    Pm = (c * 256 + frac) * I64(e.MM)
    assert (np.abs(Pm) < (I64(1) << 35)).all()
    depth = np.clip((Pm >> 16) + I64(e.OFF), 0, 65535)
    Y = y0 >> I64(15)                  # detection statistic in accumulation-table units (floor)
    valid = (Y > I64(e.T_DET)).astype(I64)
    conf = np.where(Y <= 0, 0, np.minimum(np.maximum(Y, 0) >> I64(e.CS), 255)).astype(I64)
    word = (valid << 31) | (conf << 16) | depth
    word = np.where(ovf, 0, word).astype(I64)
    return dict(R=R, c=c, y0=y0, ym1=ym1, yp1=yp1, frac=frac, depth=np.where(ovf, 0, depth),
                valid=np.where(ovf, 0, valid), conf=np.where(ovf, 0, conf), word=word, ovf=ovf)


# ---------------------------------------------------------------- stream-level model
@dataclass
class Result:
    exp: np.ndarray            # u64 per depth beat
    hexp: np.ndarray           # u32 per debug-hist beat
    detail: list = field(default_factory=list)   # per frame-segment dicts (for analysis)


def parse_regs(path):
    writes = {}
    if path is None:
        return writes
    with open(path) as f:
        for line in f:
            line = line.split("#")[0].strip()
            if not line:
                continue
            fi, a, v = line.split()
            writes.setdefault(int(fi), []).append((int(a, 16), int(v, 16)))
    return writes


def run(evt: np.ndarray, writes: dict, log2b_max: int = 10, keep_detail: bool = False,
        coates_p: int = 1, fourier_p: int = 0, top2_p: int = 0) -> Result:
    """coates_p = 0 models the engine built without the Coates unit (COATES_P = 0): SHOTS is
    unmapped and CTRL.bit0 reads 0 / is ignored, i.e. the correction is never applied (CTRL itself is
    unmapped unless fourier_p = 1). fourier_p = 1 models FOURIER_P = 1 (CTRL.bit1 selects the
    compressive Fourier mode, §4.F); fourier_p = 0 (the default build) ignores CTRL.bit1. top2_p = 1
    models TOP2_P = 1 (CTRL.bit2 adds a second depth word per pixel, §4.T); top2_p = 0 ignores CTRL.bit2.
    The bins/clk build parameter (BPC_P) does not change any output (§4.T / §5)."""
    if not coates_p:
        writes = {f: [(a, (v & ~1) if ((a & ADDR_MASK) & ~3) == ADDR["CTRL"] else v) for (a, v) in ws
                      if ((a & ADDR_MASK) & ~3) != ADDR["SHOTS"]]
                  for f, ws in writes.items()}
    evt = np.asarray(evt, dtype=np.uint16).astype(I64)
    n = len(evt)
    if n == 0:
        return Result(np.zeros(0, np.uint64), np.zeros(0, np.uint32))
    hp = (evt >> 15) & 1
    last = (evt >> 14) & 1
    sof = (evt >> 13) & 1
    tdc = evt & 0x3FF
    assert last[-1] == 1, "stream must end with TLAST"
    # pixel id of every beat; first beat of each pixel
    pix = np.concatenate(([0], np.cumsum(last)[:-1])).astype(I64)
    first = np.concatenate(([1], last[:-1])).astype(bool)
    n_pix = int(last.sum())
    pix_sof = np.zeros(n_pix, dtype=bool)
    pix_sof[pix[first]] = sof[first].astype(bool)
    # segments: [start pixel, end pixel) with constant register set
    sof_pixels = np.flatnonzero(pix_sof)
    starts = [0] + [int(p) for p in sof_pixels if p != 0]
    seg_bounds = list(zip(starts, starts[1:] + [n_pix]))
    staging = Regs(LOG2B=log2b_max)
    active = Regs(LOG2B=log2b_max)
    frame_no = 0          # ordinal of the next SOF
    exp_parts, hexp_parts, detail = [], [], []
    col = 0
    for (p0, p1) in seg_bounds:
        if pix_sof[p0]:
            for (a, v) in writes.get(frame_no, []):
                staging = staging.write(a, v)
            active = staging
            frame_no += 1
            col = 0
        e = Eff.of(active, log2b_max, fourier_p, top2_p)
        B = 1 << e.L
        # photons of this segment
        b0 = np.searchsorted(pix, p0, side="left")
        b1 = np.searchsorted(pix, p1, side="left")
        m = hp[b0:b1] == 1
        ppix = pix[b0:b1][m] - p0
        pbin = tdc[b0:b1][m] >> I64(10 - e.L)
        np_ = p1 - p0
        Hc, PC = histograms(ppix.astype(I64), pbin.astype(I64), np_, B)
        if e.COATES:                     # spec §4.2a: the corrected histogram replaces Hc downstream
            Hc = coates(Hc, e.N)
        y = matched_filter(Hc, e.h)
        pk = peak(y, PC, e)
        if e.FOURIER:                    # spec §4.F: the compressive decode replaces the depth word
            fC, fS, fn = fourier_coefs(ppix.astype(I64), pbin.astype(I64), np_, e.L)
            fd = fourier_decode(fC, fS, fn, e)
            pk = dict(pk, word=fd["word"], fourier=fd)
        # framing
        cols = (col + np.arange(np_)) % e.W
        start_col = col
        col = int((col + np_) % e.W)
        tuser = np.zeros(np_, dtype=np.uint64)
        tuser[0] = 1 if pix_sof[p0] else 0
        tlast = (cols == e.W - 1).astype(np.uint64)
        w1 = pk["word"].astype(np.uint64) | (tuser << np.uint64(32))
        if e.TOP2:                       # spec §4.T: second word after each primary; TLAST moves to it
            t2 = top2(y, pk, e)
            pk = dict(pk, **t2)
            w2 = t2["word2"].astype(np.uint64) | (tlast << np.uint64(33))
            exp_parts.append(np.stack([w1, w2], axis=1).ravel())
        else:
            exp_parts.append(w1 | (tlast << np.uint64(33)))
        # debug histogram: raster index within frame (segment start = index 0 when it's a SOF
        # segment; the pre-SOF segment also counts from 0 after reset)
        if e.DBG < np_:
            hh = Hc[e.DBG].astype(np.uint32)
            tl = np.zeros(B, dtype=np.uint32)
            tl[-1] = 1
            hexp_parts.append(hh | (tl << np.uint32(16)))
        if keep_detail:
            detail.append(dict(p0=p0, p1=p1, eff=e, Hc=Hc, PC=PC, y=y, start_col=start_col, **pk))
    exp = np.concatenate(exp_parts) if exp_parts else np.zeros(0, np.uint64)
    hexp = np.concatenate(hexp_parts) if hexp_parts else np.zeros(0, np.uint32)
    return Result(exp, hexp, detail)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--evt", required=True)
    ap.add_argument("--regs")
    ap.add_argument("--exp", required=True)
    ap.add_argument("--hexp")
    ap.add_argument("--log2b-max", type=int, default=10)
    ap.add_argument("--coates-p", type=int, default=1, help="0: engine built without the Coates unit")
    ap.add_argument("--fourier-p", type=int, default=0, help="1: engine built with the Fourier unit")
    ap.add_argument("--top2-p", type=int, default=0, help="1: engine built with the top-2 peak unit")
    a = ap.parse_args(argv)
    evt = np.fromfile(a.evt, dtype="<u2")
    res = run(evt, parse_regs(a.regs), a.log2b_max, coates_p=a.coates_p, fourier_p=a.fourier_p,
              top2_p=a.top2_p)
    res.exp.astype("<u8").tofile(a.exp)
    if a.hexp:
        res.hexp.astype("<u4").tofile(a.hexp)
    print(f"golden: {len(res.exp)} depth words, {len(res.hexp)} hist beats -> {a.exp}")


if __name__ == "__main__":
    sys.exit(main())
