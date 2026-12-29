"""Bit-exact NumPy golden model of the census 5x5 + SGM stereo engine.

All arithmetic is done in int64 (images are cast on entry) so that no
uint8 wrap-around can happen (see the WARNING in docs/spec.md: NumPy 2 keeps
`150 * uint8` in uint8 and silently wraps, which changes bad-2 by 6 points).

Integer semantics (identical to the RTL, see docs/spec.md):
  gray    = (9798 R + 19235 G + 3735 B + 16384) >> 15           (== cv2 RGB2GRAY)
  census  = 5x5, edge replicate, bit = neighbour < centre, raster order skipping
            the centre, first neighbour (dy=-2,dx=-2) is bit 23 (MSB)
  C(p,d)  = popcount(cL(x) ^ cR(x-d)) in [0,24];  C = 24 when x < d
  L_r(p,d)= C + min(L(q,d), L(q,d-1)+P1, L(q,d+1)+P1, m(q)+P2) - m(q)
            q = p - r, L = C when q is outside the image
  paths   = H (-1,0), TL (-1,-1), T (0,-1), TR (+1,-1);  PATHS=3 drops H
  S       = sum of paths;  disp = argmin_d S (lowest d wins ties)
  median  = optional 3x3, cv2.medianBlur semantics (replicate border)
  invalidate_left: x < D -> 0xFF   (applied after the median)
"""
import numpy as np

PATH_NAMES = ("H", "TL", "T", "TR")


def rgb2gray(rgb):
    """OpenCV integer RGB->gray: (9798R + 19235G + 3735B + 16384) >> 15."""
    a = np.asarray(rgb).astype(np.int32)
    g = (9798 * a[..., 0] + 19235 * a[..., 1] + 3735 * a[..., 2] + 16384) >> 15
    assert g.dtype == np.int32
    return g.astype(np.uint8)


def census5(img):
    """24-bit census code per pixel, int64. Edge-replicate borders."""
    im = np.asarray(img).astype(np.int64)
    h, w = im.shape
    p = np.pad(im, 2, mode="edge")
    code = np.zeros((h, w), dtype=np.int64)
    bit = 23
    for dy in range(-2, 3):
        for dx in range(-2, 3):
            if dy == 0 and dx == 0:
                continue
            nb = p[2 + dy:2 + dy + h, 2 + dx:2 + dx + w]
            code |= (nb < im).astype(np.int64) << bit
            bit -= 1
    assert bit == -1
    return code


def census_r(img, R):
    """(2R+1)^2-1 bit census code per pixel (uint64), edge-replicate borders, raster order
    dy=-R..R, dx=-R..R skipping the centre, (dy,dx)=(-R,-R) is the MSB. census_r(img, 2) ==
    census5(img)."""
    im = np.asarray(img).astype(np.int64)
    h, w = im.shape
    p = np.pad(im, R, mode="edge")
    code = np.zeros((h, w), dtype=np.uint64)
    for dy in range(-R, R + 1):
        for dx in range(-R, R + 1):
            if dy == 0 and dx == 0:
                continue
            nb = p[R + dy:R + dy + h, R + dx:R + dx + w]
            code = (code << np.uint64(1)) | (nb < im).astype(np.uint64)
    return code


def cost_volume_r(cl, cr, D, R):
    """Cost for census radius R. R = 2: popcount (0..24). R = 3: popcount >> 1 (0..24), so
    every datapath width of the 5x5 design is unchanged. x < d: 24."""
    if R == 2:
        return cost_volume(cl.astype(np.int64), cr.astype(np.int64), D)
    assert R == 3
    h, w = cl.shape
    C = np.full((h, w, D), 24, dtype=np.int64)
    for d in range(D):
        if d < w:
            x = np.bitwise_xor(cl[:, d:], cr[:, :w - d])
            C[:, d:, d] = np.bitwise_count(x).astype(np.int64) >> 1
    return C


def cost_volume(cl, cr, D):
    """C[y,x,d] = popcount(cL[y,x] ^ cR[y,x-d]), 24 for x < d. int64 (H,W,D)."""
    h, w = cl.shape
    C = np.full((h, w, D), 24, dtype=np.int64)
    for d in range(D):
        if d < w:
            x = np.bitwise_xor(cl[:, d:], cr[:, :w - d])
            C[:, d:, d] = np.bitwise_count(x.astype(np.uint64)).astype(np.int64)
    return C


def _step(Cp, Lq, P1, P2):
    """One SGM recurrence step. Cp, Lq: (..., D) int64."""
    m = Lq.min(axis=-1, keepdims=True)
    big = np.int64(1 << 40)
    lo = np.concatenate([np.full_like(Lq[..., :1], big), Lq[..., :-1] + P1], axis=-1)  # L(q,d-1)+P1
    hi = np.concatenate([Lq[..., 1:] + P1, np.full_like(Lq[..., :1], big)], axis=-1)   # L(q,d+1)+P1
    t = np.minimum(np.minimum(Lq, lo), np.minimum(hi, m + P2))
    return Cp + t - m


def path_cost(C, P1, P2, path):
    """Aggregated cost along one path. C: (H,W,D) int64."""
    h, w, D = C.shape
    L = np.empty_like(C)
    if path == "H":
        L[:, 0, :] = C[:, 0, :]
        for x in range(1, w):
            L[:, x, :] = _step(C[:, x, :], L[:, x - 1, :], P1, P2)
        return L
    L[0] = C[0]
    for y in range(1, h):
        prev = L[y - 1]
        if path == "T":
            L[y] = _step(C[y], prev, P1, P2)
        elif path == "TL":           # q = (x-1, y-1); restart at x = 0
            L[y, 0] = C[y, 0]
            L[y, 1:] = _step(C[y, 1:], prev[:-1], P1, P2)
        elif path == "TR":           # q = (x+1, y-1); restart at x = W-1
            L[y, w - 1] = C[y, w - 1]
            L[y, :-1] = _step(C[y, :-1], prev[1:], P1, P2)
        else:
            raise ValueError(path)
    return L


def median3(d):
    """3x3 median with replicate border (== cv2.medianBlur(d, 3) for uint8)."""
    a = np.asarray(d).astype(np.int64)
    h, w = a.shape
    p = np.pad(a, 1, mode="edge")
    stack = np.stack([p[dy:dy + h, dx:dx + w] for dy in range(3) for dx in range(3)])
    return np.sort(stack, axis=0)[4]


def right_wta(S):
    """Right-view WTA by diagonal search: dR(xr) = argmin_{d: xr+d < W} S(xr+d, d), lowest d on ties."""
    h, w, D = S.shape
    big = np.int64(1 << 40)
    diag = np.full((h, w, D), big, dtype=np.int64)       # diag[y, xr, d] = S[y, xr+d, d]
    for d in range(D):
        if d < w:
            diag[:, :w - d, d] = S[:, d:, d]
    return np.argmin(diag, axis=-1).astype(np.int64)


def lr_uniq_mask(S, raw, lr_thr=None, uniq=0):
    """Invalid mask from the left-right check and the uniqueness ratio (both on the raw WTA)."""
    h, w, D = S.shape
    bad = np.zeros((h, w), dtype=bool)
    if lr_thr is not None:
        dR = right_wta(S)
        xs = np.arange(w)[None, :] - raw
        ok = xs >= 0
        xr = np.clip(xs, 0, w - 1)
        dr_at = np.take_along_axis(dR, xr, axis=1)
        bad |= (~ok) | (np.abs(raw - dr_at) > lr_thr)
    if uniq > 0:
        # OpenCV StereoSGBM rule: invalid if some d with |d - best| > 1 has S[d]*(100-U) < S_min*100
        d = np.arange(D)[None, None, :]
        far = np.abs(d - raw[..., None]) > 1
        s2 = np.where(far, S, np.int64(1 << 40)).min(axis=-1)
        s1 = np.take_along_axis(S, raw[..., None], axis=-1)[..., 0]
        bad |= (s2 * (100 - uniq)) < (s1 * 100)
    return bad


def subpix_q4(S, raw):
    """Parabola sub-pixel refinement in Q4: raw*16 + round_half_up(16*(a-b)/(2*(a+b-2c)))."""
    h, w, D = S.shape
    r = raw.astype(np.int64)
    inner = (r > 0) & (r < D - 1)
    rm = np.clip(r - 1, 0, D - 1)
    rp = np.clip(r + 1, 0, D - 1)
    a = np.take_along_axis(S, rm[..., None], axis=-1)[..., 0]
    b = np.take_along_axis(S, rp[..., None], axis=-1)[..., 0]
    c = np.take_along_axis(S, r[..., None], axis=-1)[..., 0]
    num = a - b
    den = 2 * (a + b - 2 * c)
    # round half up of 16*num/den  ==  floor((32*num + den) / (2*den)),  den > 0
    off = np.where(inner & (den > 0), np.floor_divide(32 * num + den, np.maximum(2 * den, 1)), 0)
    assert np.all(np.abs(off) <= 8)
    return r * 16 + off


def sgm(left, right, D=64, P1=4, P2=24, paths=4, median=False,
        invalidate_left=True, return_all=False, lr_thr=None, uniq=0, subpix=False, census_radius=2):
    """Full pipeline on two uint8 gray images. Returns uint8 disparity (0xFF = invalid).

    Stretch options (all off by default, so the MVP semantics are unchanged):
      lr_thr : left-right check threshold (None = off); right view by diagonal search on S
      uniq   : uniqueness ratio in percent (0 = off), OpenCV StereoSGBM rule
      subpix : Q4 parabola refinement; output is uint16 disparity*16, 0xFFFF = invalid,
               and the median (if enabled) runs on the Q4 values
    The LR/uniqueness mask is computed from the raw WTA result and applied after the median,
    before INVALIDATE_LEFT.
      census_radius : 2 = 5x5 (default), 3 = 7x7 with cost = popcount48 >> 1"""
    assert paths in (3, 4)
    assert 0 <= P2 <= 39, "6-bit L bound requires P2 <= 39"
    l8 = np.asarray(left)
    r8 = np.asarray(right)
    assert l8.dtype == np.uint8 and r8.dtype == np.uint8 and l8.shape == r8.shape
    if census_radius == 2:
        cl, cr = census5(l8), census5(r8)
        C = cost_volume(cl, cr, D)
    else:
        cl, cr = census_r(l8, census_radius), census_r(r8, census_radius)
        C = cost_volume_r(cl, cr, D, census_radius)
    names = PATH_NAMES if paths == 4 else PATH_NAMES[1:]
    Ls = {n: path_cost(C, P1, P2, n) for n in names}
    for n, L in Ls.items():
        assert L.min() >= 0 and L.max() <= 24 + P2 <= 63, (n, L.max())
    S = sum(Ls.values())
    assert S.max() <= 255
    disp = np.argmin(S, axis=-1).astype(np.int64)       # lowest d on ties
    raw = disp.copy()
    if subpix:
        disp = subpix_q4(S, raw)
    if median:
        disp = median3(disp)
    out = disp.copy()
    inv = 0xFFFF if subpix else 0xFF
    if lr_thr is not None or uniq > 0:
        out[lr_uniq_mask(S, raw, lr_thr, uniq)] = inv
    if invalidate_left:
        out[:, :min(D, out.shape[1])] = inv
    out = out.astype(np.uint16 if subpix else np.uint8)
    if return_all:
        smin = S.min(axis=-1, keepdims=True)
        ties = int(((S == smin).sum(axis=-1) > 1).sum())
        return dict(disp=out, raw=raw.astype(np.uint8), S=S, C=C, L=Ls,
                    cl=cl, cr=cr, ties=ties, maxS=int(S.max()),
                    maxL=int(max(L.max() for L in Ls.values())))
    return out


def load_motorcycle():
    """Middlebury 2014 Motorcycle (bundled in scikit-image), gray via the integer formula."""
    import skimage.data
    l, r, gt = skimage.data.stereo_motorcycle()
    return rgb2gray(l), rgb2gray(r), np.asarray(gt, dtype=np.float64), l, r
