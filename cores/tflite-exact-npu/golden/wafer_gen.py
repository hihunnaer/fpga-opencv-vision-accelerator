"""Procedural 28x28 wafer-map generator (SYNTHETIC; classes imitate WM-811K failure patterns).

pixel 0 = off-wafer, 128 = passing die, 255 = failing die. numpy default_rng(0).
9 classes x 1,100 maps; seeded permutation; first 7,900 = train, last 2,000 = test.
"""
from __future__ import annotations

import numpy as np

CLASSES = ["none", "center", "donut", "edge-loc", "edge-ring", "loc", "near-full", "random", "scratch"]
N = 28
PER_CLASS = 1100


def _one(rng, cls):
    c = (N - 1) / 2.0
    yy, xx = np.mgrid[0:N, 0:N].astype(np.float64)
    dy, dx = yy - c, xx - c
    r = np.hypot(dy, dx)
    th = np.arctan2(dy, dx)
    R = N / 2 - 0.5 - rng.uniform(0, 1.5)
    on = r <= R
    p = np.full((N, N), rng.uniform(0.01, 0.06))
    name = CLASSES[cls]
    if name == "center":
        p[r < rng.uniform(0.18, 0.35) * R] += 0.9
    elif name == "donut":
        r0 = rng.uniform(0.3, 0.5) * R
        wd = rng.uniform(0.15, 0.3) * R
        p[np.abs(r - r0) < wd / 2] += 0.85
    elif name == "edge-loc":
        a0 = rng.uniform(-np.pi, np.pi)
        da = rng.uniform(0.3, 0.8)
        dth = np.angle(np.exp(1j * (th - a0)))
        p[(r > rng.uniform(0.7, 0.85) * R) & (np.abs(dth) < da)] += 0.85
    elif name == "edge-ring":
        p[r > rng.uniform(0.82, 0.9) * R] += 0.85
    elif name == "loc":
        rad = rng.uniform(2, 4.5)
        d = rng.uniform(0.2, 0.6) * R
        a0 = rng.uniform(-np.pi, np.pi)
        cy, cx = c + d * np.sin(a0), c + d * np.cos(a0)
        p[np.hypot(yy - cy, xx - cx) < rad] += 0.85
    elif name == "near-full":
        p += rng.uniform(0.6, 0.85)
    elif name == "random":
        p += rng.uniform(0.15, 0.35)
    elif name == "scratch":
        L = rng.uniform(0.6, 1.4) * R
        py, px = c + rng.uniform(-0.5, 0.5, 2) * R
        a0 = rng.uniform(0, np.pi)
        t = np.linspace(-L / 2, L / 2, 60)
        sy = py + t * np.sin(a0) + rng.uniform(-0.3, 0.3, 60)
        sx = px + t * np.cos(a0) + rng.uniform(-0.3, 0.3, 60)
        iy, ix = np.rint(sy).astype(int), np.rint(sx).astype(int)
        ok = (iy >= 0) & (iy < N) & (ix >= 0) & (ix < N)
        p[iy[ok], ix[ok]] = 0.95
    fail = rng.random((N, N)) < np.minimum(p, 1.0)
    img = np.where(on, np.where(fail, 255, 128), 0).astype(np.uint8)
    return img


def generate():
    rng = np.random.default_rng(0)
    X = np.zeros((9 * PER_CLASS, N, N), np.uint8)
    y = np.zeros(9 * PER_CLASS, np.int64)
    k = 0
    for cls in range(9):
        for _ in range(PER_CLASS):
            X[k] = _one(rng, cls)
            y[k] = cls
            k += 1
    perm = rng.permutation(len(y))
    X, y = X[perm], y[perm]
    return (X[:7900], y[:7900]), (X[7900:], y[7900:])


if __name__ == "__main__":
    (xt, yt), (xs, ys) = generate()
    print(xt.shape, xs.shape, np.bincount(ys, minlength=9))
