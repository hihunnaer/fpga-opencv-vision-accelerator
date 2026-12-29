"""v2.1: synthetic 96x96 RGB "shapes" data set, generated in code (no downloads), fixed seeds.

Classes: 0 = none (background only), 1 = circle, 2 = square (random rotation), 3 = triangle (random rotation).
Background: random colour with a random linear gradient; shape: random colour (with a minimum contrast to the
local background), random position and size; additive Gaussian noise; uint8 HWC.
"""
from __future__ import annotations

import numpy as np

CLASSES = ["none", "circle", "square", "triangle"]


def _one(rng, H, W, cls):
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float64)
    bg = rng.uniform(0, 255, 3)
    gdir = rng.uniform(-1, 1, 2)
    gamp = rng.uniform(0, 60)
    grad = ((yy / H - 0.5) * gdir[0] + (xx / W - 0.5) * gdir[1])[..., None] * gamp
    img = bg[None, None, :] + grad
    if cls:
        r = rng.uniform(0.12, 0.32) * min(H, W)
        cy = rng.uniform(r, H - r)
        cx = rng.uniform(r, W - r)
        while True:
            col = rng.uniform(0, 255, 3)
            if np.abs(col - bg).max() > 70:
                break
        dy, dx = yy - cy, xx - cx
        if cls == 1:
            m = dy * dy + dx * dx <= r * r
        else:
            th = rng.uniform(0, 2 * np.pi)
            c, s = np.cos(th), np.sin(th)
            u, v = c * dx + s * dy, -s * dx + c * dy
            if cls == 2:
                h = r * 0.8
                m = (np.abs(u) <= h) & (np.abs(v) <= h)
            else:
                m = np.ones_like(u, bool)
                for k in range(3):
                    a = th + 2 * np.pi * k / 3
                    m &= (np.cos(a) * dx + np.sin(a) * dy) <= r * 0.5
        img = np.where(m[..., None], col[None, None, :], img)
    img = img + rng.normal(0, rng.uniform(2, 12), img.shape)
    return np.clip(np.round(img), 0, 255).astype(np.uint8)


def generate(n, seed, H=96, W=96):
    rng = np.random.default_rng(seed)
    y = rng.integers(0, len(CLASSES), n).astype(np.int64)
    x = np.stack([_one(rng, H, W, int(c)) for c in y])
    return x, y


def make_npz(path, n_train=4000, n_test=1000, H=96, W=96):
    xtr, ytr = generate(n_train, 2101, H, W)
    xte, yte = generate(n_test, 2102, H, W)
    np.savez_compressed(path, x_train=xtr, y_train=ytr, x_test=xte, y_test=yte)
    return xtr, ytr, xte, yte
