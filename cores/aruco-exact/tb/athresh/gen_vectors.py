#!/usr/bin/env python3
"""Test-vector generator for ae_athresh.

Writes build/athresh/vectors.bin (read by tb/athresh/tb_athresh.cpp):
    int32 magic 0x32485441 ('ATH2'), int32 nframes
    per frame: int32 W, H, k0, k1, k2, idelta, nsend, exp_err_short, exp_err_tlast
               uint8 src[H*W] ; uint8 exp[H*W] ; uint8 tlast[nsend]
    exp bit i = 1 <=> window i output 255.
    nsend < W*H: short frame -- only the first nsend pixels are sent, then the next frame's
    SOF; src holds 0 for the missing pixels and exp is the threshold of that padded image.
    tlast: TLAST value driven with each sent beat (possibly wrong); exp_err_tlast = number of
    sent beats with tlast != (x == W-1).
Expected outputs come from golden/aexact/athresh.py and are cross-checked here against
cv2.adaptiveThreshold(src, 255, MEAN_C, THRESH_BINARY_INV, k, C) directly.
"""
import math
import os
import struct
import sys

import numpy as np
import cv2

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "golden"))
from aexact import athresh  # noqa: E402

MAX_W, MAX_H = 320, 240
KS = [3, 5, 7, 9, 11, 13, 15, 17, 19, 21, 23]


def img_const(w, h, v, rng):
    return np.full((h, w), v, np.uint8)


def img_noise(w, h, v, rng):
    return rng.integers(0, 256, (h, w), dtype=np.uint8)


def img_grad(w, h, v, rng):
    yy, xx = np.mgrid[0:h, 0:w]
    a, b = rng.uniform(-3, 3, 2)
    g = 128 + a * (xx - w / 2) + b * (yy - h / 2) + 20 * np.sin(xx / 7.0 + yy / 11.0)
    return np.clip(np.round(g), 0, 255).astype(np.uint8)


def img_blur(w, h, v, rng):
    n = rng.integers(0, 256, (h, w), dtype=np.uint8)
    if w >= 3 and h >= 3:
        n = cv2.GaussianBlur(n, (0, 0), 1.5)
    return n


def img_marker(w, h, v, rng):
    """Bright background, dark squares with inner bits, plus noise and illumination ramp."""
    im = np.full((h, w), 200, np.float64)
    for _ in range(max(1, (w * h) // 2500)):
        s = int(rng.integers(4, max(5, min(w, h) // 2 + 1)))
        x0 = int(rng.integers(0, max(1, w - s + 1)))
        y0 = int(rng.integers(0, max(1, h - s + 1)))
        im[y0:y0 + s, x0:x0 + s] = 30
        c = max(1, s // 4)
        bits = rng.integers(0, 2, (2, 2))
        for by in range(2):
            for bx in range(2):
                if bits[by, bx]:
                    im[y0 + c + by * c:y0 + c + (by + 1) * c, x0 + c + bx * c:x0 + c + (bx + 1) * c] = 220
    yy, xx = np.mgrid[0:h, 0:w]
    im = im * (0.6 + 0.4 * xx / max(1, w)) + rng.normal(0, 6, (h, w))
    return np.clip(np.round(im), 0, 255).astype(np.uint8)


def img_checker(w, h, v, rng):
    yy, xx = np.mgrid[0:h, 0:w]
    return np.where(((xx // 3) + (yy // 2)) % 2 == 0, 10, 245).astype(np.uint8)


def img_extreme(w, h, v, rng):
    """Only 0/255 pixels -> box sums at the extremes (S = 0 .. 255*A)."""
    return (rng.integers(0, 2, (h, w)) * 255).astype(np.uint8)


GENS = {"c0": lambda w, h, r: img_const(w, h, 0, r),
        "c255": lambda w, h, r: img_const(w, h, 255, r),
        "noise": lambda w, h, r: img_noise(w, h, 0, r),
        "grad": lambda w, h, r: img_grad(w, h, 0, r),
        "blur": lambda w, h, r: img_blur(w, h, 0, r),
        "marker": lambda w, h, r: img_marker(w, h, 0, r),
        "checker": lambda w, h, r: img_checker(w, h, 0, r),
        "extreme": lambda w, h, r: img_extreme(w, h, 0, r)}


def cases(rng):
    out = []
    add = lambda w, h, ks, C, g: out.append((w, h, tuple(ks), C, g))
    # tiny / degenerate geometry, all smaller than the windows
    add(1, 1, (3, 13, 23), 7, "noise")
    add(1, 1, (23, 3, 5), -3, "c255")
    add(1, 1, (5, 7, 21), 0, "c0")
    add(1, 9, (3, 13, 23), 7, "noise")
    add(9, 1, (3, 13, 23), 7, "noise")
    add(1, 40, (5, 7, 21), 2.5, "grad")
    add(40, 1, (5, 7, 21), -2.5, "grad")
    add(1, 240, (3, 13, 23), 7, "noise")
    add(320, 1, (3, 13, 23), 7, "noise")
    add(2, 2, (3, 13, 23), 7, "noise")
    add(2, 2, (5, 7, 21), -1, "extreme")
    add(3, 3, (3, 3, 3), 0, "noise")
    add(2, 3, (23, 23, 23), 1.5, "noise")
    add(5, 4, (3, 13, 23), 7, "noise")
    add(4, 5, (21, 7, 5), 7, "grad")
    add(11, 9, (13, 11, 9), 3, "noise")
    add(12, 12, (23, 23, 23), -7.5, "noise")
    add(22, 23, (3, 13, 23), 7, "marker")
    add(23, 22, (5, 7, 21), 7, "noise")
    add(23, 23, (23, 21, 19), 7, "noise")
    add(24, 24, (3, 13, 23), 7, "noise")
    add(25, 26, (17, 15, 3), 4.75, "blur")
    add(31, 33, (19, 9, 11), -0.5, "grad")
    add(33, 31, (3, 5, 7), 7, "checker")
    add(32, 32, (3, 13, 23), 7, "extreme")
    add(47, 13, (5, 7, 21), 7, "marker")
    add(13, 47, (5, 7, 21), 7, "marker")
    # constant images (every k, both extremes and several C)
    add(40, 30, (3, 13, 23), 7, "c0")
    add(40, 30, (3, 13, 23), 7, "c255")
    add(40, 30, (3, 13, 23), 0, "c0")
    add(40, 30, (3, 13, 23), 0, "c255")
    add(40, 30, (5, 7, 21), -1, "c0")
    add(40, 30, (5, 7, 21), 1, "c255")
    add(17, 29, (9, 15, 17), 255, "c255")
    add(17, 29, (9, 15, 17), -256, "c0")
    # every odd k at least once per window position, mixed C (fractional, negative)
    for i, k in enumerate(KS):
        ks = (k, KS[(i + 4) % len(KS)], KS[(i + 7) % len(KS)])
        C = [7, 0, -3, 2.5, -2.5, 7.9, -7.1, 0.5, -0.5, 12, -12][i]
        g = ["noise", "grad", "blur", "marker", "extreme", "checker"][i % 6]
        add(int(rng.integers(20, 90)), int(rng.integers(20, 70)), ks, C, g)
    # ArUco default and other combos on realistic-size scenes
    add(64, 48, (3, 13, 23), 7, "marker")
    add(100, 75, (3, 13, 23), 7, "marker")
    add(160, 120, (5, 7, 21), 7, "marker")
    add(160, 120, (3, 13, 23), 3.3, "blur")
    add(127, 95, (21, 5, 7), -4.2, "grad")
    add(319, 239, (3, 13, 23), 7, "marker")
    # MAX_W x MAX_H
    add(320, 240, (3, 13, 23), 7, "marker")
    add(320, 240, (5, 7, 21), 7, "noise")
    add(320, 240, (23, 3, 13), -2.5, "grad")
    add(320, 240, (3, 13, 23), 7, "c255")
    # random everything
    gens = list(GENS)
    while len(out) < 80:
        w = int(rng.choice([1, 2, 3, rng.integers(1, 30), rng.integers(1, MAX_W + 1)]))
        h = int(rng.choice([1, 2, 3, rng.integers(1, 30), rng.integers(1, 60)]))
        ks = tuple(int(x) for x in rng.choice(KS, 3))
        C = float(np.round(rng.uniform(-20, 20), 2))
        add(w, h, ks, C, gens[int(rng.integers(0, len(gens)))])
    return out


def err_cases(rng):
    """Framing-error frames (short frames, bad TLAST); each is followed by a normal frame."""
    out = []
    def add(w, h, ks, C, g, nsend=None, tl=None):
        out.append((w, h, tuple(ks), C, g, nsend, tl))
    nrm = lambda: add(int(rng.integers(5, 60)), int(rng.integers(5, 40)), (3, 13, 23), 7, "marker")
    add(40, 30, (3, 13, 23), 7, "marker", nsend=40 * 30 - 1); nrm()          # short by 1 pixel
    add(40, 30, (5, 7, 21), 3, "noise", nsend=40 * 10); nrm()               # short by 20 rows
    add(40, 30, (3, 13, 23), 7, "grad", nsend=7 * 40 + 13); nrm()           # SOF mid row
    add(40, 30, (23, 3, 5), -2, "noise", nsend=1)                           # only the SOF pixel
    add(33, 21, (3, 13, 23), 7, "blur", nsend=33 * 5 + 2); nrm()            # two short in a row
    add(1, 9, (3, 13, 23), 7, "noise", nsend=4); nrm()                      # W=1 short
    add(9, 1, (3, 13, 23), 7, "noise", nsend=8); nrm()                      # H=1 short
    add(320, 240, (3, 13, 23), 7, "marker", nsend=320 * 100 + 5); nrm()     # MAX size short
    add(40, 30, (3, 13, 23), 7, "marker", tl="early"); nrm()
    add(40, 30, (5, 7, 21), 7, "noise", tl="late"); nrm()
    add(40, 30, (3, 13, 23), 7, "grad", tl="missing"); nrm()
    add(40, 30, (3, 13, 23), 7, "noise", tl="random"); nrm()
    add(1, 12, (3, 13, 23), 7, "noise", tl="random"); nrm()
    add(50, 20, (9, 11, 13), 1.5, "noise", nsend=50 * 7 + 30, tl="random"); nrm()  # both
    for _ in range(6):                                                      # random mix
        w, h = int(rng.integers(1, 80)), int(rng.integers(1, 50))
        n = int(rng.integers(1, w * h + 1))
        add(w, h, tuple(int(x) for x in rng.choice(KS, 3)), float(np.round(rng.uniform(-9, 9), 2)),
            "noise", nsend=n if n < w * h else None, tl="random" if rng.random() < 0.5 else None)
        nrm()
    return out


def make_tlast(w, h, nsend, mode, rng):
    x = np.arange(nsend) % w
    good = (x == w - 1).astype(np.uint8)
    tl = good.copy()
    if mode == "early":        # TLAST one pixel early on some rows (W>1)
        for r in range(0, nsend // w, 3):
            if w > 1:
                tl[r * w + w - 1] = 0
                tl[r * w + w - 2] = 1
    elif mode == "late":       # TLAST on the first pixel of the next row instead
        for r in range(0, nsend // w - 1, 4):
            tl[r * w + w - 1] = 0
            tl[(r + 1) * w] = 1
    elif mode == "missing":
        for r in range(1, nsend // w, 2):
            tl[r * w + w - 1] = 0
    elif mode == "random":
        flip = rng.random(nsend) < 0.05
        tl ^= flip.astype(np.uint8)
    return tl, int(np.count_nonzero(tl != good))


def main():
    outdir = os.path.join(ROOT, "build", "athresh")
    os.makedirs(outdir, exist_ok=True)
    rng = np.random.default_rng(20261205)
    rng_err = np.random.default_rng(777)
    cs = [c + (None, None) for c in cases(rng)] + err_cases(rng_err)
    assert cs[-1][5] is None and cs[-1][6] is None, "last frame must be complete"
    buf = [struct.pack("<ii", 0x32485441, len(cs))]
    npix = 0
    cv_checked = 0
    n_short = n_tl = 0
    for (w, h, ks, C, g, nsend, tlm) in cs:
        assert 1 <= w <= MAX_W and 1 <= h <= MAX_H
        src = GENS[g](w, h, rng)
        assert src.shape == (h, w) and src.dtype == np.uint8
        short = nsend is not None and nsend < w * h
        if nsend is None:
            nsend = w * h
        if short:   # missing pixels are padded with 0 by the block
            flat = src.reshape(-1).copy()
            flat[nsend:] = 0
            src = flat.reshape(h, w)
        tl, ntl = make_tlast(w, h, nsend, tlm, rng_err)
        n_short += int(short)
        n_tl += ntl
        idelta = math.floor(C)
        assert -256 <= idelta <= 255
        exp = np.zeros((h, w), np.uint8)
        for i, k in enumerate(ks):
            gold = athresh.adaptive_threshold(src, k, C, inverse=True)
            ref = cv2.adaptiveThreshold(src, 255, cv2.ADAPTIVE_THRESH_MEAN_C,
                                        cv2.THRESH_BINARY_INV, k, C)
            if not np.array_equal(gold, ref):
                sys.exit("golden != cv2 for W=%d H=%d k=%d C=%s gen=%s" % (w, h, k, C, g))
            cv_checked += 1
            exp |= ((gold == 255).astype(np.uint8) << i)
        buf.append(struct.pack("<9i", w, h, ks[0], ks[1], ks[2], idelta, nsend, int(short), ntl))
        buf.append(src.tobytes())
        buf.append(exp.tobytes())
        buf.append(tl.tobytes())
        npix += w * h
    path = os.path.join(outdir, "vectors.bin")
    with open(path, "wb") as f:
        f.write(b"".join(buf))
    with open(os.path.join(outdir, "vectors.txt"), "w") as f:
        for n, (w, h, ks, C, g, ns, tlm) in enumerate(cs):
            f.write("%3d W=%3d H=%3d k=%s C=%s idelta=%d gen=%s%s%s\n"
                    % (n, w, h, ks, C, math.floor(C), g,
                       " nsend=%d" % ns if ns is not None else "",
                       " tlast=%s" % tlm if tlm else ""))
    print("wrote %s: %d frames, %d pixels; golden == cv2.adaptiveThreshold for all %d (frame,k); "
          "%d short frames, %d bad-TLAST beats expected" % (path, len(cs), npix, cv_checked, n_short, n_tl))


if __name__ == "__main__":
    main()
