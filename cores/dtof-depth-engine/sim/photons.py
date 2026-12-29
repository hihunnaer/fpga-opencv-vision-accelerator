#!/usr/bin/env python3
"""Vectorized SPAD / TDC photon simulation and event-stream encoding (docs/spec.md §8).

Per pixel and per shot (all draws vectorized over pixels x shots, chunked over pixels):
  * ambient + dark counts: homogeneous Poisson process of total mean lambda_b photons/shot over the
    1024-bin window -> first background arrival T_b ~ Exp(rate lambda_b/1024 per bin), none if >= 1024;
  * signal: n_s ~ Poisson(lambda_s), each photon at t0 + N(0, sigma_j) bins, t0 = 2r/c in 250 ps bins
    (= r / 37.5 mm, c := 3e8 m/s by convention so that MM_PER_BIN = 37.5 mm exactly). The earliest of
    n_s Gaussians is drawn directly: x_min = -Phi^-1(U^(1/n_s));
  * first-photon detection (SPAD dead time >= window): at most one detection per shot = pile-up;
  * 10-bit TDC = floor(arrival time in bins), arrivals outside [0, 1024) are lost.

Event encoding (u16 LE): bit15 has_photon, bit14 TLAST, bit13 SOF, bits 9:0 tdc. One beat per detected
photon in shot order; TLAST on the pixel's last beat; SOF on the first beat of the frame; a pixel
without detections is the single beat 0x4000 (| 0x2000 if first of frame).

Host T_DET policy (docs/spec.md §2): T_DET = max(ceil(K_DET * sqrt(bg_bin * sum(h^2))), 2*h0) with
bg_bin = N_shots * lambda_b / 1024, the expected background count of the *first* bin. Pile-up is
deliberately not subtracted: later bins see fewer background counts (factor exp(-lambda_b*i/1024)),
so the first bin is the worst case; this is the conservative choice. The 2*h0 floor (added after the
gate freeze) covers the low-count regime where the Gaussian sqrt term is meaningless (e.g. 10 shots:
the sqrt term is 238 < h0 = 255, so every single photon would be "valid").
"""
from __future__ import annotations

import math

import numpy as np
from scipy.special import ndtri

N_BINS = 1024
MM_PER_BIN = 37.5

HAS = 0x8000
LAST = 0x4000
SOF = 0x2000


def range_to_t0(r_m) -> np.ndarray:
    """True round-trip time in bins for radial range r (m)."""
    return np.asarray(r_m, dtype=np.float64) * 1000.0 / MM_PER_BIN


def lambda_s_of(refl, r_m, K: float) -> np.ndarray:
    return K * np.asarray(refl, np.float64) / np.asarray(r_m, np.float64) ** 2


def simulate(lambda_s, t0, lambda_b: float, n_shots: int, rng: np.random.Generator,
             jitter: float = 1.0, chunk_draws: int = 4_000_000, return_shots: bool = False):
    """Simulate first-photon detections.

    lambda_s, t0: per-pixel arrays (flattened raster order). Returns (count[n_pix] int64,
    tdc[sum(count)] uint16 in pixel-major, shot order).
    """
    ls = np.asarray(lambda_s, np.float64).ravel()
    t0 = np.asarray(t0, np.float64).ravel()
    n_pix = ls.size
    per = max(1, chunk_draws // max(n_shots, 1))
    counts = np.zeros(n_pix, np.int64)
    out, shots = [], []
    rate_b = lambda_b / N_BINS
    for p0 in range(0, n_pix, per):
        p1 = min(n_pix, p0 + per)
        m = p1 - p0
        # background: first arrival of a Poisson process
        if rate_b > 0:
            tb = rng.exponential(1.0 / rate_b, size=(m, n_shots))
        else:
            tb = np.full((m, n_shots), np.inf)
        # signal: earliest of n_s Gaussian-jittered photons
        ns = rng.poisson(np.broadcast_to(ls[p0:p1, None], (m, n_shots)))
        ts = np.full((m, n_shots), np.inf)
        hit = ns > 0
        if hit.any():
            u = rng.random(int(hit.sum()))
            xmin = -ndtri(u ** (1.0 / ns[hit]))
            tsig = np.broadcast_to(t0[p0:p1, None], (m, n_shots))[hit] + jitter * xmin
            tsig = np.where(tsig >= 0.0, tsig, np.inf)   # before the window opens: lost
            ts[hit] = tsig
        t = np.minimum(tb, ts)
        det = t < N_BINS
        counts[p0:p1] = det.sum(axis=1)
        out.append(np.floor(t[det]).astype(np.uint16))  # row-major: pixel-major, shot order
        if return_shots:
            shots.append(np.nonzero(det)[1].astype(np.int32))
    tdc = np.concatenate(out) if out else np.zeros(0, np.uint16)
    assert tdc.size == counts.sum() and (tdc < N_BINS).all()
    if return_shots:
        return counts, tdc, np.concatenate(shots) if shots else np.zeros(0, np.int32)
    return counts, tdc


def encode_frame(counts: np.ndarray, tdc: np.ndarray) -> np.ndarray:
    """One frame of beats (u16). counts[n_pix] detections per pixel, tdc concatenated."""
    counts = np.asarray(counts, np.int64)
    nb = np.maximum(counts, 1)
    n = int(nb.sum())
    beats = np.zeros(n, np.uint16)
    starts = np.concatenate(([0], np.cumsum(nb)[:-1]))
    has = np.repeat(counts > 0, nb)
    # photon beats are placed in order: positions of has-beats
    beats[has] = HAS | tdc.astype(np.uint16)
    beats[~has] = 0                                   # empty pixel: has_photon = 0
    ends = starts + nb - 1
    beats[ends] |= LAST
    beats[0] |= SOF
    return beats


def bg_bin(lambda_b: float, n_shots: int) -> float:
    return n_shots * lambda_b / N_BINS


def t_det(lambda_b: float, n_shots: int, taps, K_DET: float) -> int:
    h0, h1, h2, h3 = taps
    sum_h2 = h0 * h0 + 2 * (h1 * h1 + h2 * h2 + h3 * h3)
    t = int(math.ceil(K_DET * math.sqrt(bg_bin(lambda_b, n_shots) * sum_h2)))
    return max(t, 2 * h0)          # floor: a lone photon (y = h0) is never "valid"


def conf_shift(n_shots: int, bias: int) -> int:
    return int(min(31, max(0, round(math.log2(max(n_shots, 1))) + bias)))


def decode(evt: np.ndarray):
    """Inverse of encode (for analysis): returns (pix_of_photon int64, tdc int64, n_pix, sof_pixels)."""
    e = np.asarray(evt, np.uint16).astype(np.int64)
    last = (e >> 14) & 1
    pix = np.concatenate(([0], np.cumsum(last)[:-1]))
    hp = ((e >> 15) & 1).astype(bool)
    first = np.concatenate(([True], last[:-1].astype(bool)))
    sofp = pix[first & (((e >> 13) & 1) == 1)]
    return pix[hp], e[hp] & 0x3FF, int(last.sum()), sofp
