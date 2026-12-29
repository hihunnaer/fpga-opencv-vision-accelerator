#!/usr/bin/env python3
"""Test-vector generator for ae_fbuf + 3 x ae_tracer.

Each frame has a size W x H and three binary planes (plane p = bit p of the pixel byte).
Expected output per frame/plane = golden contours.trace_all() in discovery order,
truncated to MAX_CONTOURS (ovf flag = count >= MAX_CONTOURS, see ae_tracer contract).

Files (little-endian int32 unless stated):
  images.bin : nframes, then per frame: W, H, W*H uint8 (3 plane bits per pixel)
  expect.bin : nframes, then per frame, per plane: nc, ovf, then nc x (npts, npts x (x, y))
"""
import argparse
import os
import sys

import numpy as np
import cv2

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "golden"))
from aexact import contours as gc  # noqa: E402
from aexact import athresh as ga  # noqa: E402


def noise(rng, h, w, p):
    return (rng.random((h, w)) < p).astype(np.uint8)


def blocky(rng, h, w, p, k):
    sh, sw = (h + k - 1) // k + 1, (w + k - 1) // k + 1
    b = noise(rng, sh, sw, p)
    big = np.kron(b, np.ones((k, k), np.uint8))
    oy, ox = rng.integers(0, k), rng.integers(0, k)
    return big[oy:oy + h, ox:ox + w].copy()


def nested_squares(h, w, step=2, off=0):
    img = np.zeros((h, w), np.uint8)
    yy, xx = np.mgrid[0:h, 0:w]
    d = np.minimum(np.minimum(yy, h - 1 - yy), np.minimum(xx, w - 1 - xx))
    img[((d + off) // step) % 2 == 0] = 1
    return img


def rings(h, w, period=4, thick=2, cx=None, cy=None):
    cx = w / 2 if cx is None else cx
    cy = h / 2 if cy is None else cy
    yy, xx = np.mgrid[0:h, 0:w]
    r = np.sqrt((yy - cy) ** 2 + (xx - cx) ** 2)
    return ((r.astype(np.int64) % period) < thick).astype(np.uint8)


def holes(rng, h, w, n=6):
    img = np.zeros((h, w), np.uint8)
    for _ in range(n):
        x0, y0 = rng.integers(0, max(1, w - 4)), rng.integers(0, max(1, h - 4))
        bw, bh = rng.integers(3, max(4, w // 2)), rng.integers(3, max(4, h // 2))
        img[y0:y0 + bh, x0:x0 + bw] = 1
        for _ in range(rng.integers(1, 6)):
            hx = rng.integers(x0 + 1, max(x0 + 2, min(w - 1, x0 + bw - 1)))
            hy = rng.integers(y0 + 1, max(y0 + 2, min(h - 1, y0 + bh - 1)))
            hw_, hh_ = rng.integers(1, 5), rng.integers(1, 5)
            img[hy:hy + hh_, hx:hx + hw_] = 0
    return img


def lines(rng, h, w, n=12, thick=1):
    img = np.zeros((h, w), np.uint8)
    for _ in range(n):
        p0 = (int(rng.integers(-5, w + 5)), int(rng.integers(-5, h + 5)))
        p1 = (int(rng.integers(-5, w + 5)), int(rng.integers(-5, h + 5)))
        cv2.line(img, p0, p1, 1, thick, lineType=cv2.LINE_8)
    return img


def hv_lines(h, w, period=3, vertical=False):
    img = np.zeros((h, w), np.uint8)
    if vertical:
        img[:, ::period] = 1
    else:
        img[::period, :] = 1
    return img


def diagonals(h, w, period=4, anti=False):
    yy, xx = np.mgrid[0:h, 0:w]
    s = (xx - yy) if anti else (xx + yy)
    return ((s % period) == 0).astype(np.uint8)


def checker(h, w, cell=1, phase=0):
    yy, xx = np.mgrid[0:h, 0:w]
    return (((yy // cell) + (xx // cell) + phase) % 2).astype(np.uint8)


def spiral(h, w):
    img = np.zeros((h, w), np.uint8)
    top, left, bot, right = 0, 0, h - 1, w - 1
    while top <= bot and left <= right:
        img[top, left:right + 1] = 1
        img[top:bot + 1, right] = 1
        if bot - top >= 2:
            img[bot, left:right + 1] = 1
        if right - left >= 2:
            img[top + 2:bot + 1, left] = 1
        top += 2
        left += 2
        bot -= 2
        right -= 2
        if top <= bot and left <= right:
            img[top - 1, left - 1] = 1  # connect to next turn
    return img


def border_objects(rng, h, w):
    img = np.zeros((h, w), np.uint8)
    img[0, :] = 1
    img[-1, :] = 1
    img[:, 0] = 1
    img[:, -1] = 1
    if h > 6 and w > 6:
        img[2:h - 2, 2:w - 2] = noise(rng, h - 4, w - 4, 0.4)
        img[h // 2, :] = 1
        img[:, w // 2] = 1
    return img


def shapes(rng, h, w, n=8):
    img = np.zeros((h, w), np.uint8)
    for _ in range(n):
        c = (int(rng.integers(0, w)), int(rng.integers(0, h)))
        r = int(rng.integers(1, max(2, min(h, w) // 3)))
        if rng.random() < 0.5:
            cv2.circle(img, c, r, int(rng.integers(0, 2)), int(rng.choice([-1, 1, 2])))
        else:
            q = rng.integers(0, max(w, h), size=4)
            cv2.rectangle(img, (int(q[0]), int(q[1])), (int(q[2]) % w, int(q[3]) % h),
                          int(rng.integers(0, 2)), int(rng.choice([-1, 1, 3])))
    return img


def athresh_planes(rng, h, w, C=None):
    src = rng.integers(0, 256, (h, w)).astype(np.uint8)
    sig = float(rng.choice([0.8, 1.5, 3.0, 6.0]))
    src = cv2.GaussianBlur(src, (0, 0), sig)
    # add some marker-like dark squares
    for _ in range(int(rng.integers(0, 6))):
        s = int(rng.integers(4, max(5, min(h, w) // 2)))
        x0, y0 = int(rng.integers(0, max(1, w - s))), int(rng.integers(0, max(1, h - s)))
        src[y0:y0 + s, x0:x0 + s] = np.clip(src[y0:y0 + s, x0:x0 + s].astype(int) - 80, 0, 255)
    C = 7 if C is None else C
    ks = ga.aruco_windows()
    return [(ga.adaptive_threshold(src, k, C) != 0).astype(np.uint8) for k in ks]


def build_frames(seed, max_w, max_h):
    rng = np.random.default_rng(seed)
    F = []

    def add(planes, tag):
        h, w = planes[0].shape
        assert 1 <= w <= max_w and 1 <= h <= max_h, (tag, w, h)
        F.append((tag, [np.ascontiguousarray(p, np.uint8) for p in planes]))

    def rsize(lo_w=1, lo_h=1, hi_w=None, hi_h=None):
        hi_w = hi_w or max_w
        hi_h = hi_h or max_h
        return int(rng.integers(lo_h, hi_h + 1)), int(rng.integers(lo_w, hi_w + 1))

    # trivial sizes / constant images
    for (h, w) in [(1, 1), (1, 1), (1, 2), (2, 1), (1, 17), (13, 1), (1, max_w), (max_h, 1), (2, 2), (3, 3)]:
        add([np.zeros((h, w), np.uint8), np.ones((h, w), np.uint8), noise(rng, h, w, 0.5)], f"tiny{h}x{w}")
    add([np.zeros((max_h, max_w), np.uint8), np.ones((max_h, max_w), np.uint8),
         border_objects(rng, max_h, max_w)], "const_full")
    # random noise, many densities, random small/medium sizes
    dens = [0.01, 0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 0.99]
    for i in range(36):
        h, w = rsize(hi_w=64, hi_h=48) if i % 3 else rsize(hi_w=160, hi_h=120)
        add([noise(rng, h, w, float(rng.choice(dens))) for _ in range(3)], "noise")
    # 1xN / Nx1 noise
    for i in range(6):
        n = int(rng.integers(2, max_w + 1))
        m = int(rng.integers(2, max_h + 1))
        if i % 2:
            add([noise(rng, 1, n, p) for p in (0.3, 0.5, 0.8)], "1xN")
        else:
            add([noise(rng, m, 1, p) for p in (0.3, 0.5, 0.8)], "Nx1")
    # blocky noise
    for i in range(12):
        h, w = rsize(4, 4, 200, 150)
        add([blocky(rng, h, w, float(rng.choice(dens)), int(rng.integers(2, 9))) for _ in range(3)], "blocky")
    # nested squares / rings / holes
    for i in range(6):
        h, w = rsize(3, 3, 128, 96)
        add([nested_squares(h, w, int(rng.integers(1, 4)), int(rng.integers(0, 3))),
             rings(h, w, int(rng.integers(2, 7)), int(rng.integers(1, 3))),
             holes(rng, h, w, int(rng.integers(1, 8)))], "nested")
    # lines (1px wide), diagonals
    for i in range(8):
        h, w = rsize(2, 2, 200, 160)
        add([lines(rng, h, w, int(rng.integers(1, 30))),
             hv_lines(h, w, int(rng.integers(2, 5)), bool(i % 2)),
             diagonals(h, w, int(rng.integers(2, 6)), bool(i % 2))], "lines")
    # checkerboards (1px = maximum number of contours)
    for (h, w) in [(8, 8), (17, 33), (60, 80)]:
        add([checker(h, w, 1, 0), checker(h, w, 1, 1), checker(h, w, int(rng.integers(2, 5)), 0)], "checker")
    # spiral
    for (h, w) in [(5, 5), (16, 31), (max_h, max_w)]:
        add([spiral(h, w), spiral(h, w)[::-1, ::-1].copy(), spiral(h, w).T[:h, :w].copy()
             if h == w else 1 - spiral(h, w)], "spiral")
    # objects touching all borders, random shapes
    for i in range(6):
        h, w = rsize(3, 3, 200, 150)
        add([border_objects(rng, h, w), shapes(rng, h, w), 1 - shapes(rng, h, w)], "border_shapes")
    # adaptive threshold of blurred noise (the real use case)
    for i in range(14):
        if i < 3:
            h, w = max_h, max_w
        else:
            h, w = rsize(8, 8, 200, 150)
        add(athresh_planes(rng, h, w, C=int(rng.choice([3, 5, 7, 10]))), "athresh")
    # full-size dense noise and full checker (exceeds MAX_CONTOURS -> overflow)
    add([noise(rng, max_h, max_w, 0.5), checker(max_h, max_w, 1, 0), noise(rng, max_h, max_w, 0.1)], "full_noise_ovf")
    # small frames back to back
    for i in range(10):
        h, w = rsize(1, 1, 24, 12)
        add([noise(rng, h, w, float(rng.choice(dens))) for _ in range(3)], "small")
    return F


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "build", "tracer"))
    ap.add_argument("--seed", type=int, default=1234)
    ap.add_argument("--max-w", type=int, default=320)
    ap.add_argument("--max-h", type=int, default=240)
    ap.add_argument("--max-contours", type=int, default=2000)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    frames = build_frames(a.seed, a.max_w, a.max_h)
    img = [np.array([len(frames)], np.int32).tobytes()]
    exp = [np.array([len(frames)], np.int32).tobytes()]
    n_img = n_c = n_p = n_ovf = 0
    for tag, planes in frames:
        h, w = planes[0].shape
        byte = (planes[0] & 1) | ((planes[1] & 1) << 1) | ((planes[2] & 1) << 2)
        img.append(np.array([w, h], np.int32).tobytes())
        img.append(byte.astype(np.uint8).tobytes())
        for p in planes:
            n_img += 1
            cs = gc.trace_all(p)["contours"]
            ovf = int(len(cs) >= a.max_contours)
            cs = cs[:a.max_contours]
            n_ovf += ovf
            exp.append(np.array([len(cs), ovf], np.int32).tobytes())
            for c in cs:
                exp.append(np.array([len(c)], np.int32).tobytes())
                exp.append(np.asarray(c, np.int32).reshape(-1).tobytes())
                n_c += 1
                n_p += len(c)
    with open(os.path.join(a.out, "images.bin"), "wb") as f:
        f.write(b"".join(img))
    with open(os.path.join(a.out, "expect.bin"), "wb") as f:
        f.write(b"".join(exp))
    print(f"gen: frames={len(frames)} images={n_img} contours={n_c} points={n_p} "
          f"ovf_planes={n_ovf} max_contours={a.max_contours}")


if __name__ == "__main__":
    main()
