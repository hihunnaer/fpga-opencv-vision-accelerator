"""Reference + stimulus helpers for the conv-engine testbenches.

The expected output is built ONLY from streamdet.golden.conv_acc / golden.requant.
"""
from __future__ import annotations

import os
import sys

import numpy as np

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, os.path.join(REPO, "python"))

from streamdet import golden, romfmt  # noqa: E402


def random_params(seed: int, cin: int, cout: int, k: int, out_kind: int, allow_m8: bool = False):
    """Random int4 weights + per-channel requant params, mixing 'normal' channels with extremes:
    M0=1, M0=65535, shift=1, shift=47, huge negative bias (all-zero / -32768 output), huge
    positive bias (saturation), all-+7 / all--7 filters."""
    rng = np.random.default_rng(seed)
    lo = -8 if allow_m8 else -7
    w = rng.integers(lo, 8, size=(cout, cin, k, k)).astype(np.int64)
    fan = cin * k * k
    std = np.sqrt(fan) * 4.3 * 110.0
    target = 70.0 if out_kind == 0 else 3000.0
    b = np.zeros(cout, np.int64)
    m = np.zeros(cout, np.int64)
    s = np.zeros(cout, np.int64)
    cats = ["normal", "m1", "m65535", "s1", "s47", "negbias", "posbias", "w+7", "w-7", "normal",
            "normal", "zero_w"]
    for co in range(cout):
        cat = cats[co % len(cats)] if co < len(cats) else rng.choice(
            ["normal"] * 6 + cats[1:])
        mm = int(rng.integers(16384, 65536))
        ss = int(np.clip(np.round(np.log2(std * mm / target)), 1, 47))
        bb = int(rng.integers(-3000, 3000))
        if cat == "m1":
            mm = 1
            ss = int(rng.integers(1, 6))
        elif cat == "m65535":
            mm = 65535
        elif cat == "s1":
            ss = 1
            mm = int(rng.integers(1, 65536))
        elif cat == "s47":
            ss = 47
            mm = 65535
            bb = int(rng.integers(-(1 << 30), 1 << 30))
        elif cat == "negbias":
            bb = -(1 << 30) - int(rng.integers(0, 1 << 20))
        elif cat == "posbias":
            bb = (1 << 30) + int(rng.integers(0, 1 << 20))
            ss = int(rng.integers(1, 20))
        elif cat == "w+7":
            w[co] = 7
        elif cat == "w-7":
            w[co] = -7
            bb = int(rng.integers(0, 1 << 22))
        elif cat == "zero_w":
            w[co] = 0
            bb = int(rng.integers(-(1 << 24), 1 << 24))
        b[co], m[co], s[co] = bb, mm, ss
    return w, b, m, s


def write_roms(dirpath: str, w, b, m, s, simd: int, pe: int):
    os.makedirs(dirpath, exist_ok=True)
    wf = os.path.join(dirpath, "w.hex")
    qf = os.path.join(dirpath, "q.hex")
    romfmt.write_weight_rom(wf, w, simd, pe)
    romfmt.write_qparam_rom(qf, b, m, s)
    np.savez(os.path.join(dirpath, "params.npz"), w=w, b=b, m=m, s=s)
    return wf, qf


def random_image(rng, cin: int, h: int, w: int, style: str = "mixed"):
    if style == "zeros":
        return np.zeros((cin, h, w), np.int64)
    if style == "ones255":
        return np.full((cin, h, w), 255, np.int64)
    x = rng.integers(0, 256, size=(cin, h, w)).astype(np.int64)
    # runs of 0 and 255
    for _ in range(int(rng.integers(1, 4))):
        c = int(rng.integers(0, cin))
        r0, c0 = int(rng.integers(0, h)), int(rng.integers(0, w))
        r1, c1 = int(rng.integers(r0, h)) + 1, int(rng.integers(c0, w)) + 1
        x[c, r0:r1, c0:c1] = 0 if rng.random() < 0.5 else 255
    if rng.random() < 0.3:
        x[:, int(rng.integers(0, h)), :] = 255
    return x


def expected_vectors(x, w, b, m, s, out_kind: int):
    """List of (packed int, sof, eol) per output pixel in raster order."""
    acc = golden.conv_acc(x.astype(np.int64), w.astype(np.int64))
    y = golden.requant(acc, b, m, s, "u8" if out_kind == 0 else "s16")
    cout, h, wd = y.shape
    ob = 8 if out_kind == 0 else 16
    mask = (1 << ob) - 1
    out = []
    for r in range(h):
        for c in range(wd):
            v = 0
            for co in range(cout):
                v |= (int(y[co, r, c]) & mask) << (co * ob)
            out.append((v, int(r == 0 and c == 0), int(c == wd - 1)))
    return out


def pack_pixels(x):
    """(CIN,H,W) -> list of packed ints in raster order (channel c at [8c +: 8])."""
    cin, h, wd = x.shape
    out = []
    for r in range(h):
        for c in range(wd):
            v = 0
            for ci in range(cin):
                v |= int(x[ci, r, c]) << (8 * ci)
            out.append((v, int(r == 0 and c == 0), int(c == wd - 1)))
    return out
