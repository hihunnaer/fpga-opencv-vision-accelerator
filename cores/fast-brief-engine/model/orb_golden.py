"""v2 golden: integer intensity-centroid orientation (32 bins) + steered BRIEF-256.

Orientation (same moments as OpenCV ORB ICAngles, half_k = 15, umax as in ORB):
  m10 = sum u*I(c+(u,v)),  m01 = sum v*I(c+(u,v))  over |v| <= 15, |u| <= umax[|v|]
  on the (unsmoothed) pyramid-level image.  Integers (|m| < 2^22).
Angle bin (no atan, integer only):  bin = floor(atan2(m01, m10) mod 360 / 11.25) in 0..31,
  computed with half-open quadrants (q0: x>0,y>=0; q1: x<=0,y>0; q2: x<0,y<=0; q3: x>=0,y<0),
  in-quadrant (p, r) = magnitudes along / across the quadrant's start axis, then
     r <= p :  s = #{k=1..4 : r*2^16 >= p*T_k}            (T_4 = 2^16, i.e. 45 deg -> s = 4)
     r >  p :  s = 7 - #{k=1..3 : p*2^16 >  r*T_k},      T_k = round(tan(k*11.25 deg) * 2^16)
     bin = 8q + s
  m10 = m01 = 0 -> bin 0.  This integer rule is THE definition (RTL == golden); agreement with
  exact float atan2 and with cv2.ORB angles is reported, not gated.

Steered BRIEF (PATCH 31, R = 15):
  base pairs: 256 pairs from an isotropic Gaussian (sigma = 31/5), rounded, each point inside the
  disk x^2+y^2 <= 15^2, p != q, seed V2_PAIR_SEED.  Rotation for bin b by the bin-centre angle
  theta_b = (b + 0.5) * 11.25 deg, ORB convention:
     col = cvRound(x cos - y sin),  row = cvRound(x sin + y cos)    (cvRound = round-half-even)
  (disk => rotated points stay within +-15).  bit k = s(c + rot(p_k)) < s(c + rot(q_k)), s = 5x5
  binomial smoothing of the level image.
Validity per level (W, H = level size): valid iff 17 <= x <= W-18 and 17 <= y <= H-18
  (orientation disk 15 + smoothing 2); else bin = 0, descriptor = 0, valid = 0.
"""
import math
import numpy as np
from brief_golden import smooth

HALF_K = 15
V2_PAIR_SEED = 20261205
TAN_Q16 = [int(round(math.tan(math.radians(k * 11.25)) * 65536)) for k in (1, 2, 3)]


def umax_table(half_k=HALF_K):
    """Exact replica of ORB's umax construction (orb.cpp)."""
    umax = [0] * (half_k + 2)
    vmax = int(math.floor(half_k * math.sqrt(2.0) / 2 + 1))
    vmin = int(math.ceil(half_k * math.sqrt(2.0) / 2))
    for v in range(vmax + 1):
        umax[v] = int(np.rint(math.sqrt(half_k * half_k - v * v)))
    v0 = 0
    for v in range(half_k, vmin - 1, -1):
        while umax[v0] == umax[v0 + 1]:
            v0 += 1
        umax[v] = v0
        v0 += 1
    return umax[:half_k + 1]


def disk_offsets(half_k=HALF_K):
    um = umax_table(half_k)
    return [(u, v) for v in range(-half_k, half_k + 1) for u in range(-um[abs(v)], um[abs(v)] + 1)]


def moments(img, xs, ys):
    img = np.asarray(img).astype(np.int64)
    offs = np.array(disk_offsets(), np.int64)
    xs = np.asarray(xs, np.int64)[:, None]
    ys = np.asarray(ys, np.int64)[:, None]
    vals = img[ys + offs[None, :, 1], xs + offs[None, :, 0]]
    m10 = (vals * offs[None, :, 0]).sum(1)
    m01 = (vals * offs[None, :, 1]).sum(1)
    return m10, m01


def angle_bin(m10, m01):
    x = int(m10); y = int(m01)
    if x == 0 and y == 0:
        return 0
    # half-open quadrants so that the in-quadrant angle t is in [0, 90)
    if x > 0 and y >= 0:
        q, p, r = 0, x, y          # start axis +x
    elif x <= 0 and y > 0:
        q, p, r = 1, y, -x         # start axis +y
    elif x < 0 and y <= 0:
        q, p, r = 2, -x, -y        # start axis -x
    else:
        q, p, r = 3, -y, x         # start axis -y
    # p > 0, r >= 0, t = atan2(r, p)
    if r <= p:                     # t in [0, 45]  (k = 4: tan 45 = 1 exactly -> bin 4 at t = 45)
        s = sum(1 for T in TAN_Q16 + [65536] if (r << 16) >= p * T)
    else:                          # t in (45, 90): t = 90 - atan(p/r)
        s = 7 - sum(1 for T in TAN_Q16 if (p << 16) > r * T)
    return 8 * q + s


def v2_base_pairs(seed=V2_PAIR_SEED):
    rng = np.random.default_rng(seed)
    sigma = 31 / 5.0
    out = []
    while len(out) < 256:
        v = np.rint(rng.normal(0.0, sigma, 4)).astype(int)
        if v[0] ** 2 + v[1] ** 2 > 225 or v[2] ** 2 + v[3] ** 2 > 225:
            continue
        if v[0] == v[2] and v[1] == v[3]:
            continue
        out.append(tuple(int(x) for x in v))
    return np.array(out, np.int64)


def steered_tables(seed=V2_PAIR_SEED):
    """(32, 256, 4) int: for each bin, rotated (dx1, dy1, dx2, dy2)."""
    P = v2_base_pairs(seed).astype(np.float64)
    T = np.zeros((32, 256, 4), np.int64)
    for b in range(32):
        th = math.radians((b + 0.5) * 11.25)
        c, s = math.cos(th), math.sin(th)
        for k, (x1, y1, x2, y2) in enumerate(P):
            T[b, k] = [np.rint(x1 * c - y1 * s), np.rint(x1 * s + y1 * c),
                       np.rint(x2 * c - y2 * s), np.rint(x2 * s + y2 * c)]
    assert np.abs(T).max() <= 15
    return T


_TAB = None


def v2_valid(x, y, W, H):
    return 17 <= x <= W - 18 and 17 <= y <= H - 18


def describe_v2(img, kps_xy, sm=None):
    """Return (bins (N,), words (N,4) uint64, valid (N,) bool, m10, m01) for keypoints on one level."""
    global _TAB
    if _TAB is None:
        _TAB = steered_tables()
    img = np.asarray(img, np.uint8)
    H, W = img.shape
    kps_xy = np.asarray(kps_xy, np.int64).reshape(-1, 2)
    n = len(kps_xy)
    bins = np.zeros(n, np.int64)
    words = np.zeros((n, 4), np.uint64)
    m10 = np.zeros(n, np.int64); m01 = np.zeros(n, np.int64)
    valid = np.array([v2_valid(int(x), int(y), W, H) for x, y in kps_xy], bool)
    if not valid.any():
        return bins, words, valid, m10, m01
    if sm is None:
        sm = smooth(img)
    xs, ys = kps_xy[valid, 0], kps_xy[valid, 1]
    a, b = moments(img, xs, ys)
    m10[valid], m01[valid] = a, b
    vb = np.array([angle_bin(p, q) for p, q in zip(a, b)], np.int64)
    bins[valid] = vb
    T = _TAB[vb]                                       # (nv, 256, 4)
    A = sm[ys[:, None] + T[:, :, 1], xs[:, None] + T[:, :, 0]]
    B = sm[ys[:, None] + T[:, :, 3], xs[:, None] + T[:, :, 2]]
    bits = (A < B).astype(np.uint64)
    w = np.zeros((len(xs), 4), np.uint64)
    for k in range(256):
        w[:, k // 64] |= bits[:, k] << np.uint64(k % 64)
    words[valid] = w
    return bins, words, valid, m10, m01
