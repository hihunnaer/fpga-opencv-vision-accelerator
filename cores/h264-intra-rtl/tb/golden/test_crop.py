#!/usr/bin/env python3
"""Frame cropping (Stretch 3): golden vs FFmpeg for picture sizes that are not multiples of 16.
Every stream is decoded by FFmpeg (strict); the decoded size must be (W+W%2) x (H+H%2) (4:2:0
crops in units of 2) and equal to the top-left part of the golden reconstruction."""
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
import h264_golden as g  # noqa: E402
import testimages as ti  # noqa: E402
from oracle import ffmpeg_decode, first_mismatch  # noqa: E402

SIZES = [(1, 1), (2, 2), (17, 9), (641, 479), (15, 15), (16, 17), (33, 2), (3, 64), (100, 75), (176, 120),
         (31, 33), (48, 18), (130, 7), (9, 130)]


def source422(W, H, k, rng):
    """real 4:2:2 planes (Cb/Cr H x ceil(W/2)); odd W: last Cr = previous Cr of the line (128 if W == 1)."""
    Wc = (W + 1) // 2
    if k % 3 == 0:
        names = ['astronaut', 'camera', 'coffee', 'brick', 'text', 'china']
        _, Yi, Ui, Vi = ti.get_test_image(names[k % len(names)], -(-W // 16) * 16 * 2 // 2 + 16, -(-H // 16) * 16 + 16)
        Y = Yi[:H, :W].astype(int)
        U = np.repeat(Ui, 2, axis=0)[:H, :Wc].astype(int)
        V = np.repeat(Vi, 2, axis=0)[:H, :Wc].astype(int)
    elif k % 3 == 1:
        Y = rng.integers(0, 256, (H, W)); U = rng.integers(0, 256, (H, Wc)); V = rng.integers(0, 256, (H, Wc))
    else:
        yy, xx = np.mgrid[0:H, 0:W]
        Y = (xx * 7 + yy * 3) % 256
        U = (np.mgrid[0:H, 0:Wc][1] * 11) % 256; V = (np.mgrid[0:H, 0:Wc][0] * 5 + 60) % 256
    V = V.copy()
    if W % 2:
        V[:, -1] = V[:, -2] if W > 1 else 128
    return Y.tolist(), U.tolist(), V.tolist()


def main():
    rng = np.random.default_rng(3)
    n = 0
    for k, (W, H) in enumerate(SIZES):
        for j, qp in enumerate((int(rng.integers(0, 52)), int(rng.integers(18, 40)))):
            Y, U, V = source422(W, H, k + j, rng)
            Yp, Up, Vp, crop = g.pad_to_mbs(Y, U, V)
            r = g.encode_frame(Yp, Up, Vp, qp, deblock=(j == 0), i4=(k % 2 == 1), crop=crop)
            d = ffmpeg_decode(r.bytes)
            assert len(d) == 1
            We, He = W + W % 2, H + H % 2
            dy = np.asarray(d[0][0])
            assert dy.shape == (He, We), (W, H, dy.shape)
            ref = (np.asarray(r.Y)[:He, :We], np.asarray(r.Cb)[:He // 2, :We // 2], np.asarray(r.Cr)[:He // 2, :We // 2])
            mm = first_mismatch(ref, d[0])
            assert mm is None, (W, H, qp, mm)
            n += 1
    print('PASS crop frames', n, 'sizes', SIZES)


if __name__ == '__main__':
    main()
