"""Procedural geometric-shape scene generator (stretch 5, docs/shapes.md). No downloads.

Scene = grey uint8 image (H,W) with geometric shapes (10 classes) on a cluttered background.
Same output format as streamdet.data (images, cls, box, ctr) so train/export/evaluate/golden work
unchanged; only the maximum number of objects per scene (MAX_OBJ here) differs.

Classes (index = head channel = packet class field):
  0 disk      1 ring       2 square     3 frame (hollow square)   4 triangle
  5 plus      6 xcross     7 diamond    8 star (5-point)          9 ellipse
Rendering: each shape is drawn as a polygon / circle mask on a 4x super-sampled canvas, area-
downsampled to an anti-aliased alpha mask. GT box = tight bbox of alpha >= 0.5 (inclusive pixels),
GT centre = bbox centre in continuous coordinates (as streamdet.data).

Parameters (see docs/shapes.md):
  * size: radius r ~ U[7, 20] px  -> GT boxes ~ 12..41 px (receptive field of L4 is 38 px)
  * orientation: square / frame / plus ±15 deg, xcross / diamond 45 ± 15 deg (so they stay distinct
    from square / plus), triangle / star / ellipse any angle; diamond aspect 0.65..1, ellipse aspect
    1.8..2.8; ring / frame wall 25..45 % of r
  * polarity: shapes are BRIGHTER than the local background (additive, contrast U[60,180], as the
    MNIST scenes), with a random per-object intensity gradient (±25 %) across the object
  * background: streamdet.data.background (smooth noise / gradient / mix + line, arc, stroke
    clutter) + extra clutter proportional to the area + soft Gaussian blobs (both polarities,
    not a class) as distractors; then Gaussian blur sigma U[0,1] and noise sigma U[2,8]
  * placement: whole bbox inside the image, bboxes (grown by 2 px) do not overlap, centres
    >= 24 px apart (=> no two objects in 3x3-neighbouring cells, the NMS of contract §3 cannot
    merge them)

Sets (build/data/, fixed seeds):
  shapes_train  12000 scenes 160x120, 1..4 shapes   (training crops-by-construction: the network is
                                                      fully convolutional, the RTL runs 320x240)
  shapes_val      500 scenes 320x240, 3..12 shapes  (only used to choose THRESH)
  shapes_test    1000 scenes 320x240, 3..12 shapes  (held out; quality reports)
  shapes_hw        48 = first 48 test scenes        (RTL regression)

  PYTHONPATH=python python3 -m streamdet.shapes [--train 12000]
"""
from __future__ import annotations

import argparse
import math
import os
import time

import cv2
import numpy as np

from . import data as D

CLASS_NAMES = ["disk", "ring", "square", "frame", "triangle", "plus", "xcross", "diamond", "star", "ellipse"]
MAX_OBJ = 12
MIN_DIST = 24.0
SS = 4  # super-sampling factor
SEEDS = dict(shapes_train=6006, shapes_val=7007, shapes_test=8008)
SETS = dict(shapes_train=(12000, 120, 160, 1, 4), shapes_val=(500, 240, 320, 3, 12),
            shapes_test=(1000, 240, 320, 3, 12))
R_RANGE = (7.0, 20.0)


# --------------------------------------------------------------------------- shapes
def _rot(pts, ang):
    c, s = math.cos(ang), math.sin(ang)
    return np.stack([pts[:, 0] * c - pts[:, 1] * s, pts[:, 0] * s + pts[:, 1] * c], 1)


def _poly(canvas, pts, ctr, val=1.0):
    p = np.round((pts + ctr) * SS * 16).astype(np.int32)   # 4 fractional bits (shift=4)
    cv2.fillPoly(canvas, [p], val, cv2.LINE_8, shift=4)


def _ellipse(canvas, ctr, ax, ang_deg, val=1.0):
    c = tuple(int(round(v * SS * 16)) for v in ctr)
    a = tuple(max(1, int(round(v * SS * 16))) for v in ax)
    cv2.ellipse(canvas, c, a, ang_deg, 0, 360, val, -1, cv2.LINE_8, shift=4)


def _rect(hw, hh):
    return np.array([[-hw, -hh], [hw, -hh], [hw, hh], [-hw, hh]], np.float64)


def shape_mask(rng, cls, r):
    """Anti-aliased alpha mask (float32 in [0,1]) of one shape of class `cls`, radius ~r px.
    Returns (alpha, (y0, y1, x0, x1)) with the inclusive ink bbox (alpha >= 0.5) inside alpha."""
    n = int(math.ceil(2 * r + 6))
    canvas = np.zeros((n * SS, n * SS), np.float32)
    ctr = np.array([n / 2.0, n / 2.0])
    deg = math.pi / 180
    if cls == 0:                                       # disk
        _ellipse(canvas, ctr, (r, r), 0)
    elif cls == 1:                                     # ring
        _ellipse(canvas, ctr, (r, r), 0)
        ri = r * (1 - rng.uniform(0.25, 0.45))
        _ellipse(canvas, ctr, (ri, ri), 0, 0.0)
    elif cls in (2, 3):                                # square / frame
        a = r * 0.85
        ang = rng.uniform(-15, 15) * deg
        _poly(canvas, _rot(_rect(a, a), ang), ctr)
        if cls == 3:
            b = a * (1 - rng.uniform(0.3, 0.5))
            _poly(canvas, _rot(_rect(b, b), ang), ctr, 0.0)
    elif cls == 4:                                     # triangle
        ang = rng.uniform(0, 2 * math.pi)
        t = np.array([[math.cos(ang + k * 2 * math.pi / 3), math.sin(ang + k * 2 * math.pi / 3)] for k in range(3)])
        _poly(canvas, t * r * 1.05, ctr)
    elif cls in (5, 6):                                # plus / xcross
        hw = r * rng.uniform(0.18, 0.28)
        ang = (rng.uniform(-15, 15) + (45 if cls == 6 else 0)) * deg
        _poly(canvas, _rot(_rect(r, hw), ang), ctr)
        _poly(canvas, _rot(_rect(hw, r), ang), ctr)
    elif cls == 7:                                     # diamond (rhombus)
        asp = rng.uniform(0.65, 1.0)
        pts = np.array([[0, -r], [r * asp, 0], [0, r], [-r * asp, 0]], np.float64)
        _poly(canvas, _rot(pts, rng.uniform(-15, 15) * deg), ctr)
    elif cls == 8:                                     # 5-point star
        ang = rng.uniform(0, 2 * math.pi)
        ri = rng.uniform(0.42, 0.5)
        pts = np.array([[math.cos(ang + k * math.pi / 5) * (r if k % 2 == 0 else r * ri),
                         math.sin(ang + k * math.pi / 5) * (r if k % 2 == 0 else r * ri)] for k in range(10)])
        _poly(canvas, pts, ctr)
    elif cls == 9:                                     # ellipse
        asp = rng.uniform(1.8, 2.8)
        _ellipse(canvas, ctr, (r, r / asp), rng.uniform(0, 180))
    else:
        raise ValueError(cls)
    alpha = cv2.resize(canvas, (n, n), interpolation=cv2.INTER_AREA)
    ys, xs = np.nonzero(alpha >= 0.5)
    if len(ys) == 0:
        return alpha, None
    return alpha, (int(ys.min()), int(ys.max()), int(xs.min()), int(xs.max()))


# --------------------------------------------------------------------------- scenes
def _clutter(rng, img, n):
    h, w = img.shape
    for _ in range(n):
        val = float(rng.choice([-1, 1]) * rng.uniform(15, 70))
        th = int(rng.integers(1, 3))
        layer = np.zeros((h, w), np.float32)
        k = rng.integers(0, 3)
        if k == 0:
            p1 = (int(rng.integers(-w // 2, w + w // 2)), int(rng.integers(-h // 2, h + h // 2)))
            p2 = (int(rng.integers(-w // 2, w + w // 2)), int(rng.integers(-h // 2, h + h // 2)))
            cv2.line(layer, p1, p2, 1.0, th, cv2.LINE_AA)
        elif k == 1:
            c = (int(rng.integers(0, w)), int(rng.integers(0, h)))
            ax = (int(rng.integers(8, max(9, w // 3))), int(rng.integers(8, max(9, h // 3))))
            a0 = float(rng.uniform(0, 360))
            cv2.ellipse(layer, c, ax, float(rng.uniform(0, 180)), a0, a0 + float(rng.uniform(40, 200)), 1.0, th,
                        cv2.LINE_AA)
        else:
            x, y = int(rng.integers(0, w)), int(rng.integers(0, h))
            L, ang = rng.uniform(6, 20), rng.uniform(0, np.pi)
            cv2.line(layer, (x, y), (int(x + L * np.cos(ang)), int(y + L * np.sin(ang))), 1.0, th, cv2.LINE_AA)
        img += layer * val


def _blobs(rng, img, n):
    h, w = img.shape
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    for _ in range(n):
        cx, cy = rng.uniform(0, w), rng.uniform(0, h)
        sx, sy = rng.uniform(3, 9), rng.uniform(3, 9)
        val = float(rng.choice([-1, 1]) * rng.uniform(20, 90))
        img += val * np.exp(-((xx - cx) ** 2 / (2 * sx * sx) + (yy - cy) ** 2 / (2 * sy * sy)))


def make_scene(rng, h=240, w=320, nmin=3, nmax=12):
    """Returns img uint8 (h,w), objs list of (cls, x0, y0, x1, y1, cx, cy), inclusive pixel bbox."""
    img = D.background(rng, h, w)
    area = h * w / (128 * 128)
    _clutter(rng, img, int(rng.integers(0, int(round(4 * area)) + 1)))
    _blobs(rng, img, int(rng.integers(0, int(round(2 * area)) + 1)))
    n = int(rng.integers(nmin, nmax + 1))
    objs, tries = [], 0
    while len(objs) < n and tries < 60 * n:
        tries += 1
        c = int(rng.integers(0, len(CLASS_NAMES)))
        alpha, bb = shape_mask(rng, c, rng.uniform(*R_RANGE))
        if bb is None:
            continue
        iy0, iy1, ix0, ix1 = bb
        ih, iw = iy1 - iy0 + 1, ix1 - ix0 + 1
        if iw > w - 2 or ih > h - 2:
            continue
        bx, by = int(rng.integers(0, w - iw + 1)), int(rng.integers(0, h - ih + 1))
        cx, cy = bx + iw / 2.0, by + ih / 2.0
        if any((cx - o[5]) ** 2 + (cy - o[6]) ** 2 < MIN_DIST ** 2 for o in objs):
            continue
        if any(bx - 2 <= o[3] and o[1] <= bx + iw + 1 and by - 2 <= o[4] and o[2] <= by + ih + 1 for o in objs):
            continue
        py, px = by - iy0, bx - ix0
        ph, pw = alpha.shape
        sy0, sx0 = max(0, -py), max(0, -px)
        sy1, sx1 = min(ph, h - py), min(pw, w - px)
        contrast = rng.uniform(60, 180)
        g = rng.uniform(-0.25, 0.25)
        ga = rng.uniform(0, 2 * np.pi)
        yy, xx = np.mgrid[sy0:sy1, sx0:sx1].astype(np.float32)
        shade = 1 + g * ((xx - pw / 2) * np.cos(ga) + (yy - ph / 2) * np.sin(ga)) / max(ph, pw)
        img[py + sy0:py + sy1, px + sx0:px + sx1] += alpha[sy0:sy1, sx0:sx1] * contrast * shade
        objs.append((c, bx, by, bx + iw - 1, by + ih - 1, cx, cy))
    sig = rng.uniform(0, 1.0)
    if sig > 0.3:
        img = cv2.GaussianBlur(img, (0, 0), sig)
    img = img + rng.normal(0, rng.uniform(2, 8), img.shape).astype(np.float32)
    return np.clip(np.round(img), 0, 255).astype(np.uint8), objs


def pack(objs_list, max_obj=MAX_OBJ):
    n = len(objs_list)
    cls = np.full((n, max_obj), -1, np.int16)
    box = np.zeros((n, max_obj, 4), np.int16)
    ctr = np.zeros((n, max_obj, 2), np.float32)
    for i, objs in enumerate(objs_list):
        for j, o in enumerate(objs):
            cls[i, j] = o[0]
            box[i, j] = o[1:5]
            ctr[i, j] = o[5:7]
    return cls, box, ctr


def gen_set(count, seed, h, w, nmin, nmax):
    rng = np.random.default_rng(seed)
    imgs = np.zeros((count, h, w), np.uint8)
    ol = []
    for i in range(count):
        imgs[i], o = make_scene(rng, h, w, nmin, nmax)
        ol.append(o)
    cls, box, ctr = pack(ol)
    return dict(images=imgs, cls=cls, box=box, ctr=ctr)


def _gen_chunk(args):
    return gen_set(*args)


def gen_split_parallel(name, count=None, chunk=1000, procs=4):
    """Deterministic: chunk k uses SeedSequence([seed, k]) independent of the worker count."""
    from multiprocessing import Pool
    c0, h, w, nmin, nmax = SETS[name]
    count = count or c0
    jobs = [(min(chunk, count - s), int(np.random.SeedSequence([SEEDS[name], k]).generate_state(1)[0]), h, w, nmin, nmax)
            for k, s in enumerate(range(0, count, chunk))]
    with Pool(procs) as p:
        parts = p.map(_gen_chunk, jobs)
    return {k: np.concatenate([d[k] for d in parts]) for k in parts[0]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=D.OUT_DIR)
    ap.add_argument("--train", type=int, default=SETS["shapes_train"][0])
    ap.add_argument("--procs", type=int, default=4)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    t0 = time.time()
    for name in ("shapes_train", "shapes_val", "shapes_test"):
        d = gen_split_parallel(name, a.train if name == "shapes_train" else None, procs=a.procs)
        np.savez(os.path.join(a.out, f"{name}.npz"), **d)
        nobj = int((d["cls"] >= 0).sum())
        print(f"wrote {name} {d['images'].shape} objs={nobj} ({nobj / len(d['images']):.2f}/scene) "
              f"class counts={np.bincount(d['cls'][d['cls'] >= 0], minlength=10).tolist()} t={time.time() - t0:.1f}s",
              flush=True)
    t = dict(np.load(os.path.join(a.out, "shapes_test.npz")))
    np.savez(os.path.join(a.out, "shapes_hw.npz"), **{k: v[:48] for k, v in t.items()})
    print(f"wrote shapes_hw (48 test scenes); total {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
