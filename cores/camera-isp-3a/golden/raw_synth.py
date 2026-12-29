"""Inverse-ISP RAW synthesizer (ground-truth generator for the camera ISP).

Scene model (all float64 until the final quantisation):

    sRGB (0..1)  --inverse sRGB EOTF-->  linear sRGB  (x exposure -> "GT linear")
      --inverse of SENSOR_CCM_Q10-->     white-balanced camera RGB
      --x illuminant response k_c-->     camera RGB under the illuminant (k_G = 1 is the max)
      --mosaic (CFA_PHASE)-->            one sample per pixel
      --x DN full scale, Poisson-Gaussian noise, + black level-->
      --hot/dead pixels (0.05 %, logged)--> clip to [0, 2^RAW_BITS-1]  -> uint16 RAW

The matching ISP register set is BL = black level, WB_GAIN = round(256 / k_c)
(the illuminant response is *defined* as 256 / WB_GAIN so the inverse is exactly
representable in u4.8; G gain = 256), CCM = SENSOR_CCM_Q10.  With those registers
the twin's CCM output (u12) approximates `GT linear * 4095`, i.e. the scene at the
stored exposure (white = EXPOSURE_HEADROOM of the RAW full scale).  Ground truth
sRGB = round(255 * oetf(clip(GT linear))) is what an ideal ISP would output.

Everything is seeded (numpy default_rng); no file I/O except `save_frame` /
`load_frame`.
"""
from __future__ import annotations

import json
import os

import numpy as np

try:  # golden helpers (only the float sRGB transfer functions are reused)
    from isp_ref import default_cfg, srgb_eotf_inv, srgb_oetf
except ImportError:  # pragma: no cover
    from golden.isp_ref import default_cfg, srgb_eotf_inv, srgb_oetf

# --------------------------------------------------------------------------
# sensor model constants
# --------------------------------------------------------------------------
# Camera(WB-balanced) -> linear sRGB, s16 Q10, every row sums to 1024 (white is
# preserved).  Typical magnitude for a consumer CMOS sensor (saturation boost
# ~1.65 on the diagonal).
SENSOR_CCM_Q10 = [1690, -484, -182,
                  -246, 1442, -172,
                  30, -476, 1470]

# Raw response to a white surface under each illuminant, normalised so G = 1 is
# the largest.  Values typical of a CMOS sensor with an IR-cut filter.  The
# exact k used is 256/round(256/k) so that WB_GAIN = 256/k is exact in u4.8.
ILLUMINANT_K_NOMINAL = {
    "2856K": (0.68, 1.00, 0.38),   # CIE A / tungsten
    # halogen; interpolated between 2856K and 4000K in mired (312.5 = 37.5 % of the way)
    # (added for the AWB firmware loop, scripts/awb_loop_twin.py)
    "3200K": (0.635, 1.00, 0.4325),
    "4000K": (0.56, 1.00, 0.52),   # cool-white fluorescent / TL84-like
    "6500K": (0.47, 1.00, 0.70),   # D65 daylight
}

RAW_FORMATS = {10: dict(bl=64), 12: dict(bl=256)}
EXPOSURE_HEADROOM = 0.92          # linear 1.0 -> 92 % of (full scale - BL)
DEFECT_FRACTION = 0.0005          # 0.05 %
# Poisson-Gaussian noise: full-well electrons at full scale, read noise in DN
NOISE = {10: dict(full_well=6000.0, read_dn=0.8), 12: dict(full_well=9000.0, read_dn=2.5)}

PHASE_NAMES = ["RGGB", "GRBG", "GBRG", "BGGR"]

# Published sRGB (D65, 8-bit) values of the 24 ColorChecker patches, row-major,
# as tabulated by BabelColor / X-Rite (pre-2014 formulation, widely reproduced).
COLORCHECKER_SRGB8 = [
    ("dark skin", (115, 82, 68)), ("light skin", (194, 150, 130)), ("blue sky", (98, 122, 157)),
    ("foliage", (87, 108, 67)), ("blue flower", (133, 128, 177)), ("bluish green", (103, 189, 170)),
    ("orange", (214, 126, 44)), ("purplish blue", (80, 91, 166)), ("moderate red", (193, 90, 99)),
    ("purple", (94, 60, 108)), ("yellow green", (157, 188, 64)), ("orange yellow", (224, 163, 46)),
    ("blue", (56, 61, 150)), ("green", (70, 148, 73)), ("red", (175, 54, 60)),
    ("yellow", (231, 199, 31)), ("magenta", (187, 86, 149)), ("cyan", (8, 133, 161)),
    ("white 9.5", (243, 243, 242)), ("neutral 8", (200, 200, 200)), ("neutral 6.5", (160, 160, 160)),
    ("neutral 5", (122, 122, 121)), ("neutral 3.5", (85, 85, 85)), ("black 2", (52, 52, 52)),
]


def ccm_matrix(q10=SENSOR_CCM_Q10):
    m = np.asarray(q10, dtype=np.int64).reshape(3, 3)
    assert np.all(m.sum(1) == 1024), "CCM rows must sum to 1024"
    return m / 1024.0


def illuminant(name):
    """Returns (k triple used for synthesis, WB_GAIN register triple)."""
    kn = np.asarray(ILLUMINANT_K_NOMINAL[name], dtype=np.float64)
    kn = kn / kn.max()
    gains = [int(round(256.0 / v)) for v in kn]
    k = np.array([256.0 / g for g in gains])
    # the WB stage only has gains >= 1.0 that matter here (u4.8, G fixed at 256)
    assert k[1] == 1.0 and k[1] >= k[0] and k[1] >= k[2], f"illuminant {name}: G must be the largest raw channel"
    assert all(256 <= g <= 4095 for g in gains), "gain not representable in u4.8 (>= 1.0)"
    return k, gains


# --------------------------------------------------------------------------
# geometry
# --------------------------------------------------------------------------
def cfa_colour(h, w, phase):
    """Colour (0 R, 1 G, 2 B) at every pixel for CFA_PHASE (spec section 4)."""
    y = np.arange(h)[:, None]
    x = np.arange(w)[None, :]
    ry = (y & 1) ^ ((phase >> 1) & 1)
    rx = (x & 1) ^ (phase & 1)
    site = ry * 2 + rx
    return np.array([0, 1, 1, 2])[site]


def mosaic(rgb, phase):
    """(H, W, 3) -> (H, W) by sampling the CFA colour of each pixel."""
    h, w, _ = rgb.shape
    col = cfa_colour(h, w, phase)
    return np.take_along_axis(rgb, col[:, :, None], axis=2)[:, :, 0]


# --------------------------------------------------------------------------
# sources
# --------------------------------------------------------------------------
NATURAL_SOURCES = {
    "astronaut": ("skimage.data.astronaut", "NASA, public domain (scikit-image sample data)"),
    "coffee": ("skimage.data.coffee", "Rachel Michetti, CC0 (scikit-image sample data)"),
    "chelsea": ("skimage.data.chelsea", "Stefan van der Walt, CC0 (scikit-image sample data)"),
    "rocket": ("skimage.data.rocket", "SpaceX, CC0 (scikit-image sample data)"),
    "china": ("sklearn load_sample_image('china.jpg')", "Flickr (danielbuechele), CC BY 2.0 (scikit-learn sample data)"),
    "flower": ("sklearn load_sample_image('flower.jpg')", "Flickr (vultilion), CC BY 2.0 (scikit-learn sample data)"),
}


def load_source(name):
    """8-bit sRGB (H, W, 3) uint8 of a named natural image."""
    if name in ("astronaut", "coffee", "chelsea", "rocket"):
        import skimage.data
        return np.ascontiguousarray(getattr(skimage.data, name)()[:, :, :3])
    if name in ("china", "flower"):
        from sklearn.datasets import load_sample_image
        return np.ascontiguousarray(load_sample_image(name + ".jpg"))
    raise KeyError(name)


def fit_image(img8, w, h):
    """Centre-crop to the w:h aspect and resize; returns float sRGB 0..1."""
    import cv2
    ih, iw = img8.shape[:2]
    if iw * h > ih * w:          # too wide
        cw = ih * w // h
        x0 = (iw - cw) // 2
        img8 = img8[:, x0:x0 + cw]
    else:
        ch = iw * h // w
        y0 = (ih - ch) // 2
        img8 = img8[y0:y0 + ch]
    f = img8.astype(np.float32) / 255.0
    interp = cv2.INTER_AREA if img8.shape[1] > w else cv2.INTER_CUBIC
    out = cv2.resize(f, (w, h), interpolation=interp)
    return np.clip(out.astype(np.float64), 0.0, 1.0)


def colorchecker(w, h, gap_frac=0.18, bg=0.20):
    """24-patch chart in sRGB 0..1 on a grey background.

    gap_frac = 0 gives a 'ColorChecker-only' scene (patches tile the frame).
    Returns (img, patches) with patches = list of dict(name, srgb8, box=[x0,y0,x1,y1])
    (x1/y1 exclusive), row-major as in COLORCHECKER_SRGB8.
    """
    img = np.full((h, w, 3), bg, dtype=np.float64)
    patches = []
    cw, ch = w / 6.0, h / 4.0
    for i, (nm, rgb) in enumerate(COLORCHECKER_SRGB8):
        r, c = divmod(i, 6)
        gx, gy = cw * gap_frac / 2, ch * gap_frac / 2
        x0, x1 = int(round(c * cw + gx)), int(round((c + 1) * cw - gx))
        y0, y1 = int(round(r * ch + gy)), int(round((r + 1) * ch - gy))
        img[y0:y1, x0:x1] = np.asarray(rgb) / 255.0
        patches.append(dict(name=nm, srgb8=list(rgb), box=[x0, y0, x1, y1]))
    return img, patches


def zone_plate(w, h):
    """Circular zone plate reaching 0.5 cycles/pixel (Nyquist) at the frame
    corner-inscribed radius max(w, h)/2; sRGB grey 0..1."""
    y, x = np.mgrid[0:h, 0:w].astype(np.float64)
    x -= (w - 1) / 2
    y -= (h - 1) / 2
    n = max(w, h)
    # local frequency = r / n cycles/pixel
    v = 0.5 + 0.45 * np.cos(np.pi * (x * x + y * y) / n)
    return np.repeat(v[:, :, None], 3, axis=2)


def slanted_edge(w, h, angle_deg=5.0, lo=0.2, hi=0.8, ss=8):
    """Near-vertical slanted edge (ISO 12233 style), 8x supersampled."""
    t = np.tan(np.deg2rad(angle_deg))
    acc = np.zeros((h, w))
    for sy in range(ss):
        for sx in range(ss):
            y = np.arange(h)[:, None] + (sy + 0.5) / ss - 0.5 - (h - 1) / 2
            x = np.arange(w)[None, :] + (sx + 0.5) / ss - 0.5 - (w - 1) / 2
            acc += (x - y * t) > 0
    a = acc / (ss * ss)
    v = lo + (hi - lo) * a
    return np.repeat(v[:, :, None], 3, axis=2)


def ramps(w, h):
    """Horizontal 0..1 sRGB ramps in 7 bands: grey, R, G, B, C, M, Y."""
    cols = [(1, 1, 1), (1, 0, 0), (0, 1, 0), (0, 0, 1), (0, 1, 1), (1, 0, 1), (1, 1, 0)]
    img = np.zeros((h, w, 3))
    ramp = np.linspace(0.0, 1.0, w)[None, :, None]
    for i, c in enumerate(cols):
        y0, y1 = h * i // len(cols), h * (i + 1) // len(cols)
        img[y0:y1] = ramp * np.asarray(c, dtype=np.float64)[None, None, :]
    return img


# --------------------------------------------------------------------------
# the synthesizer
# --------------------------------------------------------------------------
def synthesize(srgb, phase=0, raw_bits=10, illum="6500K", seed=0, noise=True,
               defects=True, ccm_q10=SENSOR_CCM_Q10, bl=None):
    """srgb: (H, W, 3) float 0..1.  Returns (raw uint16 (H,W), gt dict, cfg dict)."""
    srgb = np.clip(np.asarray(srgb, dtype=np.float64), 0.0, 1.0)
    h, w, _ = srgb.shape
    assert raw_bits in RAW_FORMATS
    rng = np.random.default_rng(seed)
    bl = RAW_FORMATS[raw_bits]["bl"] if bl is None else bl
    full = (1 << raw_bits) - 1
    span = EXPOSURE_HEADROOM * (full - bl)          # DN of linear 1.0 (G channel)
    # the twin's 12-bit domain value of linear 1.0, relative to 4095
    exposure = span * (1 << (12 - raw_bits)) / 4095.0

    lin = srgb_eotf_inv(srgb)                       # scene linear sRGB
    m = ccm_matrix(ccm_q10)
    minv = np.linalg.inv(m)
    cam = np.einsum("ij,hwj->hwi", minv, lin)       # WB-balanced camera RGB
    n_neg = int((cam < 0).sum())
    cam = np.clip(cam, 0.0, None)
    k, gains = illuminant(illum)
    cam_ill = cam * k[None, None, :]
    signal = mosaic(cam_ill, phase) * span          # DN above black

    nz = NOISE[raw_bits]
    if noise:
        dn_per_e = (full - bl) / nz["full_well"]
        electrons = rng.poisson(np.maximum(signal, 0) / dn_per_e)
        val = electrons * dn_per_e + rng.normal(0.0, nz["read_dn"], size=signal.shape)
    else:
        val = signal.copy()
    val = np.floor(val + bl + 0.5)

    dmap = np.zeros((h, w), np.uint8)
    dlist = []
    if defects:
        nd = max(1, int(round(DEFECT_FRACTION * h * w)))
        idx = rng.choice(h * w, size=nd, replace=False)
        kind = rng.integers(1, 3, size=nd)          # 1 hot, 2 dead
        for i, kd in zip(idx, kind):
            y, x = divmod(int(i), w)
            if kd == 1:
                v = float(np.floor(full * rng.uniform(0.8, 1.0)))
            else:
                v = float(np.floor(bl * rng.uniform(0.0, 1.0)))
            val[y, x] = v
            dmap[y, x] = kd
            dlist.append((y, x, int(kd)))
    raw = np.clip(val, 0, full).astype(np.uint16)

    gt_lin = np.clip(lin * exposure, 0.0, 1.0)
    gt_srgb = np.floor(255.0 * srgb_oetf(gt_lin) + 0.5).astype(np.uint8)
    gt = dict(lin=gt_lin, srgb=gt_srgb, defect_map=dmap,
              defects=np.array(dlist, dtype=np.int64).reshape(-1, 3),
              meta=dict(illuminant=illum, illum_k=[float(v) for v in k], sensor_ccm_q10=list(ccm_q10),
                        exposure=float(exposure), raw_bits=raw_bits, black_level=bl,
                        span_dn=float(span), noise=dict(enabled=bool(noise), **nz),
                        seed=int(seed), n_defects=len(dlist), n_cam_negative_clipped=n_neg))
    cfg = default_cfg(w, h)
    cfg.update(RAW_BITS=raw_bits, CFA_PHASE=int(phase), BL=[bl] * 4, WB_GAIN=list(gains),
               CCM=list(ccm_q10))
    return raw, gt, cfg


# --------------------------------------------------------------------------
# storage
# --------------------------------------------------------------------------
CFG_KEYS_SAVED = [k for k in default_cfg() if k != "GAMMA"]   # GAMMA = default sRGB LUT


def save_frame(outdir, name, raw, cfg, gt=None, extra=None):
    """Writes <name>.npy (uint16 HxW), <name>.json and (optionally) <name>_gt.npz."""
    os.makedirs(outdir, exist_ok=True)
    raw = np.asarray(raw, dtype=np.uint16)
    h, w = raw.shape
    assert (cfg["WIDTH"], cfg["HEIGHT"]) == (w, h)
    assert w <= 2048 and h <= 2048
    np.save(os.path.join(outdir, name + ".npy"), raw)
    rec = dict(name=name, W=w, H=h, phase=int(cfg["CFA_PHASE"]), phase_name=PHASE_NAMES[cfg["CFA_PHASE"]],
               raw_bits=int(cfg["RAW_BITS"]), raw=name + ".npy",
               cfg={k: cfg[k] for k in CFG_KEYS_SAVED},
               cfg_note="GAMMA omitted = default sRGB LUT; merge into isp_ref.default_cfg(W, H)")
    if gt is not None:
        gtf = name + "_gt.npz"
        np.savez_compressed(os.path.join(outdir, gtf),
                            lin_u16=np.round(gt["lin"] * 65535).astype(np.uint16),
                            srgb=gt["srgb"], defect_map=gt["defect_map"], defects=gt["defects"])
        rec["gt"] = dict(npz=gtf, lin_u16="linear sRGB GT x 65535 (H,W,3)", srgb="uint8 (H,W,3)",
                         defect_map="uint8 0 none/1 hot/2 dead", defects="(N,3) y,x,type",
                         **gt["meta"])
    if extra:
        rec.update(extra)
    with open(os.path.join(outdir, name + ".json"), "w") as f:
        json.dump(rec, f, indent=1, default=int)
    return rec


def load_frame(json_path):
    """Returns (raw int64 (H,W), cfg (full default_cfg dict), meta dict, gt dict|None)."""
    with open(json_path) as f:
        rec = json.load(f)
    d = os.path.dirname(json_path)
    raw = np.load(os.path.join(d, rec["raw"])).astype(np.int64)
    cfg = default_cfg(rec["W"], rec["H"])
    cfg.update(rec["cfg"])
    gt = None
    if "gt" in rec:
        z = np.load(os.path.join(d, rec["gt"]["npz"]))
        gt = dict(lin=z["lin_u16"].astype(np.float64) / 65535.0, srgb=z["srgb"],
                  defect_map=z["defect_map"], defects=z["defects"])
    return raw, cfg, rec, gt
