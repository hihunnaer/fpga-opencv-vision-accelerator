"""Synthetic lens / defocus model for the AF loop (v1.7).

Scene: three depth planes, back to front
    far  : full-frame background,              depth in [3.0, 8.0] m
    mid  : a side panel (left or right fifth), depth in [0.9, 2.0] m
    subj : the centre subject (~ 5/8 W x 2/3 H), depth drawn from the
           near [0.30, 0.60] m, mid [0.9, 2.0] m or far [3.0, 8.0] m range
Each plane is an sRGB texture (gratings, random bars, checker, blobs), seeded.

Lens: positions p = 0 .. N_POS-1 focus at the object distance d_f(p) with
    1/d_f(p) = D_INF + p * (D_NEAR - D_INF) / (N_POS - 1)      [diopters]
Thin-lens defocus: a point at depth d is imaged as a uniform disk (pillbox PSF)
with radius
    r(p, d) = K_BLUR * |1/d - 1/d_f(p)|                         [pixels]
(blur-circle diameter = A * v * |1/d - 1/d_f| for aperture A and image
distance v ~ f, i.e. proportional to the diopter error).  Rendering is in
linear light, per plane: out = out * (1 - (m*psf)) + (t*m)*psf (back to front,
occlusion-correct for the in-focus foreground, the usual layered approximation).

Sensor: the noiseless signal path is the one of golden/raw_synth.synthesize
(inverse CCM, illuminant response, mosaic, DN span), then exposure E (Q8, as in
golden/ae_fw.sensor) and the same Poisson-Gaussian noise model (raw_synth.NOISE
for RAW12: 9000 e- full well, 2.5 DN read noise) and a fixed per-scene defect
map (0.05 %, hot/dead), clipped to 12 bits.

  make_scene(seed)                 -> scene dict (textures, masks, depths, true best lens_pos)
  render_signal(sc, p)             -> noiseless signal (DN above black at E = 1.0), int64 mosaic
  render_raw(sc, p, e, rng)        -> noisy RAW12 frame at lens position p, exposure e
  true_best(sc)                    -> argmin_p |1/d_subj - 1/d_f(p)|
"""
from __future__ import annotations

import numpy as np

try:
    import raw_synth as S
    from isp_ref import srgb_eotf_inv
except ImportError:  # pragma: no cover
    from golden import raw_synth as S
    from golden.isp_ref import srgb_eotf_inv

W, H = 160, 120
N_POS = 33
D_INF, D_NEAR = 0.10, 3.50          # diopters: focus 10 m ... 0.29 m
K_BLUR = 9.0                        # px per diopter (one lens step = 0.96 px of blur radius)
RAW_BITS, BL = 12, 256
PLANES = dict(near=(0.30, 0.60), mid=(0.90, 2.00), far=(3.0, 8.0))


def diopter(p):
    return D_INF + p * (D_NEAR - D_INF) / (N_POS - 1)


def blur_radius(p, d):
    return K_BLUR * abs(1.0 / d - diopter(p))


def true_best(sc):
    return int(np.argmin([abs(1.0 / sc["d_subj"] - diopter(p)) for p in range(N_POS)]))


# ---------------------------------------------------------------------------
# textures
# ---------------------------------------------------------------------------
def _texture(rng, h, w):
    """sRGB (h, w, 3) 0..1 texture with structure at several scales."""
    y, x = np.mgrid[0:h, 0:w].astype(np.float64)
    base = rng.uniform(0.15, 0.55, 3)
    col2 = rng.uniform(0.25, 0.95, 3)
    kind = rng.integers(0, 4)
    if kind == 0:                                   # oriented grating, period 3..10 px
        th = rng.uniform(0, np.pi)
        per = rng.uniform(3.0, 10.0)
        a = 0.5 + 0.5 * np.sin(2 * np.pi * (x * np.cos(th) + y * np.sin(th)) / per)
    elif kind == 1:                                 # random vertical / horizontal bars ("text")
        a = np.zeros((h, w))
        for _ in range(int(rng.integers(30, 80))):
            x0, y0 = int(rng.integers(0, w)), int(rng.integers(0, h))
            if rng.random() < 0.5:
                a[y0:y0 + int(rng.integers(4, 14)), x0:x0 + int(rng.integers(1, 4))] = 1
            else:
                a[y0:y0 + int(rng.integers(1, 4)), x0:x0 + int(rng.integers(4, 14))] = 1
    elif kind == 2:                                 # checker 4..12 px
        c = int(rng.integers(4, 13))
        a = (((x // c) + (y // c)) % 2).astype(np.float64)
    else:                                           # blobs + fine noise
        a = np.zeros((h, w))
        for _ in range(int(rng.integers(15, 40))):
            cx, cy, r = rng.uniform(0, w), rng.uniform(0, h), rng.uniform(2, 9)
            a = np.maximum(a, ((x - cx) ** 2 + (y - cy) ** 2 < r * r).astype(np.float64))
        a = 0.8 * a + 0.2 * rng.random((h, w))
    return base[None, None, :] * (1 - a[..., None]) + col2[None, None, :] * a[..., None]


def make_scene(seed, subj_plane=None, illum="6500K"):
    rng = np.random.default_rng(seed)
    if subj_plane is None:
        subj_plane = ["near", "mid", "far"][int(rng.integers(0, 3))]
    d_far = float(rng.uniform(*PLANES["far"]))
    d_mid = float(rng.uniform(*PLANES["mid"]))
    d_subj = float(rng.uniform(*PLANES[subj_plane]))
    y, x = np.mgrid[0:H, 0:W]
    m_mid = np.zeros((H, W))
    if rng.random() < 0.5:
        m_mid[:, : W // 5] = 1
    else:
        m_mid[:, 4 * W // 5:] = 1
    m_mid[: H // 6] = 0
    sx0, sx1, sy0, sy1 = 3 * W // 16, 13 * W // 16, H // 6, 5 * H // 6
    m_subj = ((x >= sx0) & (x < sx1) & (y >= sy0) & (y < sy1)).astype(np.float64)
    lin = [srgb_eotf_inv(_texture(rng, H, W)) for _ in range(3)]
    return dict(seed=int(seed), subj_plane=subj_plane, d_far=d_far, d_mid=d_mid, d_subj=d_subj,
                lin=lin, masks=[np.ones((H, W)), m_mid, m_subj], depths=[d_far, d_mid, d_subj],
                illum=illum, defects=_defects(rng), cache={})


def _defects(rng):
    nd = max(1, int(round(S.DEFECT_FRACTION * H * W)))
    idx = rng.choice(H * W, size=nd, replace=False)
    kind = rng.integers(1, 3, size=nd)
    full = (1 << RAW_BITS) - 1
    val = np.where(kind == 1, np.floor(full * rng.uniform(0.8, 1.0, nd)), np.floor(BL * rng.uniform(0, 1, nd)))
    return idx, val.astype(np.int64)


# ---------------------------------------------------------------------------
# rendering
# ---------------------------------------------------------------------------
def pillbox(r, ss=8):
    """Normalised uniform-disk PSF of radius r px (anti-aliased by ss x ss supersampling)."""
    if r < 0.05:
        return np.ones((1, 1))
    n = int(np.ceil(r + 0.5))
    o = (np.arange(ss) + 0.5) / ss - 0.5
    g = np.arange(-n, n + 1)
    yy = g[:, None, None, None] + o[None, None, :, None]
    xx = g[None, :, None, None] + o[None, None, None, :]
    k = ((xx * xx + yy * yy) <= r * r).mean(axis=(2, 3))
    if k.sum() == 0:
        return np.ones((1, 1))
    return k / k.sum()


def _conv(img, k):
    """2-D convolution, reflect padding (img (H, W) or (H, W, C))."""
    if k.shape == (1, 1):
        return img.copy()
    from scipy.signal import fftconvolve
    n = k.shape[0] // 2
    if img.ndim == 3:
        return np.stack([_conv(img[..., c], k) for c in range(img.shape[2])], -1)
    pad = np.pad(img, n, mode="symmetric")
    return fftconvolve(pad, k, mode="valid")


def render_linear(sc, p):
    """Linear-light scene (H, W, 3) at lens position p."""
    if p in sc["cache"]:
        return sc["cache"][p]
    out = np.zeros((H, W, 3))
    order = [0] + sorted((1, 2), key=lambda i: -sc["depths"][i])       # background, then back to front
    for i in order:
        t, m, d = sc["lin"][i], sc["masks"][i], sc["depths"][i]
        k = pillbox(blur_radius(p, d))
        a = _conv(m, k)[..., None]
        out = out * (1 - a) + _conv(t * m[..., None], k)
    sc["cache"][p] = out
    return out


def render_signal(sc, p, phase=0):
    """Noiseless sensor signal: DN above black at exposure 1.0 (E = 256), int64 (H, W)."""
    lin = render_linear(sc, p)
    full = (1 << RAW_BITS) - 1
    span = S.EXPOSURE_HEADROOM * (full - BL)
    cam = np.clip(np.einsum("ij,hwj->hwi", np.linalg.inv(S.ccm_matrix()), lin), 0.0, None)
    k, _ = S.illuminant(sc["illum"])
    return np.floor(S.mosaic(cam * k[None, None, :], phase) * span + 0.5).astype(np.int64)


def wb_gains(sc):
    return list(S.illuminant(sc["illum"])[1])


def render_raw(sc, p, e, rng, light=1.0, phase=0):
    """Noisy RAW12 at lens position p and exposure e (Q8, 256 = 1.0); light scales the scene."""
    s = render_signal(sc, p, phase).astype(np.float64) * light * (e / 256.0)
    full = (1 << RAW_BITS) - 1
    nz = S.NOISE[RAW_BITS]
    dn_per_e = (full - BL) / nz["full_well"]
    val = rng.poisson(np.maximum(s, 0) / dn_per_e) * dn_per_e + rng.normal(0.0, nz["read_dn"], size=s.shape)
    val = np.floor(val + BL + 0.5)
    idx, dv = sc["defects"]
    val.reshape(-1)[idx] = dv
    return np.clip(val, 0, full).astype(np.int64)
