#!/usr/bin/env python3
"""Float yardsticks for the dToF depth engine, written independently of golden/dtof_ref.py.

(a) log-matched-filter detection + centroid sub-bin estimator (Poisson ML-style detector);
(b) Coates (1968) pile-up correction of the first-photon histogram followed by the same estimators;
(c) Cramer-Rao bound for the arrival time of a Gaussian IRF (sigma = 1 bin) + uniform background,
    binned Poisson model (TDC floor quantization included), low flux / no pile-up.

All times are in TDC bins measured from the window start; a detection in bin i is centred at i + 0.5.
"""
from __future__ import annotations

import numpy as np
from scipy.special import ndtr

MM_PER_BIN = 37.5


# ------------------------------------------------------------------------------- helpers
def _corr_same(H: np.ndarray, w: np.ndarray) -> np.ndarray:
    """Row-wise correlation with a symmetric odd kernel w (zero padding), 'same' size."""
    n, B = H.shape
    r = len(w) // 2
    P = np.zeros((n, B + 2 * r))
    P[:, r:r + B] = H
    y = np.zeros((n, B))
    for j, wj in enumerate(w):
        y += wj * P[:, j:j + B]
    return y


def coates(H: np.ndarray, n_shots) -> np.ndarray:
    """Coates correction. H: (n, B) first-photon histogram from n_shots shots.
    r_i = -ln(1 - N_i / (N_shots - sum_{j<i} N_j)); returns the corrected per-bin rate times
    N_shots (i.e. pile-up-free expected counts) as float."""
    H = np.asarray(H, float)
    n_shots = np.broadcast_to(np.asarray(n_shots, float), (H.shape[0],))[:, None]
    before = np.cumsum(H, axis=1) - H
    D = n_shots - before
    with np.errstate(divide="ignore", invalid="ignore"):
        x = np.where(D > 0, H / D, 1.0)
        x = np.minimum(x, 1.0 - 1.0 / np.maximum(D + 1.0, 2.0))   # cap when every remaining shot fired
        r = -np.log1p(-x)
    return np.nan_to_num(r) * n_shots


# ------------------------------------------------------------------------------- (a) log-MF + centroid
def gauss_bin_template(sigma=1.0, half=4):
    j = np.arange(-half, half + 1)
    return ndtr((j + 0.5) / sigma) - ndtr((j - 0.5) / sigma)


def logmf_centroid(H: np.ndarray, sigma=1.0, half_win=3) -> dict:
    """Log-matched filter: score_k = sum_i H_i log(1 + s g_{i-k} / b) (Poisson log-likelihood ratio
    of 'pulse at k' vs 'background only'); b = robust background per bin, s = signal estimate.
    Sub-bin: background-subtracted centroid over k +- half_win. Returns t (bins), k, score."""
    H = np.asarray(H, float)
    n, B = H.shape
    b = np.maximum(np.median(H, axis=1), H.mean(axis=1) * 0.5)
    b = np.maximum(b, 0.5 / B)                         # avoid log(inf) for an empty background
    g = gauss_bin_template(sigma)
    raw = _corr_same(H, np.ones(7))
    s = np.maximum(raw.max(axis=1) - 7 * b, 1.0)
    out_k = np.zeros(n, int)
    score = np.zeros(n)
    for i0 in range(0, n, 2048):
        sl = slice(i0, min(n, i0 + 2048))
        w = np.log1p(s[sl, None] * g[None, :] / b[sl, None])            # per-pixel kernel
        Hs = H[sl]
        r = len(g) // 2
        P = np.zeros((Hs.shape[0], B + 2 * r))
        P[:, r:r + B] = Hs
        y = np.zeros_like(Hs)
        for j in range(len(g)):
            y += w[:, j:j + 1] * P[:, j:j + B]
        out_k[sl] = np.argmax(y, axis=1)
        score[sl] = y.max(axis=1)
    idx = out_k[:, None] + np.arange(-half_win, half_win + 1)[None, :]
    ok = (idx >= 0) & (idx < B)
    vals = np.where(ok, H[np.arange(n)[:, None], np.clip(idx, 0, B - 1)], 0.0) - b[:, None]
    vals = np.where(ok, np.maximum(vals, 0.0), 0.0)
    tot = vals.sum(axis=1)
    c = np.where(tot > 0, (vals * idx).sum(axis=1) / np.where(tot > 0, tot, 1), out_k)
    return dict(t=c + 0.5, k=out_k, score=score)


# ------------------------------------------------------------------------------- float parabolic (golden-like)
def mf_parabolic(H: np.ndarray, sigma=1.0) -> dict:
    """Float Gaussian matched filter (exp(-j^2/2sigma^2), j=-3..3), first argmax, parabolic vertex."""
    H = np.asarray(H, float)
    n, B = H.shape
    j = np.arange(-3, 4)
    y = _corr_same(H, np.exp(-j ** 2 / (2 * sigma ** 2)))
    k = np.argmax(y, axis=1)
    r = np.arange(n)
    y0 = y[r, k]
    ym1 = np.where(k > 0, y[r, np.maximum(k - 1, 0)], 0)
    yp1 = np.where(k < B - 1, y[r, np.minimum(k + 1, B - 1)], 0)
    den = 2 * (ym1 - 2 * y0 + yp1)
    with np.errstate(divide="ignore", invalid="ignore"):
        f = np.clip(np.where(den == 0, 0, (ym1 - yp1) / den), -0.5, 0.5)
    return dict(t=k + f + 0.5, k=k)


def coates_estimators(H, n_shots) -> dict:
    C = coates(H, n_shots)
    return dict(parabolic=mf_parabolic(C)["t"], centroid=logmf_centroid(C)["t"])


# ------------------------------------------------------------------------------- (c) CRLB
def crlb_bins(lambda_s, lambda_b, n_shots, tau=400.3, sigma=1.0, n_bins=1024):
    """sqrt(CRLB) on the arrival time (bins) for N shots. Expected counts per bin:
    mu_i = N [lambda_s (Phi((i+1-tau)/s) - Phi((i-tau)/s)) + lambda_b / n_bins]  (no pile-up);
    Fisher I = sum_i (d mu_i / d tau)^2 / mu_i."""
    i = np.arange(n_bins, dtype=float)
    ls = np.atleast_1d(np.asarray(lambda_s, float))[:, None]
    lb = np.atleast_1d(np.asarray(lambda_b, float))[:, None]
    N = np.atleast_1d(np.asarray(n_shots, float))[:, None]
    tau = np.atleast_1d(np.asarray(tau, float))[:, None]
    a, b = (i + 1 - tau) / sigma, (i - tau) / sigma
    mu = N * (ls * (ndtr(a) - ndtr(b)) + lb / n_bins)
    phi = lambda x: np.exp(-0.5 * x * x) / np.sqrt(2 * np.pi)  # noqa: E731
    dmu = N * ls * (phi(b) - phi(a)) / sigma
    fisher = (dmu ** 2 / np.maximum(mu, 1e-300)).sum(axis=1)
    return np.sqrt(1.0 / fisher)


def crlb_mm(*a, **k):
    return crlb_bins(*a, **k) * MM_PER_BIN


def histograms_from_evt(evt: np.ndarray, n_bins=1024):
    """Single-frame stream -> (H[n_pix, n_bins] float, n_pix). Independent decoder."""
    e = np.asarray(evt, np.uint16).astype(np.int64)
    last = (e >> 14) & 1
    pix = np.concatenate(([0], np.cumsum(last)[:-1]))
    hp = ((e >> 15) & 1).astype(bool)
    n_pix = int(last.sum())
    H = np.bincount(pix[hp] * n_bins + (e[hp] & 0x3FF), minlength=n_pix * n_bins)
    return H.reshape(n_pix, n_bins).astype(float), n_pix


if __name__ == "__main__":
    for ls in (0.0025, 0.01, 0.05, 0.2):
        print(f"lambda_s={ls}: sqrt(CRLB) @ lambda_b=0.5, N=1000: {crlb_bins(ls, 0.5, 1000)[0]:.4f} bins "
              f"= {crlb_mm(ls, 0.5, 1000)[0]:.2f} mm")
