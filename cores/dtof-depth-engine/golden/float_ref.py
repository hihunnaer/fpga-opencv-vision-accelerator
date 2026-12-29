#!/usr/bin/env python3
"""Floating-point SciPy reference of the dToF pipeline (cross-check for golden/dtof_ref.py).

Written independently of the golden: own stream decoding, own register decoding, float histogram
(np.histogram), float matched filter (scipy.signal.correlate, direct method), float argmax (first
maximum), float parabolic interpolation (no truncation, clamp to +-0.5 bin) and float depth
((k + f) * MM/256 + OFF, no floor). Two background variants are reported:
  bg_int   = floor(PC / B) * sum(h)  (the spec's integer estimate, used for the `valid` comparison)
  bg_float = PC / B * sum(h)         (the exact per-bin mean, informational)
"""
from __future__ import annotations

import numpy as np
from scipy.signal import correlate

ADDR = {0x08: "W", 0x0C: "H", 0x10: "LOG2B", 0x14: "TAPS", 0x18: "T_DET", 0x1C: "MM_PER_BIN",
        0x20: "OFFSET_MM", 0x24: "CONF_SHIFT", 0x28: "DBG_PIXEL"}
RESET = dict(W=32, H=24, LOG2B=10, TAPS=0x03239BFF, T_DET=2000, MM_PER_BIN=9600, OFFSET_MM=19,
             CONF_SHIFT=8, DBG_PIXEL=0)


def decode_regs(r: dict, log2b_max: int = 10) -> dict:
    t = r["TAPS"] & 0xFFFFFFFF
    off = r["OFFSET_MM"] & 0xFFFF
    return dict(W=max(r["W"] & 0xFFF, 1), H=max(r["H"] & 0xFFF, 1),
                L=min(max(r["LOG2B"] & 0xF, 4), log2b_max),
                h=np.array([t & 0xFF, (t >> 8) & 0xFF, (t >> 16) & 0xFF, (t >> 24) & 0xFF], float),
                T_DET=r["T_DET"] & 0xFFFFFFFF, MM=r["MM_PER_BIN"] & 0xFFFF,
                OFF=off - 0x10000 if off >= 0x8000 else off, CS=r["CONF_SHIFT"] & 0x1F,
                DBG=r["DBG_PIXEL"] & 0xFFFFFF)


def float_peak(Hc: np.ndarray, PC: np.ndarray, e: dict) -> dict:
    """Hc: (n, B) float counts, PC: (n,) float photon counts."""
    h = e["h"]
    kern = np.array([h[3], h[2], h[1], h[0], h[1], h[2], h[3]], float)[None, :]
    y = correlate(Hc.astype(float), kern, mode="same", method="direct")
    n, B = y.shape
    k = np.argmax(y, axis=1)
    r = np.arange(n)
    y0 = y[r, k]
    ym1 = np.where(k > 0, y[r, np.maximum(k - 1, 0)], 0.0)
    yp1 = np.where(k < B - 1, y[r, np.minimum(k + 1, B - 1)], 0.0)
    den = 2.0 * (ym1 - 2.0 * y0 + yp1)
    with np.errstate(divide="ignore", invalid="ignore"):
        f = np.where(den == 0, 0.0, (ym1 - yp1) / den)
    f = np.clip(f, -0.5, 0.5)
    sumh = h[0] + 2 * (h[1] + h[2] + h[3])
    bg_int = np.floor(PC / B) * sumh
    bg_float = PC / B * sumh
    diff = y0 - bg_int
    valid = diff > e["T_DET"]
    depth = np.clip((k + f) * e["MM"] / 256.0 + e["OFF"], 0, 65535)
    conf = np.where(diff <= 0, 0, np.minimum(np.floor(np.maximum(diff, 0) / 2.0 ** e["CS"]), 255))
    return dict(y=y, k=k, f=f, y0=y0, ym1=ym1, yp1=yp1, den=den, valid=valid, depth=depth, conf=conf,
                diff=diff, valid_bgfloat=(y0 - bg_float) > e["T_DET"])


def run_float(evt: np.ndarray, writes: dict, log2b_max: int = 10) -> list[dict]:
    """Returns one dict per register segment (frame) with float pipeline outputs and histograms."""
    e16 = np.asarray(evt, np.uint16).astype(np.int64)
    last = ((e16 >> 14) & 1).astype(bool)
    hp = ((e16 >> 15) & 1).astype(bool)
    sof = ((e16 >> 13) & 1).astype(bool)
    pix = np.concatenate(([0], np.cumsum(last)[:-1]))
    first = np.concatenate(([True], last[:-1]))
    n_pix = int(last.sum())
    sof_pix = np.unique(pix[first & sof])
    bounds = sorted(set([0] + sof_pix.tolist())) + [n_pix]
    staging = dict(RESET, LOG2B=log2b_max)
    active = dict(staging)
    fno = 0
    out = []
    for p0, p1 in zip(bounds[:-1], bounds[1:]):
        if p0 in set(sof_pix.tolist()):
            for a, v in writes.get(fno, []):
                if a in ADDR:
                    staging[ADDR[a]] = v
            active = dict(staging)
            fno += 1
        e = decode_regs(active, log2b_max)
        B = 1 << e["L"]
        m = hp & (pix >= p0) & (pix < p1)
        pp = pix[m] - p0
        bb = (e16[m] & 0x3FF) // (1 << (10 - e["L"]))
        Hc, _, _ = np.histogram2d(pp, bb, bins=[np.arange(p1 - p0 + 1) - 0.5, np.arange(B + 1) - 0.5])
        PC = Hc.sum(axis=1)
        res = float_peak(Hc, PC, e)
        res.update(Hc=Hc, PC=PC, eff=e, p0=p0, p1=p1)
        out.append(res)
    return out
