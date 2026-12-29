"""Deterministic test content for the h264-intra-rtl golden / RTL flows.

No downloads: only images bundled with scikit-image and scikit-learn, plus
synthetic patterns generated with fixed seeds.

Colour path (all integer, mirrors what the RTL front end is expected to do):
  RGB -> YCbCr 4:4:4  BT.601 full range
        Y  = (77R + 150G + 29B + 128) >> 8
        Cb = ((-43R - 85G + 128B + 128) >> 8) + 128
        Cr = ((128R - 107G - 21B + 128) >> 8) + 128      (clip 0..255)
        grayscale images: Y = gray, Cb = Cr = 128
  4:4:4 -> 4:2:2  horizontal pair average (a + b + 1) >> 1
  4:2:2 -> 4:2:0  h264_golden.chroma422_to_420 (vertical pair average)

Geometry: images are scaled (integer box pre-filter when shrinking by >= 2x,
then nearest neighbour with integer index mapping) so that they cover the
requested size, then centre-cropped.  Width/height must be multiples of 16.

Main entry points
  natural_names(), synthetic_names(), all_names()
  get_test_image(name, W, H)          -> (name, Y, Cb420, Cr420)  numpy uint8
  get_test_image_lists(name, W, H)    -> same, as python lists of rows
                                         (what h264_golden.encode_frame wants;
                                         do NOT feed it uint8 numpy arrays --
                                         uint8 arithmetic would wrap)
  moving_sequence(n, W, H, kind)      -> list of (name, Y, Cb420, Cr420)
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from h264_golden import chroma422_to_420  # noqa: E402

SKIMAGE_NAMES = ['camera', 'astronaut', 'coffee', 'chelsea', 'rocket', 'brick',
                 'grass', 'gravel', 'text', 'page']
SKLEARN_NAMES = ['china', 'flower']
SYNTH_NAMES = ['flat0', 'flat255', 'flat128', 'flat_color',
               'grad_h', 'grad_v', 'grad_diag',
               'checker1', 'checker1_bw', 'checker4', 'checker16',
               'noise', 'noise_yuv', 'noise_mixed']


def natural_names():
    return SKIMAGE_NAMES + SKLEARN_NAMES


def synthetic_names():
    return list(SYNTH_NAMES)


def all_names():
    return natural_names() + synthetic_names()


# ----------------------------------------------------------------------------
# colour conversion
# ----------------------------------------------------------------------------
def rgb_to_ycbcr444(rgb):
    """rgb: HxWx3 uint8 (or HxW gray). returns Y, Cb, Cr (HxW uint8)."""
    a = np.asarray(rgb)
    if a.ndim == 2:
        y = a.astype(np.uint8)
        c = np.full_like(y, 128)
        return y, c, c.copy()
    a = a[:, :, :3].astype(np.int32)
    R, G, B = a[:, :, 0], a[:, :, 1], a[:, :, 2]
    Y = (77 * R + 150 * G + 29 * B + 128) >> 8
    Cb = ((-43 * R - 85 * G + 128 * B + 128) >> 8) + 128
    Cr = ((128 * R - 107 * G - 21 * B + 128) >> 8) + 128
    clip = lambda v: np.clip(v, 0, 255).astype(np.uint8)  # noqa: E731
    return clip(Y), clip(Cb), clip(Cr)


def chroma444_to_422(c):
    c = np.asarray(c, dtype=np.int32)
    return ((c[:, 0::2] + c[:, 1::2] + 1) >> 1).astype(np.uint8)


def chroma422_to_420_np(c422):
    return np.array(chroma422_to_420(np.asarray(c422, dtype=np.int32).tolist()), dtype=np.uint8)


def chroma444_to_420(c):
    return chroma422_to_420_np(chroma444_to_422(c))


def ycbcr444_to_420(Y, Cb, Cr):
    return np.asarray(Y, dtype=np.uint8), chroma444_to_420(Cb), chroma444_to_420(Cr)


def rgb_to_yuv420(rgb):
    return ycbcr444_to_420(*rgb_to_ycbcr444(rgb))


# ----------------------------------------------------------------------------
# geometry
# ----------------------------------------------------------------------------
def _box_down(a, k):
    """integer k x k box average (rounded), crops remainder."""
    if k <= 1:
        return a
    h, w = a.shape[0] // k * k, a.shape[1] // k * k
    a = a[:h, :w].astype(np.int64)
    sh = (h // k, k, w // k, k) + a.shape[2:]
    s = a.reshape(sh).sum(axis=(1, 3))
    return ((s + (k * k) // 2) // (k * k)).astype(np.uint8)


def fit_to_size(img, W, H):
    """scale (box/nearest, integer) to cover WxH, then centre crop."""
    a = np.asarray(img)
    h, w = a.shape[:2]
    # integer box pre-filter while the image is >= 2x larger than needed
    k = min(w // W, h // H)
    if k >= 2:
        a = _box_down(a, k)
        h, w = a.shape[:2]
    # nearest neighbour scale so that the result covers WxH (scale = max ratio)
    # scaled size sw x sh computed with integers
    if w * H >= h * W:          # height is the limiting dimension
        sh_, sw_ = H, (w * H + h - 1) // h
    else:
        sw_, sh_ = W, (h * W + w - 1) // w
    sw_, sh_ = max(sw_, W), max(sh_, H)
    yi = (np.arange(sh_) * h) // sh_
    xi = (np.arange(sw_) * w) // sw_
    a = a[yi][:, xi]
    oy, ox = (sh_ - H) // 2, (sw_ - W) // 2
    return np.ascontiguousarray(a[oy:oy + H, ox:ox + W])


# ----------------------------------------------------------------------------
# sources
# ----------------------------------------------------------------------------
def load_natural_rgb(name):
    if name in SKIMAGE_NAMES:
        import skimage.data
        return np.asarray(getattr(skimage.data, name)())
    if name in SKLEARN_NAMES:
        from sklearn.datasets import load_sample_image
        return np.asarray(load_sample_image(name + '.jpg'))
    raise KeyError(name)


def _seed(name, W, H):
    return (sum(ord(c) * (i + 1) for i, c in enumerate(name)) * 1000003 + W * 7919 + H) % (2 ** 32)


def synth_rgb(name, W, H):
    """synthetic RGB (HxWx3 uint8) or None for kinds generated directly in YUV."""
    yy, xx = np.mgrid[0:H, 0:W]
    if name == 'flat0':
        return np.zeros((H, W, 3), np.uint8)
    if name == 'flat255':
        return np.full((H, W, 3), 255, np.uint8)
    if name == 'flat128':
        return np.full((H, W, 3), 128, np.uint8)
    if name == 'flat_color':
        return np.broadcast_to(np.array([200, 40, 90], np.uint8), (H, W, 3)).copy()
    if name == 'grad_h':
        g = (xx * 255) // max(W - 1, 1)
        return np.stack([g, 255 - g, (g // 2) + 64], -1).astype(np.uint8)
    if name == 'grad_v':
        g = (yy * 255) // max(H - 1, 1)
        return np.stack([g, (g // 2) + 64, 255 - g], -1).astype(np.uint8)
    if name == 'grad_diag':
        g = ((xx + yy) * 255) // max(W + H - 2, 1)
        return np.stack([255 - g, g, g], -1).astype(np.uint8)
    if name.startswith('checker'):
        bw = name.endswith('_bw')
        n = int(name[len('checker'):].replace('_bw', ''))
        m = ((xx // n + yy // n) & 1).astype(bool)
        ca = np.array([255, 255, 255] if bw else [255, 230, 0], np.uint8)
        cb = np.array([0, 0, 0] if bw else [20, 0, 255], np.uint8)
        return np.where(m[..., None], ca, cb).astype(np.uint8)
    if name == 'noise':
        rng = np.random.default_rng(_seed(name, W, H))
        return rng.integers(0, 256, (H, W, 3), dtype=np.uint8)
    return None


def synth_yuv420(name, W, H):
    if name == 'noise_yuv':       # independent full-range noise in every plane
        rng = np.random.default_rng(_seed(name, W, H))
        return (rng.integers(0, 256, (H, W), dtype=np.uint8),
                rng.integers(0, 256, (H // 2, W // 2), dtype=np.uint8),
                rng.integers(0, 256, (H // 2, W // 2), dtype=np.uint8))
    if name == 'noise_mixed':
        # per-MB varying base level and noise amplitude (incl. flat MBs) --
        # gives many different nC contexts / coefficient counts for CAVLC coverage
        rng = np.random.default_rng(_seed(name, W, H))
        planes = []
        for (h, w, s) in ((H, W, 16), (H // 2, W // 2, 8), (H // 2, W // 2, 8)):
            p = np.zeros((h, w), np.int32)
            for by in range(0, h, s):
                for bx in range(0, w, s):
                    amp = int(rng.choice([0, 0, 1, 2, 3, 6, 12, 24, 48, 96, 128]))
                    base = int(rng.integers(0, 256))
                    blk = base + rng.integers(-amp, amp + 1, (s, s))
                    if rng.integers(0, 4) == 0:   # sparse spikes
                        mask = rng.integers(0, 12, (s, s)) == 0
                        blk = np.where(mask, rng.integers(0, 256, (s, s)), blk)
                    p[by:by + s, bx:bx + s] = blk
            planes.append(np.clip(p, 0, 255).astype(np.uint8))
        return tuple(planes)
    rgb = synth_rgb(name, W, H)
    if rgb is None:
        raise KeyError(name)
    return rgb_to_yuv420(rgb)


def get_test_image(name, W, H):
    """returns (name, Y, Cb420, Cr420) as numpy uint8 arrays (HxW, H/2xW/2)."""
    assert W % 16 == 0 and H % 16 == 0 and W >= 16 and H >= 16, (W, H)
    if name in SKIMAGE_NAMES or name in SKLEARN_NAMES:
        Y, Cb, Cr = rgb_to_yuv420(fit_to_size(load_natural_rgb(name), W, H))
    else:
        Y, Cb, Cr = synth_yuv420(name, W, H)
    return name, Y, Cb, Cr


def get_test_image_lists(name, W, H):
    n, Y, Cb, Cr = get_test_image(name, W, H)
    return n, Y.tolist(), Cb.tolist(), Cr.tolist()


def moving_sequence(n, W, H, kind='pan'):
    """deterministic moving content for speed/GIF demos.
    kind 'pan': window panning over astronaut + a moving coloured checker square;
    kind 'checker': a 16px checker scrolling diagonally by 3 px/frame.
    returns list of (name, Y, Cb420, Cr420) numpy uint8."""
    out = []
    if kind == 'pan':
        big = fit_to_size(load_natural_rgb('astronaut'), W + 4 * n + 32, H + 2 * n + 16)
        sq = max(16, min(W, H) // 4)
        for i in range(n):
            ox, oy = 4 * i, 2 * i
            fr = big[oy:oy + H, ox:ox + W].copy()
            px = (i * 7) % max(W - sq, 1)
            py = (i * 5) % max(H - sq, 1)
            yy, xx = np.mgrid[0:sq, 0:sq]
            m = ((xx // 4 + yy // 4) & 1).astype(bool)
            fr[py:py + sq, px:px + sq] = np.where(m[..., None], [255, 230, 0], [20, 0, 255])
            out.append((f'pan{i:03d}',) + rgb_to_yuv420(fr))
    elif kind == 'checker':
        yy, xx = np.mgrid[0:H, 0:W]
        for i in range(n):
            m = (((xx + 3 * i) // 16 + (yy + 3 * i) // 16) & 1).astype(bool)
            fr = np.where(m[..., None], np.uint8([255, 230, 0]), np.uint8([20, 0, 255])).astype(np.uint8)
            out.append((f'chk{i:03d}',) + rgb_to_yuv420(fr))
    else:
        raise KeyError(kind)
    return out


if __name__ == '__main__':
    import time
    t = time.time()
    for nm in all_names():
        for (W, H) in ((16, 16), (48, 32), (640, 480)):
            _, Y, U, V = get_test_image(nm, W, H)
            assert Y.shape == (H, W) and U.shape == (H // 2, W // 2) and V.shape == U.shape
            assert Y.dtype == np.uint8
    seq = moving_sequence(4, 176, 144)
    assert len(seq) == 4
    print('ok', len(all_names()), 'images', f'{time.time() - t:.1f}s')
