"""Seeded binary-mask / gray-image generators shared by every testbench (pyuvm, Verilator, gates).

Every generator returns a uint8 HxW mask with values {0,1}. All arithmetic is int64.
"""
from __future__ import annotations

import numpy as np


def _rng(seed):
    return np.random.default_rng(seed)


def random_density(h, w, p, seed):
    return (_rng(seed).random((h, w)) < p).astype(np.uint8)


def salt(h, w, seed, p=0.03):
    return random_density(h, w, p, seed)


def spiral(h, w, seed=0, gap=2):
    m = np.zeros((h, w), np.uint8)
    t, l, b, r = 0, 0, h - 1, w - 1
    while t <= b and l <= r:
        m[t, l:r + 1] = 1
        m[t:b + 1, r] = 1
        if b - t >= gap:
            m[b, l:r + 1] = 1
        if r - l >= gap:
            m[t + gap:b + 1, l] = 1
        t += gap; l += gap; b -= gap; r -= gap
        # leave the inner gap open at the spiral entry
        if t <= b and l <= r:
            m[t - 1, l - 1] = 0 if (t - 1 >= 0 and l - 1 >= 0) else m[max(t - 1, 0), max(l - 1, 0)]
    return m


def comb(h, w, seed=0, pitch=2, up=True):
    """Teeth hanging from a spine: every tooth gets a new label, all merge at the spine row."""
    m = np.zeros((h, w), np.uint8)
    m[:, ::pitch] = 1
    if up:
        m[h - 1, :] = 1
    else:
        m[0, :] = 1
    return m


def concentric_rings(h, w, seed=0, step=3):
    yy, xx = np.mgrid[0:h, 0:w].astype(np.int64)
    cy, cx = (h - 1) / 2.0, (w - 1) / 2.0
    d = np.maximum(np.abs(yy - cy), np.abs(xx - cx)).astype(np.int64)
    return ((d % step) == 0).astype(np.uint8)


def staircase(h, w, seed=0, step=2):
    """Diagonal staircases that merge left-to-right: produces long merge chains."""
    m = np.zeros((h, w), np.uint8)
    for k in range(0, w + h, step * 2):
        for y in range(h):
            x = k - y
            if 0 <= x < w:
                m[y, x] = 1
    m[h - 1, :] = 1
    return m


def u_shape(h, w, seed=0):
    m = np.zeros((h, w), np.uint8)
    m[:, 0] = 1; m[:, w - 1] = 1; m[h - 1, :] = 1
    return m


def w_shape(h, w, seed=0, arms=4):
    m = np.zeros((h, w), np.uint8)
    xs = np.linspace(0, w - 1, arms).round().astype(np.int64)
    for x in xs:
        m[:, x] = 1
    # alternate bottom / top connectors: W/N zig-zag forces merges in the last rows
    for i in range(len(xs) - 1):
        row = h - 1 if i % 2 == 0 else 0
        m[row, xs[i]:xs[i + 1] + 1] = 1
    return m


def dot_lattice(h, w, seed=0, spacing=2):
    m = np.zeros((h, w), np.uint8)
    m[::spacing, ::spacing] = 1
    return m


def single_pixel(h, w, seed=0):
    r = _rng(seed)
    m = np.zeros((h, w), np.uint8)
    m[r.integers(h), r.integers(w)] = 1
    return m


def full(h, w, seed=0):
    return np.ones((h, w), np.uint8)


def empty(h, w, seed=0):
    return np.zeros((h, w), np.uint8)


def border_blobs(h, w, seed=0):
    m = np.zeros((h, w), np.uint8)
    m[0, :] = 1; m[:, 0] = 1
    m[h - 1, w // 2:] = 1; m[h // 2:, w - 1] = 1
    return m


def checkerboard(h, w, seed=0):
    yy, xx = np.mgrid[0:h, 0:w]
    return ((yy + xx) % 2 == 0).astype(np.uint8)


def random_rects(h, w, seed, n=20):
    r = _rng(seed)
    m = np.zeros((h, w), np.uint8)
    for _ in range(n):
        y0, x0 = r.integers(h), r.integers(w)
        hh, ww = r.integers(1, max(2, h // 4)), r.integers(1, max(2, w // 4))
        m[y0:y0 + hh, x0:x0 + ww] = 1
    return m


def blobs_gray(h, w, seed, n=12):
    """Gray image with Gaussian blobs + noise (for binarize/morph paths)."""
    r = _rng(seed)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
    img = np.zeros((h, w))
    for _ in range(n):
        cy, cx = r.uniform(0, h), r.uniform(0, w)
        s = r.uniform(2, max(3, min(h, w) / 6))
        img += r.uniform(80, 255) * np.exp(-((yy - cy) ** 2 + (xx - cx) ** 2) / (2 * s * s))
    img += r.normal(0, 20, (h, w))
    return np.clip(img, 0, 255).astype(np.uint8)


def pcb_defect_mask(h, w, seed):
    """Synthetic PCB-defect difference mask (re-implemented idea of pcb-aoi; no shared code):
    golden board of traces/pads, a defective copy with opens/shorts/spurs/missing pads, XOR difference."""
    if h < 16 or w < 16:
        return pcb_defect_mask(max(h, 16), max(w, 16), seed)[:h, :w].copy()
    r = _rng(seed)
    g = np.zeros((h, w), np.uint8)
    for _ in range(max(4, h // 12)):
        y = int(r.integers(2, h - 2)); x0 = int(r.integers(0, w // 2)); x1 = int(r.integers(w // 2, w))
        g[y:y + 2, x0:x1] = 1
    for _ in range(max(4, w // 12)):
        x = int(r.integers(2, w - 2)); y0 = int(r.integers(0, h // 2)); y1 = int(r.integers(h // 2, h))
        g[y0:y1, x:x + 2] = 1
    for _ in range(max(3, (h * w) // 800)):
        y, x = int(r.integers(3, h - 6)), int(r.integers(3, w - 6))
        g[y:y + 5, x:x + 5] = 1
    d = g.copy()
    for _ in range(int(r.integers(3, 9))):
        kind = r.integers(4)
        y, x = int(r.integers(0, h - 4)), int(r.integers(0, w - 4))
        s = int(r.integers(1, 4))
        if kind == 0:
            d[y:y + s, x:x + s] = 0      # open / mouse bite
        elif kind == 1:
            d[y:y + s, x:x + s] = 1      # short / copper splash
        elif kind == 2:
            d[y:y + 1, x:x + 3 * s] = 1  # spur
        else:
            d[y:y + 4, x:x + 4] ^= 1     # missing / extra pad fragment
    return (g ^ d).astype(np.uint8)


SHAPES = {
    "random": lambda h, w, s: random_density(h, w, _rng(s).uniform(0.05, 0.95), s),
    "salt": salt,
    "spiral": lambda h, w, s: spiral(h, w, s, gap=2 + (s % 3)),
    "comb_up": lambda h, w, s: comb(h, w, s, pitch=2 + s % 3, up=True),
    "comb_down": lambda h, w, s: comb(h, w, s, pitch=2 + s % 3, up=False),
    "rings": lambda h, w, s: concentric_rings(h, w, s, step=2 + s % 3),
    "staircase": lambda h, w, s: staircase(h, w, s, step=1 + s % 3),
    "u": u_shape,
    "w": lambda h, w, s: w_shape(h, w, s, arms=3 + s % 5),
    "lattice2": lambda h, w, s: dot_lattice(h, w, s, 2),
    "lattice3": lambda h, w, s: dot_lattice(h, w, s, 3),
    "lattice5": lambda h, w, s: dot_lattice(h, w, s, 5),
    "single": single_pixel,
    "full": full,
    "empty": empty,
    "border": border_blobs,
    "checker": checkerboard,
    "rects": random_rects,
    "pcb": pcb_defect_mask,
}


def shape(name, h, w, seed):
    m = SHAPES[name](h, w, seed)
    assert m.dtype == np.uint8 and m.shape == (h, w)
    return m
