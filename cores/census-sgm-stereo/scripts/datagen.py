"""Procedural stereo data with exact integer ground truth (deterministic, fixed seeds).

Conventions (same as the golden model): left = reference view, a left pixel (x, y)
with disparity d appears in the right view at (x - d, y). Disparities are integers
in [0, 63].

Scenes
------
layered_scene(h, w, seed)        slanted background plane + boxes + disks, each with
                                 a smoothed-noise texture; always contains one
                                 textureless box and one repetitive-stripe box; the
                                 right view gets a small global brightness offset.
random_dot_stereogram(h, w, seed) binary random dots, background plane + raised square
random_small_frame(h, w, seed)   small random-ish textured pair (left, right) for
                                 harness / RTL smoke tests (disparities < w and < 64)
radiometric(right_gray, kind)    gray-domain uint8 distortion of the right camera:
                                 offset  : clip(g + 40)
                                 gain    : round(g * 0.6)
                                 gamma   : round(255 * (g / 255) ** 0.5)
                                 vignette: round(g * (1 - 0.45 * r^2 / rmax^2)),
                                           r from the image centre (W/2, H/2),
                                           rmax = distance to the farthest pixel
                                 (all arithmetic in int64/float64, NumPy round-half-even,
                                 clipped to [0, 255] and cast to uint8 at the end)

Rendering: every layer is defined on an extended canvas (w + 64 columns, so the
right view is covered up to its right edge) with its own texture, shape mask and
integer disparity map. The left view composites layers with a z-buffer on
disparity (larger = closer). The right view is a forward warp of every layer pixel
(x, y) -> (x - d, y) with the same z-buffer; the 1-pixel cracks left by slanted
surfaces are filled from the nearest pixel to their left in the same row (a
background pixel). A left pixel is occluded when its warp target is outside the
image or owned by a strictly closer surface.

CLI:  python scripts/datagen.py --list
"""
import argparse
import os
import sys

import numpy as np

DMAX = 63
MARGIN = 64

SCENARIO_NAMES = (
    # real data (Middlebury Motorcycle via scikit-image), see eval_quality.scenarios()
    "motorcycle", "motorcycle_med", "motorcycle_offset", "motorcycle_gain",
    "motorcycle_gamma", "motorcycle_vignette",
)
SYNTH_NAMES = ("layered_s1", "layered_s2", "layered_s3", "layered_s4", "rds_s1")
SYNTH_SIZES = ((320, 240), (640, 480))   # (W, H)
RADIOMETRIC_KINDS = ("offset", "gain", "gamma", "vignette")


# ----------------------------------------------------------------------------- textures
def _smooth(a, sigma):
    """Separable Gaussian blur (wrap border), float64. No SciPy dependency."""
    if sigma <= 0:
        return a
    r = int(np.ceil(3 * sigma))
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2)
    k /= k.sum()
    out = a.astype(np.float64)
    for axis in (0, 1):
        acc = np.zeros_like(out)
        for i, kv in enumerate(k):
            acc += kv * np.roll(out, i - r, axis=axis)
        out = acc
    return out


def _noise_texture(rng, h, w, sigma, mean, contrast):
    """Smoothed-noise texture: multi-scale blurred Gaussian noise, normalised."""
    t = _smooth(rng.standard_normal((h, w)), sigma)
    t += 0.5 * _smooth(rng.standard_normal((h, w)), max(0.7, sigma / 2.5))
    t = (t - t.mean()) / (t.std() + 1e-12)
    return mean + contrast * t


# ----------------------------------------------------------------------------- renderer
class _Layer:
    __slots__ = ("mask", "disp", "tex")

    def __init__(self, mask, disp, tex):
        self.mask = mask                     # bool (h, W)
        self.disp = disp.astype(np.int64)    # int  (h, W)
        self.tex = tex.astype(np.float64)    # float (h, W)


def _render(layers, h, w, rng, right_offset=0.0, noise_sigma=0.0):
    W = w + MARGIN
    # left view: z-buffer on disparity
    zl = np.full((h, W), -1, dtype=np.int64)
    left = np.zeros((h, W))
    for L in layers:
        sel = L.mask & (L.disp > zl)
        zl[sel] = L.disp[sel]
        left[sel] = L.tex[sel]
    # right view: forward warp with z-buffer
    zr = np.full((h, w), -1, dtype=np.int64)
    right = np.zeros((h, w))
    ys, xs = np.mgrid[0:h, 0:W]
    for L in layers:
        y = ys[L.mask]
        xr = xs[L.mask] - L.disp[L.mask]
        d = L.disp[L.mask]
        t = L.tex[L.mask]
        ok = (xr >= 0) & (xr < w)
        y, xr, d, t = y[ok], xr[ok], d[ok], t[ok]
        # process in increasing disparity so the closest write lands last
        order = np.argsort(d, kind="stable")
        y, xr, d, t = y[order], xr[order], d[order], t[order]
        cur = zr[y, xr]
        win = d >= cur
        zr[y[win], xr[win]] = d[win]
        right[y[win], xr[win]] = t[win]
    # fill cracks from the left neighbour (background)
    holes = zr < 0
    if holes.any():
        for yy, xx in zip(*np.nonzero(holes)):
            x0 = xx
            while x0 > 0 and zr[yy, x0] < 0:
                x0 -= 1
            if zr[yy, x0] < 0:   # hole at column 0: take nearest from the right
                x0 = xx
                while x0 < w - 1 and zr[yy, x0] < 0:
                    x0 += 1
            right[yy, xx] = right[yy, x0]
        zr_f = zr.copy()
    else:
        zr_f = zr
    gt = zl[:, :w].copy()
    assert gt.min() >= 0 and gt.max() <= DMAX
    # occlusion: target outside or owned by a strictly closer surface
    yy, xx = np.mgrid[0:h, 0:w]
    xr = xx - gt
    occ = xr < 0
    inside = ~occ
    occ[inside] = zr_f[yy[inside], xr[inside]] > gt[inside]
    left = left[:, :w]
    if noise_sigma > 0:
        left = left + noise_sigma * rng.standard_normal(left.shape)
        right = right + noise_sigma * rng.standard_normal(right.shape)
    right = right + right_offset
    l8 = np.clip(np.round(left), 0, 255).astype(np.uint8)
    r8 = np.clip(np.round(right), 0, 255).astype(np.uint8)
    return l8, r8, gt.astype(np.int64), occ


def _background(rng, h, w, dmin, dmax, tex):
    """Slanted plane d = a + bx*x + by*y (rounded to integers), covering everything."""
    W = w + MARGIN
    ys, xs = np.mgrid[0:h, 0:W]
    bx = rng.uniform(-1, 1) * (dmax - dmin) / (2.0 * W)
    by = rng.uniform(0.3, 1.0) * (dmax - dmin) / (1.0 * h)
    d = dmin + bx * (xs - W / 2) + by * ys
    d = np.clip(np.round(d), dmin - 4 if dmin >= 4 else 0, dmax)
    return _Layer(np.ones((h, W), bool), d, tex)


def layered_scene(h, w, seed):
    """Slanted planes, boxes and disks with smoothed-noise textures.

    Returns (left uint8, right uint8, gt_disp int64, occlusion bool).
    Includes one textureless box, one repetitive-stripe box and a small global
    brightness offset (+3..+6 gray levels) of the right view.
    """
    rng = np.random.default_rng(10_000 + int(seed))
    W = w + MARGIN
    s = min(h, w) / 240.0                   # scale shapes with the image
    ys, xs = np.mgrid[0:h, 0:W]
    layers = [_background(rng, h, w, int(rng.integers(6, 12)), int(rng.integers(18, 26)),
                          _noise_texture(rng, h, W, 2.5 * s, 110, 35))]
    # occupied disparities for objects: keep them distinct so z-order is unambiguous
    n_obj = int(rng.integers(4, 7))
    dvals = rng.choice(np.arange(27, DMAX + 1), size=n_obj + 2, replace=False)

    def place_box(bw, bh):
        x0 = int(rng.integers(MARGIN // 2, max(MARGIN // 2 + 1, w - bw)))
        y0 = int(rng.integers(0, max(1, h - bh)))
        return (xs >= x0) & (xs < x0 + bw) & (ys >= y0) & (ys < y0 + bh)

    for i in range(n_obj):
        d = int(dvals[i])
        tex = _noise_texture(rng, h, W, rng.uniform(1.0, 3.0) * s,
                             rng.uniform(70, 190), rng.uniform(20, 45))
        if i % 2 == 0:
            bw, bh = int(rng.integers(30, 90) * s), int(rng.integers(30, 80) * s)
            m = place_box(bw, bh)
            if i == 0:  # slanted box: small integer ramp in x inside the box
                xr0 = xs[m].min()
                dd = np.where(m, d - np.clip((xs - xr0) // max(4, bw // 4), 0, 3), 0)
                layers.append(_Layer(m, np.clip(dd, 0, DMAX), tex))
                continue
        else:
            r = rng.uniform(15, 40) * s
            cx = rng.uniform(MARGIN // 2 + r, w - r)
            cy = rng.uniform(r, h - r)
            m = (xs - cx) ** 2 + (ys - cy) ** 2 <= r * r
        layers.append(_Layer(m, np.full((h, W), d), tex))
    # textureless region (constant intensity)
    m = place_box(int(rng.integers(40, 70) * s), int(rng.integers(30, 50) * s))
    layers.append(_Layer(m, np.full((h, W), int(dvals[n_obj])), np.full((h, W), 150.0)))
    # repetitive vertical stripes (period 8..12 px)
    period = int(rng.integers(8, 13))
    m = place_box(int(rng.integers(50, 90) * s), int(rng.integers(30, 50) * s))
    stripes = 128 + 60 * np.sign(np.sin(2 * np.pi * xs / period))
    layers.append(_Layer(m, np.full((h, W), int(dvals[n_obj + 1])), stripes))
    offset = float(rng.integers(3, 7))
    return _render(layers, h, w, rng, right_offset=offset, noise_sigma=1.0)


def random_dot_stereogram(h, w, seed):
    """Binary random dots: fronto-parallel background + a raised central square.

    Returns (left, right, gt_disp, occlusion) like layered_scene.
    """
    rng = np.random.default_rng(20_000 + int(seed))
    W = w + MARGIN
    ys, xs = np.mgrid[0:h, 0:W]
    dots = lambda: np.where(rng.random((h, W)) < 0.5, 40.0, 215.0)  # noqa: E731
    d_bg = int(rng.integers(8, 20))
    d_fg = int(rng.integers(36, 56))
    sq = int(min(h, w) * 0.45)
    x0 = (w - sq) // 2 + MARGIN // 4
    y0 = (h - sq) // 2
    m = (xs >= x0) & (xs < x0 + sq) & (ys >= y0) & (ys < y0 + sq)
    layers = [_Layer(np.ones((h, W), bool), np.full((h, W), d_bg), dots()),
              _Layer(m, np.full((h, W), d_fg), dots())]
    return _render(layers, h, w, rng)


def random_small_frame(h, w, seed):
    """Small random-ish textured pair (left uint8, right uint8) for harness tests.

    Mix of smoothed noise and a few constant-disparity rectangles; disparities are
    random in [0, min(w-1, 63)], plus a little independent pixel noise.
    """
    rng = np.random.default_rng(30_000 + int(seed))
    dmax = int(min(w - 1, DMAX))
    W = w + MARGIN
    ys, xs = np.mgrid[0:h, 0:W]
    layers = [_Layer(np.ones((h, W), bool), np.full((h, W), int(rng.integers(0, dmax // 2 + 1))),
                     _noise_texture(rng, h, W, rng.uniform(0.6, 2.0), 128, 50))]
    for _ in range(int(rng.integers(1, 4))):
        bw = int(rng.integers(2, max(3, w // 2)))
        bh = int(rng.integers(2, max(3, h // 2 + 1)))
        x0 = int(rng.integers(0, max(1, w - bw)))
        y0 = int(rng.integers(0, max(1, h - bh)))
        m = (xs >= x0) & (xs < x0 + bw) & (ys >= y0) & (ys < y0 + bh)
        layers.append(_Layer(m, np.full((h, W), int(rng.integers(0, dmax + 1))),
                             _noise_texture(rng, h, W, rng.uniform(0.5, 1.5),
                                            rng.uniform(40, 220), 40)))
    l8, r8, _, _ = _render(layers, h, w, rng, right_offset=float(rng.integers(-3, 4)),
                           noise_sigma=float(rng.uniform(0, 2)))
    return l8, r8


# ----------------------------------------------------------------------------- radiometric
def radiometric(right_gray, kind):
    """Distort the right camera's gray image (uint8 in, uint8 out). See module doc."""
    g = np.asarray(right_gray).astype(np.int64)
    h, w = g.shape
    if kind in (None, "none"):
        out = g
    elif kind == "offset":
        out = g + 40
    elif kind == "gain":
        out = np.round(g.astype(np.float64) * 0.6)
    elif kind == "gamma":
        out = np.round(255.0 * (g.astype(np.float64) / 255.0) ** 0.5)
    elif kind == "vignette":
        ys, xs = np.mgrid[0:h, 0:w]
        r2 = (xs - w / 2.0) ** 2 + (ys - h / 2.0) ** 2
        out = np.round(g.astype(np.float64) * (1.0 - 0.45 * r2 / r2.max()))
    else:
        raise ValueError(kind)
    return np.clip(out, 0, 255).astype(np.uint8)


# ----------------------------------------------------------------------------- synthetic set
def synthetic_set(sizes=SYNTH_SIZES):
    """Held-out synthetic set: yields (name, (w, h), left, right, gt, occ)."""
    for (w, h) in sizes:
        for i, name in enumerate(SYNTH_NAMES):
            if name.startswith("rds"):
                l, r, gt, occ = random_dot_stereogram(h, w, seed=i)
            else:
                l, r, gt, occ = layered_scene(h, w, seed=i + 1)
            yield name, (w, h), l, r, gt, occ


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--list", action="store_true", help="print scenario names")
    ap.add_argument("--dump", metavar="DIR", help="write synthetic scenes as .npy to DIR")
    a = ap.parse_args()
    if a.list:
        print("# RTL scenarios (Middlebury Motorcycle, build/rtl_out/<name>.npy)")
        for n in SCENARIO_NAMES:
            print(n)
        print("# held-out synthetic scenes (golden only), each at " +
              ", ".join(f"{w}x{h}" for w, h in SYNTH_SIZES))
        for n in SYNTH_NAMES:
            print(n)
        print("# radiometric kinds (right camera only)")
        for k in RADIOMETRIC_KINDS:
            print(k)
    if a.dump:
        os.makedirs(a.dump, exist_ok=True)
        for name, (w, h), l, r, gt, occ in synthetic_set():
            base = os.path.join(a.dump, f"{name}_{w}x{h}")
            np.save(base + "_left.npy", l)
            np.save(base + "_right.npy", r)
            np.save(base + "_gt.npy", gt)
            np.save(base + "_occ.npy", occ)
        print("wrote", a.dump)
    if not (a.list or a.dump):
        ap.print_help()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
