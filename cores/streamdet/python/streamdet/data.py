"""Synthetic MNIST-on-clutter scene generator (deterministic, fixed seeds).

Scene = grey uint8 image (H,W) with 0..4 MNIST digits pasted on a cluttered background.

Design choices (see docs/ml_notes.md):
  * MNIST source: the 10k images in third_party/mnist, split *by instance* with a fixed
    permutation (seed 1234): 8000 train digits / 2000 test digits. Test scenes only use
    test digits.
  * Digit scale: the 28x28 digit is cropped to its ink bbox and resized so that the ink bbox
    height is in [18,36] px (aspect preserved). GT box = tight ink bbox after placement
    (ink = alpha >= 0.5), GT centre = bbox centre in continuous pixel coordinates
    (pixel i covers [i,i+1)), i.e. cx = (x0 + x1 + 1)/2 with x0,x1 inclusive.
  * Polarity: digits are always BRIGHTER than the local background (additive ink with
    contrast 70..180 grey levels, saturating at 255). Consistent polarity is a deliberate
    choice for a 8-16-32-32 channel int4 network.
  * Backgrounds: smooth noise (bicubic-upsampled low-res noise), linear gradients, and line
    clutter (random lines / arcs / short strokes, both brighter and darker than background),
    then digits are blended, then Gaussian blur (sigma 0..1) and Gaussian noise (sigma 2..8).
  * Centres pairwise >= 24 px apart; whole ink bbox inside the image.

CLI:
  python3 -m streamdet.data                 # train(20k) + val(1k, train digits) + test(1k) + video + hwtest
  python3 -m streamdet.data --sizes 16x16,128x64 --count 32   # extra hw-test scene sizes
"""
from __future__ import annotations

import argparse
import os
import time

import cv2
import numpy as np

MNIST = os.path.join(os.path.dirname(__file__), "..", "..", "third_party", "mnist", "mnist_npm_1.1.0.npz")
OUT_DIR = "build/data"
SPLIT_SEED = 1234
MAX_OBJ = 4
MIN_DIST = 24.0
SEEDS = dict(train=1001, val=2002, test=3003, video=4004, sizes=5005)
COUNTS = dict(train=20000, val=1000, test=1000)


# --------------------------------------------------------------------------- digits
_DIGITS = None


def load_digits():
    """Returns dict split -> (images uint8 (N,28,28), labels (N,))."""
    global _DIGITS
    if _DIGITS is None:
        z = np.load(os.path.normpath(MNIST))
        imgs, labels = z["images"], z["labels"].astype(np.int64)
        perm = np.random.default_rng(SPLIT_SEED).permutation(len(imgs))
        tr, te = perm[:8000], perm[8000:]
        _DIGITS = dict(train=(imgs[tr], labels[tr]), test=(imgs[te], labels[te]))
    return _DIGITS


def _ink_bbox(a, thr):
    ys, xs = np.nonzero(a >= thr)
    return ys.min(), ys.max(), xs.min(), xs.max()


def make_digit(img28, target_h):
    """Crop to ink, resize so the ink-bbox height ~= target_h. Returns alpha float32 in [0,1]
    tightly cropped to its ink bbox (alpha>=0.5)."""
    a = img28.astype(np.float32) / 255.0
    y0, y1, x0, x1 = _ink_bbox(a, 0.5)
    a = np.pad(a, 2)[y0:y1 + 5, x0:x1 + 5]  # keep 2 px of soft edge around the ink
    ink_h = y1 - y0 + 1
    s = target_h / ink_h
    nh = max(3, int(round(a.shape[0] * s)))
    nw = max(3, int(round(a.shape[1] * s)))
    r = cv2.resize(a, (nw, nh), interpolation=cv2.INTER_LINEAR)
    r = np.clip(r, 0, 1)
    yy0, yy1, xx0, xx1 = _ink_bbox(r, 0.5)
    # crop with a 2px soft border kept; return offset of the ink bbox inside the patch
    py0, px0 = max(0, yy0 - 2), max(0, xx0 - 2)
    patch = r[py0:yy1 + 3, px0:xx1 + 3]
    return patch, (yy0 - py0, yy1 - py0, xx0 - px0, xx1 - px0)


# --------------------------------------------------------------------------- backgrounds
def background(rng, h, w):
    kind = rng.integers(0, 3)
    base = rng.uniform(10, 120)
    if kind == 0:  # smooth noise
        g = int(rng.integers(2, 9))
        low = rng.normal(0, 1, (g, g)).astype(np.float32)
        bg = cv2.resize(low, (w, h), interpolation=cv2.INTER_CUBIC) * rng.uniform(10, 35) + base
    elif kind == 1:  # gradient
        ang = rng.uniform(0, 2 * np.pi)
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        t = (np.cos(ang) * xx + np.sin(ang) * yy) / max(h, w)
        bg = base + t * rng.uniform(-80, 80)
    else:  # mix: weak smooth noise + gradient
        g = int(rng.integers(3, 12))
        low = rng.normal(0, 1, (g, g)).astype(np.float32)
        ang = rng.uniform(0, 2 * np.pi)
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        t = (np.cos(ang) * xx + np.sin(ang) * yy) / max(h, w)
        bg = base + t * rng.uniform(-50, 50) + cv2.resize(low, (w, h), interpolation=cv2.INTER_CUBIC) * rng.uniform(5, 20)
    bg = bg.astype(np.float32)
    # line clutter
    n = int(rng.integers(0, 7)) if h >= 32 else int(rng.integers(0, 3))
    for _ in range(n):
        val = float(rng.choice([-1, 1]) * rng.uniform(15, 70))
        th = int(rng.integers(1, 3))
        layer = np.zeros((h, w), np.float32)
        k = rng.integers(0, 3)
        if k == 0:  # long line
            p1 = (int(rng.integers(-w // 2, w + w // 2)), int(rng.integers(-h // 2, h + h // 2)))
            p2 = (int(rng.integers(-w // 2, w + w // 2)), int(rng.integers(-h // 2, h + h // 2)))
            cv2.line(layer, p1, p2, 1.0, th, cv2.LINE_AA)
        elif k == 1:  # arc
            c = (int(rng.integers(0, w)), int(rng.integers(0, h)))
            ax = (int(rng.integers(8, max(9, w // 2))), int(rng.integers(8, max(9, h // 2))))
            a0 = float(rng.uniform(0, 360))
            cv2.ellipse(layer, c, ax, float(rng.uniform(0, 180)), a0, a0 + float(rng.uniform(40, 200)), 1.0, th, cv2.LINE_AA)
        else:  # short stroke
            x, y = int(rng.integers(0, w)), int(rng.integers(0, h))
            L = rng.uniform(6, 20)
            ang = rng.uniform(0, np.pi)
            cv2.line(layer, (x, y), (int(x + L * np.cos(ang)), int(y + L * np.sin(ang))), 1.0, th, cv2.LINE_AA)
        bg += layer * val
    return bg


# --------------------------------------------------------------------------- scenes
def make_scene(rng, digits, h=128, w=128, nmin=1, nmax=4, size_rng=(18, 36)):
    """Returns img uint8 (h,w), objs list of (cls, x0, y0, x1, y1, cx, cy) with inclusive pixel bbox."""
    imgs, labels = digits
    img = background(rng, h, w)
    n = int(rng.integers(nmin, nmax + 1))
    objs = []
    tries = 0
    while len(objs) < n and tries < 200:
        tries += 1
        idx = int(rng.integers(0, len(imgs)))
        th = rng.uniform(size_rng[0], size_rng[1])
        patch, (iy0, iy1, ix0, ix1) = make_digit(imgs[idx], th)
        ih, iw = iy1 - iy0 + 1, ix1 - ix0 + 1
        if not (size_rng[0] <= ih <= size_rng[1]) or iw > w - 2 or ih > h - 2:
            continue
        # ink bbox top-left position, fully inside the image
        bx = int(rng.integers(0, w - iw + 1))
        by = int(rng.integers(0, h - ih + 1))
        cx, cy = bx + iw / 2.0, by + ih / 2.0
        if any((cx - o[5]) ** 2 + (cy - o[6]) ** 2 < MIN_DIST ** 2 for o in objs):
            continue
        # paste patch (clip at borders)
        py, px = by - iy0, bx - ix0
        ph, pw = patch.shape
        sy0, sx0 = max(0, -py), max(0, -px)
        sy1, sx1 = min(ph, h - py), min(pw, w - px)
        contrast = rng.uniform(70, 180)
        img[py + sy0:py + sy1, px + sx0:px + sx1] += patch[sy0:sy1, sx0:sx1] * contrast
        objs.append((int(labels[idx]), bx, by, bx + iw - 1, by + ih - 1, cx, cy))
    sig = rng.uniform(0, 1.0)
    if sig > 0.3:
        img = cv2.GaussianBlur(img, (0, 0), sig)
    img = img + rng.normal(0, rng.uniform(2, 8), img.shape).astype(np.float32)
    return np.clip(np.round(img), 0, 255).astype(np.uint8), objs


def pack(objs_list):
    n = len(objs_list)
    cls = np.full((n, MAX_OBJ), -1, np.int16)
    box = np.zeros((n, MAX_OBJ, 4), np.int16)  # x0,y0,x1,y1 inclusive
    ctr = np.zeros((n, MAX_OBJ, 2), np.float32)  # cx, cy
    for i, objs in enumerate(objs_list):
        for j, o in enumerate(objs):
            cls[i, j] = o[0]
            box[i, j] = o[1:5]
            ctr[i, j] = o[5:7]
    return cls, box, ctr


def gen_set(split, count, seed, h=128, w=128, **kw):
    digits = load_digits()["test" if split == "test" else "train"]
    rng = np.random.default_rng(seed)
    imgs = np.zeros((count, h, w), np.uint8)
    objs_list = []
    for i in range(count):
        imgs[i], o = make_scene(rng, digits, h, w, **kw)
        objs_list.append(o)
    cls, box, ctr = pack(objs_list)
    return dict(images=imgs, cls=cls, box=box, ctr=ctr)


def gen_video(n_frames=64, n_digits=3, seed=SEEDS["video"], h=128, w=128):
    """Digits (test split) moving with constant velocity and bouncing off the borders.
    Static background, fresh sensor noise per frame."""
    digits = load_digits()["test"]
    rng = np.random.default_rng(seed)
    bg = background(rng, h, w)
    items = []
    while len(items) < n_digits:
        idx = int(rng.integers(0, len(digits[0])))
        patch, ib = make_digit(digits[0][idx], rng.uniform(22, 34))
        ih, iw = ib[1] - ib[0] + 1, ib[3] - ib[2] + 1
        bx, by = rng.uniform(0, w - iw), rng.uniform(0, h - ih)
        cx, cy = bx + iw / 2, by + ih / 2
        if any((cx - o["bx"] - o["iw"] / 2) ** 2 + (cy - o["by"] - o["ih"] / 2) ** 2 < 32 ** 2 for o in items):
            continue
        sp, ang = rng.uniform(0.8, 2.0), rng.uniform(0, 2 * np.pi)
        items.append(dict(cls=int(digits[1][idx]), patch=patch, ib=ib, iw=iw, ih=ih, bx=bx, by=by,
                          vx=sp * np.cos(ang), vy=sp * np.sin(ang), contrast=rng.uniform(100, 170)))
    frames = np.zeros((n_frames, h, w), np.uint8)
    objs_list = []
    for f in range(n_frames):
        img = bg.copy()
        objs = []
        for o in items:
            bx, by = int(round(o["bx"])), int(round(o["by"]))
            py, px = by - o["ib"][0], bx - o["ib"][2]
            ph, pw = o["patch"].shape
            sy0, sx0 = max(0, -py), max(0, -px)
            sy1, sx1 = min(ph, h - py), min(pw, w - px)
            img[py + sy0:py + sy1, px + sx0:px + sx1] += o["patch"][sy0:sy1, sx0:sx1] * o["contrast"]
            objs.append((o["cls"], bx, by, bx + o["iw"] - 1, by + o["ih"] - 1, bx + o["iw"] / 2, by + o["ih"] / 2))
            # move + bounce
            o["bx"] += o["vx"]; o["by"] += o["vy"]
            if o["bx"] < 0 or o["bx"] > w - o["iw"]:
                o["vx"] = -o["vx"]; o["bx"] = float(np.clip(o["bx"], 0, w - o["iw"]))
            if o["by"] < 0 or o["by"] > h - o["ih"]:
                o["vy"] = -o["vy"]; o["by"] = float(np.clip(o["by"], 0, h - o["ih"]))
        img = cv2.GaussianBlur(img, (0, 0), 0.6) + rng.normal(0, 4, img.shape).astype(np.float32)
        frames[f] = np.clip(np.round(img), 0, 255).astype(np.uint8)
        objs_list.append(objs)
    cls, box, ctr = pack(objs_list)
    return dict(images=frames, cls=cls, box=box, ctr=ctr)


def gen_size(h, w, count, seed):
    """Extra scene sizes for hardware tests. Tiny frames (< 48 px) get 0..1 small digit
    (ink height 8..14) or pure background; GT is approximate for those."""
    digits = load_digits()["test"]
    rng = np.random.default_rng(seed + 7919 * h + w)
    imgs = np.zeros((count, h, w), np.uint8)
    ol = []
    for i in range(count):
        if min(h, w) < 48:
            imgs[i], o = make_scene(rng, digits, h, w, nmin=0, nmax=1, size_rng=(8, min(14, min(h, w) - 2)))
        else:
            nmax = 4 if min(h, w) >= 96 else 2
            imgs[i], o = make_scene(rng, digits, h, w, nmin=1, nmax=nmax)
        ol.append(o)
    cls, box, ctr = pack(ol)
    return dict(images=imgs, cls=cls, box=box, ctr=ctr)


def path(name):
    return os.path.join(OUT_DIR, f"{name}.npz")


def load(name):
    z = np.load(path(name))
    return {k: z[k] for k in z.files}


def _gen_chunk(args):
    split, count, seed = args
    return gen_set(split, count, seed)


def gen_split_parallel(split, count, seed, chunk=2500, procs=4):
    """Deterministic: chunk k uses seed (seed, k) independent of the worker count."""
    from multiprocessing import Pool
    jobs = [(split, min(chunk, count - s), int(np.random.SeedSequence([seed, k]).generate_state(1)[0]))
            for k, s in enumerate(range(0, count, chunk))]
    with Pool(procs) as p:
        parts = p.map(_gen_chunk, jobs)
    return {k: np.concatenate([d[k] for d in parts]) for k in parts[0]}


def main():
    global OUT_DIR
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=OUT_DIR)
    ap.add_argument("--sizes", default=None, help="comma list HxW (e.g. 16x16,128x64): only extra sizes")
    ap.add_argument("--count", type=int, default=32)
    ap.add_argument("--train", type=int, default=COUNTS["train"])
    ap.add_argument("--procs", type=int, default=4)
    a = ap.parse_args()
    OUT_DIR = a.out
    os.makedirs(OUT_DIR, exist_ok=True)
    t0 = time.time()
    if a.sizes:
        for s in a.sizes.split(","):
            h, w = (int(v) for v in s.lower().split("x"))
            d = gen_size(h, w, a.count, SEEDS["sizes"])
            np.savez_compressed(path(f"scenes_{h}x{w}"), **d)
            print(f"wrote {path(f'scenes_{h}x{w}')} {d['images'].shape}")
        return
    for split, cnt in (("train", a.train), ("val", COUNTS["val"]), ("test", COUNTS["test"])):
        d = gen_split_parallel(split, cnt, SEEDS[split], procs=a.procs)
        np.savez(path(split), **d)
        print(f"wrote {path(split)} {d['images'].shape} objs={int((d['cls'] >= 0).sum())} t={time.time() - t0:.1f}s")
    v = gen_video()
    np.savez(path("video64"), **v)
    t = load("test")
    np.savez(path("hwtest200"), **{k: t[k][:200] for k in t})
    print(f"wrote video64 + hwtest200; total {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
