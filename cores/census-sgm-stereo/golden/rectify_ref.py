"""Bit-exact golden model of the streaming rectification front end (v2.0).

Fixed-point conventions (docs/spec.md section 9):
  map coordinate : 1/32 px (INTER_BITS = 5), absolute source position s = 32*x + offset
  node map       : one (dx, dy) offset pair per 2^G x 2^G cell corner, signed 16 bit, 1/32 px
  decompression  : V  = 2^G * N0 + fy * (N1 - N0)          (vertical, at both cell edges)
                   o  = (2^G * V0 + fx * (V1 - V0) + 2^(2G-1)) >> 2G   (floor shift)
  bilinear       : out = (sum of w_ij * p_ij + 512) >> 10, w = (32-fx|fx) * (32-fy|fy)
                   identical to OpenCV's 15-bit table ((sum 32*w*p + 16384) >> 15)
  border         : a neighbour outside the image reads 0 (BORDER_CONSTANT, value 0)
  line window    : a neighbour row outside [y-U, y-U+N-1] reads 0 and is reported (`window_miss`)
"""
import numpy as np

SUB = 32            # INTER_TAB_SIZE
G_DEFAULT = 4       # 16 x 16 cells
N_DEFAULT = 32      # line-buffer rows


def grid_shape(h, w, G=G_DEFAULT):
    """Number of nodes (rows, cols) needed for an h x w output frame."""
    return ((h - 1) >> G) + 2, ((w - 1) >> G) + 2


def decompress(nodes, h, w, G=G_DEFAULT):
    """nodes: (gh, gw, 2) int offsets (dx, dy) in 1/32 px -> (h, w, 2) int64 offsets."""
    n = np.asarray(nodes).astype(np.int64)
    gh, gw = grid_shape(h, w, G)
    assert n.shape[0] >= gh and n.shape[1] >= gw
    assert n.min() >= -32768 and n.max() <= 32767
    y, x = np.arange(h), np.arange(w)
    gy, fy = y >> G, (y & ((1 << G) - 1))[:, None, None]
    gx, fx = x >> G, (x & ((1 << G) - 1))[None, :, None]
    V = (n[gy] << G) + fy * (n[gy + 1] - n[gy])             # (h, gw', 2)
    acc = (V[:, gx] << G) + fx * (V[:, gx + 1] - V[:, gx])
    return (acc + (1 << (2 * G - 1))) >> (2 * G)


def absolute(off):
    """Offsets -> absolute source coordinates in 1/32 px."""
    h, w = off.shape[:2]
    s = off.copy()
    s[..., 0] += SUB * np.arange(w)[None, :]
    s[..., 1] += SUB * np.arange(h)[:, None]
    return s


def to_cv_maps(s):
    """Absolute 1/32 px coordinates -> OpenCV fixed-point maps (CV_16SC2, CV_16UC1)."""
    m1 = (s >> 5).astype(np.int16)
    m2 = ((s[..., 1] & 31) * SUB + (s[..., 0] & 31)).astype(np.uint16)
    return m1, m2


def from_cv_maps(m1, m2):
    f = m2.astype(np.int64)
    s = m1.astype(np.int64) * SUB
    s[..., 0] += f & 31
    s[..., 1] += (f >> 5) & 31
    return s


def remap(src, s, up=None, N=N_DEFAULT):
    """Integer bilinear remap. s: (h, w, 2) absolute coordinates in 1/32 px.
    up (U register): None = unlimited line buffer; otherwise rows outside the window
    [y-U, y-U+N-1] read 0. Returns (image, number of in-image neighbours lost to the window)."""
    a = np.asarray(src)
    assert a.dtype == np.uint8
    a = a.astype(np.int64)
    H, W = a.shape
    h, w = s.shape[:2]
    sx, sy = s[..., 0] >> 5, s[..., 1] >> 5
    fx, fy = s[..., 0] & 31, s[..., 1] & 31
    yy = np.arange(h)[:, None]
    acc = np.zeros((h, w), np.int64)
    miss = 0
    for j in (0, 1):
        for i in (0, 1):
            r, c = sy + j, sx + i
            ok = (r >= 0) & (r < H) & (c >= 0) & (c < W)
            if up is not None:
                win = (r >= yy - up) & (r <= yy - up + N - 1)
                miss += int((ok & ~win).sum())
                ok &= win
            p = np.where(ok, a[np.clip(r, 0, H - 1), np.clip(c, 0, W - 1)], 0)
            acc += p * (fx if i else 32 - fx) * (fy if j else 32 - fy)
    return ((acc + 512) >> 10).astype(np.uint8), miss


def window_params(s_list, H):
    """Vertical reach of the maps: U = rows needed above y, Dn = rows needed below y
    (bottom bilinear neighbour included, rows outside the image ignored)."""
    U = Dn = 0
    for s in s_list:
        yy = np.arange(s.shape[0])[:, None]
        sy = s[..., 1] >> 5
        r0, r1 = sy, sy + 1
        in0, in1 = (r0 >= 0) & (r0 < H), (r1 >= 0) & (r1 < H)
        if in0.any():
            U = max(U, int((yy - r0)[in0].max()))
            Dn = max(Dn, int((r0 - yy)[in0].max()))
        if in1.any():
            U = max(U, int((yy - r1)[in1].max()))
            Dn = max(Dn, int((r1 - yy)[in1].max()))
    return U, Dn


# ---------------------------------------------------------------------------
# calibration helpers (floating point, software side only)
def camera_pair(w, h, seed=None):
    """Synthetic stereo calibration: mild radial/tangential distortion plus small rotations.
    seed None = the fixed evaluation camera; otherwise random within the same ranges."""
    import cv2
    f = 995.0 * w / 741.0
    P = np.array([[f, 0, (w - 1) / 2.0], [0, f, (h - 1) / 2.0], [0, 0, 1.0]])
    if seed is None:
        rot = [(0.35, -0.40, 0.60), (-0.30, 0.45, -0.50)]          # degrees about x, y, z
        dist = [(-0.12, 0.03, 0.0005, -0.0004, 0.0), (-0.10, 0.02, -0.0004, 0.0005, 0.0)]
        k = [(1.000, 1.002, 1.5, -1.0), (0.998, 1.001, -1.2, 1.4)]
    else:
        r = np.random.default_rng(seed)
        rot = [tuple(r.uniform(-0.6, 0.6, 3)) for _ in range(2)]
        dist = [(r.uniform(-0.18, 0.08), r.uniform(-0.03, 0.04), r.uniform(-1e-3, 1e-3),
                 r.uniform(-1e-3, 1e-3), 0.0) for _ in range(2)]
        k = [(r.uniform(0.99, 1.01), r.uniform(0.99, 1.01), r.uniform(-3, 3), r.uniform(-3, 3)) for _ in range(2)]
    cams = []
    for a, d, (sx, sy, cx, cy) in zip(rot, dist, k):
        K = np.array([[f * sx, 0, P[0, 2] + cx], [0, f * sy, P[1, 2] + cy], [0, 0, 1.0]])
        R, _ = cv2.Rodrigues(np.deg2rad(np.array(a, dtype=np.float64)))
        cams.append(dict(K=K, D=np.array(d, dtype=np.float64), R=R, P=P))
    return cams


def cv_fixed_map(cam, w, h):
    """OpenCV's own dense map: initUndistortRectifyMap -> convertMaps(CV_16SC2)."""
    import cv2
    mx, my = cv2.initUndistortRectifyMap(cam["K"], cam["D"], cam["R"], cam["P"], (w, h), cv2.CV_32FC1)
    return cv2.convertMaps(mx, my, cv2.CV_16SC2)


def nodes_from_camera(cam, w, h, G=G_DEFAULT):
    """Sample the float map at the cell corners, as rounded 1/32 px offsets (int32)."""
    import cv2
    gh, gw = grid_shape(h, w, G)
    c = 1 << G
    mx, my = cv2.initUndistortRectifyMap(cam["K"], cam["D"], cam["R"], cam["P"],
                                         ((gw - 1) * c + 1, (gh - 1) * c + 1), cv2.CV_32FC1)
    gx = np.arange(gw)[None, :] * c
    gy = np.arange(gh)[:, None] * c
    ox = np.rint((mx[::c, ::c].astype(np.float64) - gx) * SUB)
    oy = np.rint((my[::c, ::c].astype(np.float64) - gy) * SUB)
    return np.stack([ox, oy], axis=-1).astype(np.int32)
