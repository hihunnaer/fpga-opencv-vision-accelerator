#!/usr/bin/env python3
"""Two-return (multi-surface) first-photon simulation for the top-2 peak stretch (spec §4.T).

Like sim/photons.py simulate(), with two signal surfaces per pixel: per shot the detected time is the
earliest of the background arrival (Exp, rate lambda_b/1024 per bin), the earliest of n1 ~ Poisson(ls1)
photons at t1 + N(0, sigma) and the earliest of n2 ~ Poisson(ls2) photons at t2 + N(0, sigma). With
first-photon detection the rear return is attenuated by pile-up behind the front one (by about
exp(-ls1) per shot). Deterministic for a given numpy Generator.
"""
from __future__ import annotations

import numpy as np
from scipy.special import ndtri

N_BINS = 1024


def _earliest(ls, t0, m, n_shots, rng, jitter):
    ns = rng.poisson(np.broadcast_to(ls[:, None], (m, n_shots)))
    ts = np.full((m, n_shots), np.inf)
    hit = ns > 0
    if hit.any():
        u = rng.random(int(hit.sum()))
        xmin = -ndtri(u ** (1.0 / ns[hit]))
        t = np.broadcast_to(t0[:, None], (m, n_shots))[hit] + jitter * xmin
        ts[hit] = np.where(t >= 0.0, t, np.inf)
    return ts


def simulate2(ls1, t1, ls2, t2, lambda_b: float, n_shots: int, rng: np.random.Generator,
              jitter: float = 1.0, chunk_draws: int = 4_000_000):
    """Per-pixel arrays ls1, t1, ls2, t2 (flattened raster order). Returns (count[n_pix] int64,
    tdc[sum(count)] uint16 in pixel-major, shot order)."""
    ls1, t1, ls2, t2 = (np.asarray(x, np.float64).ravel() for x in (ls1, t1, ls2, t2))
    n_pix = ls1.size
    per = max(1, chunk_draws // max(n_shots, 1))
    counts = np.zeros(n_pix, np.int64)
    out = []
    rate_b = lambda_b / N_BINS
    for p0 in range(0, n_pix, per):
        p1 = min(n_pix, p0 + per)
        m = p1 - p0
        tb = rng.exponential(1.0 / rate_b, size=(m, n_shots)) if rate_b > 0 else np.full((m, n_shots), np.inf)
        ts1 = _earliest(ls1[p0:p1], t1[p0:p1], m, n_shots, rng, jitter)
        ts2 = _earliest(ls2[p0:p1], t2[p0:p1], m, n_shots, rng, jitter)
        t = np.minimum(tb, np.minimum(ts1, ts2))
        det = t < N_BINS
        counts[p0:p1] = det.sum(axis=1)
        out.append(np.floor(t[det]).astype(np.uint16))
    tdc = np.concatenate(out) if out else np.zeros(0, np.uint16)
    assert tdc.size == counts.sum() and (tdc < N_BINS).all()
    return counts, tdc


def scene(tw: dict, rng: np.random.Generator):
    """The two-return test frame: H = len(sep_bins) rows, W = len(ratio) * reps columns.
    Returns dict of (H, W) float arrays t1, t2, ls1, ls2 (ls2 = 0 / t2 = nan on separation-0 rows) and
    the per-pixel sep / ratio labels."""
    seps = np.asarray(tw["sep_bins"], np.float64)
    rats = np.asarray(tw["ratio"], np.float64)
    reps = int(tw["reps"])
    H, W = len(seps), len(rats) * reps
    sep = np.repeat(seps[:, None], W, axis=1)
    rat = np.repeat(np.repeat(rats, reps)[None, :], H, axis=0)
    lo, hi = tw["t1_bins"]
    t1 = rng.uniform(lo, hi, size=(H, W))
    ls1 = np.full((H, W), float(tw["lambda_s1"]))
    ls2 = np.where(sep > 0, ls1 * rat, 0.0)
    t2 = np.where(sep > 0, t1 + sep, np.nan)
    return dict(t1=t1, t2=t2, ls1=ls1, ls2=ls2, sep=sep, ratio=rat, W=W, H=H)
