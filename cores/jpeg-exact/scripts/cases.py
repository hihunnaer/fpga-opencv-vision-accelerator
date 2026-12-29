"""Case matrix and deterministic image generation for jpeg-exact.

Every input image is regenerated from bundled data (scikit-image, sklearn) or
from a fixed seed, so no image files are committed.
"""
import hashlib
import numpy as np

import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'golden'))
import jpeg_ref as jr  # noqa: E402

_SRC = {}


def _src(name):
    if name in _SRC:
        return _SRC[name]
    import skimage.data as d
    if name in ('china', 'flower'):
        from sklearn.datasets import load_sample_image
        a = load_sample_image(name + '.jpg')
    else:
        a = getattr(d, name)()
    a = np.asarray(a, dtype=np.uint8)
    _SRC[name] = a
    return a


def _fit(a, w, h, x0=0, y0=0):
    """Crop (w,h) starting at (x0,y0), mirror-tiling if the source is smaller."""
    H, W = a.shape[:2]

    def mirror(n, N):
        i = np.arange(n) % (2 * N)
        return np.where(i < N, i, 2 * N - 1 - i)
    ys = mirror(y0 + h, H)[y0:]
    xs = mirror(x0 + w, W)[x0:]
    return a[ys][:, xs]


def _luma(a):
    if a.ndim == 2:
        return a
    return np.asarray(jr.rgb2ycc(a.astype(np.int64))[..., 0], dtype=np.uint8)


def _seed(s):
    return int(hashlib.sha256(s.encode()).hexdigest()[:8], 16)


def make_image(content, w, h, color, seed=0):
    rng = np.random.default_rng(_seed(f'{content}-{w}-{h}-{color}-{seed}'))
    shp = (h, w, 3) if color else (h, w)
    if content == 'noise':
        return rng.integers(0, 256, shp, dtype=np.uint8)
    if content == 'checker':
        c = ((np.arange(h)[:, None] + np.arange(w)[None, :]) & 1) * 255
        c = c.astype(np.uint8)
        return np.stack([c, 255 - c, c], -1) if color else c
    if content == 'ramp':
        r = ((np.arange(w)[None, :] * 255) // max(1, w - 1) + np.zeros((h, 1), int)).astype(np.uint8)
        if not color:
            return r
        g = ((np.arange(h)[:, None] * 255) // max(1, h - 1) + np.zeros((1, w), int)).astype(np.uint8)
        return np.stack([r, g, 255 - r], -1)
    if content == 'blockdc':
        # flat 8x8 blocks alternating far above / below mid-grey: large DC differences
        out = np.zeros((h, w, 3) if color else (h, w), np.uint8)
        for by in range(0, h, 8):
            for bx in range(0, w, 8):
                b = (by // 8) * ((w + 7) // 8) + bx // 8
                a = AMPS[(b // 2) % len(AMPS)]
                p = 128 + a if b % 2 else 127 - a
                out[by:by + 8, bx:bx + 8] = (255 - p, 255 - p, p) if color else p
        return out
    if content.startswith('basis'):
        return basis_image(int(content[5:]), w, h, color)
    if content in ('flat0', 'flat255'):
        return np.full(shp, 0 if content == 'flat0' else 255, np.uint8)
    if content == 'flat_rand':
        v = rng.integers(0, 256, 3 if color else 1)
        return np.broadcast_to(v.astype(np.uint8), shp).copy() if color else np.full(shp, v[0], np.uint8)
    a = _src(content)
    x0 = int(rng.integers(0, max(1, a.shape[1] - w + 1))) if a.shape[1] > w else 0
    y0 = int(rng.integers(0, max(1, a.shape[0] - h + 1))) if a.shape[0] > h else 0
    out = _fit(a, w, h, x0, y0)
    if color:
        if out.ndim == 2:
            out = np.stack([out, out // 2 + 64, 255 - out], -1)
        return np.ascontiguousarray(out, dtype=np.uint8)
    return np.ascontiguousarray(_luma(out), dtype=np.uint8)


AMPS = [1, 2, 3, 5, 9, 17, 33, 65, 100, 127]


def basis_image(zpos, w, h, color):
    """Blocks of a square-wave DCT basis pattern for zig-zag position zpos at
    10 amplitudes, so that with a crafted table (Q=1 at zpos and DC, 255
    elsewhere) every block yields one AC symbol of run (zpos-1) % 16 and a
    different size. Colour: alternate blocks drive Cb and Cr."""
    nat = jr.ZIGZAG[zpos]
    u, v = nat // 8, nat % 8
    i = np.arange(8)
    cu = np.cos((2 * i + 1) * u * np.pi / 16)
    cv = np.cos((2 * i + 1) * v * np.pi / 16)
    sgn = np.where(np.outer(cu, cv) >= 0, 1, -1)
    out = np.zeros((h, w, 3) if color else (h, w), np.uint8)
    for by in range(0, h, 8):
        for bx in range(0, w, 8):
            b = (by // 8) * ((w + 7) // 8) + bx // 8
            a = AMPS[b % len(AMPS)]
            p = np.clip(128 + a * sgn, 0, 255).astype(np.uint8)
            hh, ww = min(8, h - by), min(8, w - bx)
            p = p[:hh, :ww]
            if not color:
                out[by:by + hh, bx:bx + ww] = p
            elif (b // len(AMPS)) % 2 == 0:      # Cb swing: R=G=255-p, B=p
                out[by:by + hh, bx:bx + ww] = np.stack([255 - p, 255 - p, p], -1)
            else:                                # Cr swing: R=p, G=B=255-p
                out[by:by + hh, bx:bx + ww] = np.stack([p, 255 - p, 255 - p], -1)
    return out


def random_qtable(seed, kind='uniform'):
    rng = np.random.default_rng(_seed(f'qt-{seed}-{kind}'))
    if kind == 'uniform':
        return [int(v) for v in rng.integers(1, 256, 64)]
    if kind == 'small':
        return [int(v) for v in rng.integers(1, 9, 64)]
    raise ValueError(kind)


def crafted_qtable(zpos, low=1, high=255):
    """Q=low at zig-zag position zpos (and DC), high elsewhere -> rare run/size codes."""
    t = [high] * 64
    t[0] = low
    t[jr.ZIGZAG[zpos]] = low
    return t


GRAY_SIZES = [(1, 1), (7, 5), (8, 8), (9, 1), (17, 23), (64, 64), (101, 77), (512, 512), (640, 480)]
GRAY_QS = [1, 5, 10, 25, 50, 75, 90, 95, 100]
GRAY_CONTENT = ['camera', 'moon', 'coins', 'text', 'page', 'astronaut', 'coffee', 'noise', 'checker']


def case_list():
    """Returns list of dicts: name, content, w, h, color, q (or None), qt (list of tables), group."""
    cases = []

    def add(group, content, w, h, color, q=None, qt=None, tag=''):
        if qt is None:
            qt = [jr.quality_table(q), jr.quality_table(q, True)]
        name = f"{group}_{content}_{w}x{h}_{'q%d' % q if q is not None else tag}"
        cases.append(dict(name=name, group=group, content=content, w=w, h=h, color=color,
                          q=q, qt=qt, tag=tag or ('q%d' % q), sub='420' if group.startswith('c420') else None))

    # 81 grayscale quality cases: every size x every q, content rotates
    for i, (w, h) in enumerate(GRAY_SIZES):
        for j, q in enumerate(GRAY_QS):
            add('gray', GRAY_CONTENT[(i + j) % len(GRAY_CONTENT)], w, h, False, q)
    # grayscale worst cases / extra content
    for content, w, h, q in [('noise', 64, 64, 100), ('noise', 33, 17, 100), ('checker', 64, 48, 100),
                             ('checker', 31, 9, 50), ('ramp', 200, 3, 75), ('ramp', 3, 200, 75),
                             ('flat0', 16, 16, 75), ('flat255', 23, 11, 75), ('flat0', 640, 480, 100),
                             ('flat255', 640, 480, 1), ('flat_rand', 13, 29, 90),
                             ('camera', 2048, 8, 75), ('moon', 8, 2048, 50), ('text', 448, 172, 85),
                             ('page', 384, 191, 60), ('coins', 384, 303, 40), ('noise', 512, 512, 100),
                             ('rocket', 640, 427, 75), ('chelsea', 451, 300, 30), ('china', 640, 427, 95)]:
        add('gray', content, w, h, False, q)
    # odd random sizes
    rng = np.random.default_rng(1234)
    for k in range(10):
        w, h = int(rng.integers(1, 300)), int(rng.integers(1, 300))
        add('gray', GRAY_CONTENT[k % len(GRAY_CONTENT)], w, h, False, int(rng.integers(1, 101)))
    # full-width noise: no mirror-tiling repetition, so every strip-buffer address bit matters
    add('gray', 'noise', 2048, 16, False, 90)
    add('gray', 'noise', 2047, 9, False, 50)
    # 1920x1080 grayscale
    add('gray', 'camera', 1920, 1080, False, 75)
    add('gray', 'astronaut', 1920, 1080, False, 95)
    # random quantization tables (grayscale)
    for k in range(30):
        w, h = [(64, 64), (17, 23), (101, 77), (128, 96), (9, 1)][k % 5]
        kind = 'small' if k % 6 == 5 else 'uniform'
        t = random_qtable(k, kind)
        add('rqt', GRAY_CONTENT[k % len(GRAY_CONTENT)], w, h, False, qt=[t, t], tag=f'rq{k}{kind[0]}')
    # crafted tables to reach rare run/size codes
    for zpos in [1, 15, 16, 17, 31, 32, 33, 47, 48, 49, 62, 63]:
        t = crafted_qtable(zpos)
        add('craft', 'noise', 64, 64, False, qt=[t, t], tag=f'z{zpos}')
    for k, content in enumerate(['noise', 'checker', 'camera']):
        add('craft', content, 64, 64, False, qt=[[1] * 64, [1] * 64], tag=f'all1_{k}')
    # DCT-basis images + crafted tables: every run 0..15 at every size (metric)
    for zpos in list(range(1, 17)) + [33, 50, 63]:
        t = crafted_qtable(zpos)
        add('basis', f'basis{zpos}', 64, 64, False, qt=[t, t], tag=f'z{zpos}')
    for zpos in list(range(1, 17)) + [40, 63]:
        t = crafted_qtable(zpos)
        add('cbasis', f'basis{zpos}', 64, 64, True, qt=[[255] * 64, t], tag=f'z{zpos}')
    add('cbasis', 'blockdc', 160, 16, True, qt=[[1] * 64, [1] * 64], tag='dc1')
    add('basis', 'blockdc', 160, 16, False, qt=[[1] * 64, [1] * 64], tag='dc1')
    # colour 4:4:4
    csizes = [(1, 1), (7, 5), (8, 8), (9, 1), (17, 23), (64, 64), (101, 77), (512, 512), (640, 480), (33, 9)]
    ccont = ['astronaut', 'coffee', 'chelsea', 'rocket', 'china', 'flower', 'noise', 'ramp', 'checker', 'flat_rand']
    cqs = [1, 10, 25, 50, 75, 90, 95, 100]
    for i, (w, h) in enumerate(csizes):
        for j in range(3):
            q = cqs[(i * 3 + j) % len(cqs)]
            add('c444', ccont[(i + j) % len(ccont)], w, h, True, q)
    for k in range(10):
        w, h = [(64, 64), (17, 23), (101, 77), (40, 24), (9, 1)][k % 5]
        add('c444rqt', ccont[k % len(ccont)], w, h, True,
            qt=[random_qtable(100 + k), random_qtable(200 + k)], tag=f'rq{k}')
    add('c444', 'noise', 64, 64, True, 100)
    add('c444', 'china', 640, 427, True, 85)
    add('c444', 'astronaut', 1920, 1080, True, 90)
    add('c444', 'noise', 2048, 16, True, 75)
    # 4:2:0 (Pillow's default RGB save): odd sizes, 1x1, dummy blocks, random tables
    sz420 = [(1, 1), (2, 2), (7, 5), (8, 8), (9, 1), (15, 17), (16, 16), (17, 23), (31, 33), (33, 9),
             (64, 64), (101, 77), (250, 3), (3, 250), (512, 512), (640, 427), (2048, 16), (1920, 1080)]
    c420 = ['astronaut', 'coffee', 'chelsea', 'rocket', 'china', 'flower', 'noise', 'ramp', 'checker']
    for i, (w, h) in enumerate(sz420):
        for j, q in enumerate([5, 50, 90] if w * h <= 640 * 480 else [75]):
            add('c420', c420[(i + j) % len(c420)], w, h, True, q)
    for k in range(10):
        w, h = [(64, 64), (17, 23), (101, 77), (40, 24), (9, 1)][k % 5]
        add('c420rqt', c420[k % len(c420)], w, h, True,
            qt=[random_qtable(300 + k), random_qtable(400 + k)], tag=f'rq{k}')
    add('c420', 'noise', 64, 64, True, 100)
    add('c420', 'blockdc', 160, 32, True, qt=[[1] * 64, [1] * 64], tag='dc1')
    return cases
