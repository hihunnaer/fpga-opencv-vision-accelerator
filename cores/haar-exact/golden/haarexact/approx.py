"""Approximate (non bit-exact) variants of the golden detector -- "why exact matters" evidence.

Each variant changes exactly ONE thing relative to the bit-exact model in detect.py and keeps
everything else (scale table, grid/stripe rule, stage-0 skip rule, stage order, double stage
sums, clipping, grouping) identical.  The approximations are the ones found in public FPGA
Viola-Jones implementations (docs/prior_art.md):

  exact     reference: identical to detect.detect_raw (asserted by tests/fixedpoint_baseline.py)
  q12_isqrt (a1) integer cascade: rect weights*4096, node thr trunc(thr*4096), leaves trunc(leaf*256),
            stage thr trunc(thr_eff*256); stump test  v*4096 < thr_q * isqrt(nf)  (exact integer sqrt)
  q16_val   (a2) 16-bit fixed feature value: rstd = rint(2^32/sqrt(nf)), val = sat16((v*rstd) >> 20)
            (Q3.12), test val < trunc(thr*4096); Q8 leaves / stage thresholds as in a1
  q8_leaves (a0, diagnostic) exact feature path; only leaves trunc(leaf*256) and stage thresholds
            trunc(thr_eff*256) (separates leaf quantisation from feature-path quantisation)
  q12_lut   (a3) as a1 but std from a 256-entry sqrt LUT over nf (risto97 sqrt_approx: step 2^23,
            lut[i] = int(sqrt(i*2^23)), 0 -> 1, index saturated at 255)
  gate_nfpos (b1) variance gate reduced to nf > 0 (no std >= 10 rejection)
  norm576   (b2) variance over the full 24x24 window (N=576) instead of OpenCV's 1-pixel inset 22x22
            (N=484), as in cornell-zhang/facedetect-fpga; gate rewritten for N=576
  no_norm   (b3) no variance normalisation: value = v / (484*SIGMA_REF) with a fixed SIGMA_REF
            (std gate kept)
  pyr_nn    (c1) nearest-neighbour pyramid with 16.16 ratios ((w<<16)/w' + 1), as in facedetect-fpga
  pyr_casc  (c2) cascaded pyramid: level k = INTER_LINEAR_EXACT resize of level k-1
  val_double (d) value = v * (1/sqrt(nf)) in double (no float32 rounding of vnf and of the product)
  le        (e) stump test value <= thr instead of value < thr
  thr_sqrt  (f) stump test v < thr * sqrt(nf) in double (mathematically equivalent, not bit-exact)

The evaluator is vectorised per stage (one gather per rectangle corner for all stumps of a stage)
and is therefore faster than detect.py; its 'exact' mode is checked against detect.py.
"""
import math

import numpy as np

from . import detect as D
from . import resize as R
from . import scales as S

VARIANTS = ['exact', 'q12_isqrt', 'q16_val', 'q12_lut', 'q8_leaves', 'gate_nfpos', 'norm576', 'no_norm',
            'pyr_nn', 'pyr_casc', 'val_double', 'le', 'thr_sqrt']

DESCR = {
    'exact': 'bit-exact reference (this model)',
    'q12_isqrt': '(a1) Q12 weights/thresholds, Q8 leaves, v*4096 < thr_q*isqrt(nf)',
    'q16_val': '(a2) 16-bit Q3.12 feature value via Q32 reciprocal std, Q8 leaves',
    'q12_lut': '(a3) as a1 with a 256-entry sqrt LUT (risto97 style)',
    'q8_leaves': '(a0, diagnostic) only leaves/stage thresholds trunc(x*256); feature path exact',
    'gate_nfpos': '(b1) variance gate nf > 0 only (no std >= 10 rejection)',
    'norm576': '(b2) variance over full 24x24 window (N=576) instead of inset 22x22 (N=484)',
    'no_norm': '(b3) no variance normalisation (fixed sigma_ref)',
    'pyr_nn': '(c1) nearest-neighbour pyramid, 16.16 ratios',
    'pyr_casc': '(c2) cascaded INTER_LINEAR_EXACT pyramid',
    'val_double': '(d) feature value in double instead of float32',
    'le': '(e) stump test <= instead of <',
    'thr_sqrt': '(f) v < thr*sqrt(nf) in double',
}

AREA = 484
NF_GATE = 23425600            # nf > 484^2 * 100  <=>  OpenCV gate (see hwmodel.NF_MIN_PASS)
SIGMA_REF = 30.0              # b3: nominal window sigma (= median sigma of gate-passing windows, 6 images @320x240)
LUT_STEP = (1 << 31) // 256
SQRT_LUT = np.array([max(int(math.sqrt(i * LUT_STEP)), 1) for i in range(256)], np.int64)
CHUNK = 1 << 21               # max windows*stumps per gather block


# ---------------------------------------------------------------- pyramids
def nn_resize(img, sw, sh):
    """Nearest neighbour with 16.16 ratios: src = (d * ((n<<16)//m + 1)) >> 16."""
    H, W = img.shape
    xr = (W << 16) // sw + 1
    yr = (H << 16) // sh + 1
    xi = np.minimum((np.arange(sw, dtype=np.int64) * xr) >> 16, W - 1)
    yi = np.minimum((np.arange(sh, dtype=np.int64) * yr) >> 16, H - 1)
    return img[yi[:, None], xi[None, :]].copy()


def pyramid(img, table, mode):
    out = []
    prev = img
    for sc in table:
        if mode == 'pyr_nn':
            p = nn_resize(img, sc.sw, sc.sh) if (sc.sw, sc.sh) != img.shape[::-1] else img.copy()
        elif mode == 'pyr_casc':
            p = R.resize(prev, sc.sw, sc.sh)
            prev = p
        else:
            p = R.resize(img, sc.sw, sc.sh)
        out.append(p)
    return out


# ---------------------------------------------------------------- per-cascade constants
class Prep:
    def __init__(self, casc):
        self.casc = casc
        w = casc.weights.astype(np.float64)
        assert np.all(w == np.round(w))
        self.w = w.astype(np.int64)                               # (N,3) integer weights
        self.thr = casc.thr                                       # float32
        self.thr_d = casc.thr.astype(np.float64)
        self.thr_q12 = np.trunc(casc.thr.astype(np.float64) * 4096).astype(np.int64)
        self.left_q8 = np.trunc(casc.left.astype(np.float64) * 256).astype(np.int64)
        self.right_q8 = np.trunc(casc.right.astype(np.float64) * 256).astype(np.int64)
        self.st_q8 = np.trunc(casc.stage_thr_eff.astype(np.float64) * 256).astype(np.int64)
        self.left_d = casc.left.astype(np.float64)
        self.right_d = casc.right.astype(np.float64)
        self.st_d = casc.stage_thr_eff.astype(np.float64)


def _corner_offsets(prep, a, n, W1):
    """For stumps a..a+n-1: flat ii offsets (4 corners x 3 rects) relative to the window origin."""
    r = prep.casc.rects[a:a + n].astype(np.int64)            # (n,3,4)
    x, y, w, h = r[..., 0], r[..., 1], r[..., 2], r[..., 3]
    p00 = y * W1 + x
    p01 = y * W1 + x + w
    p10 = (y + h) * W1 + x
    p11 = (y + h) * W1 + x + w
    return p00, p01, p10, p11                                 # each (n,3)


def _isqrt(nf):
    s = np.floor(np.sqrt(nf.astype(np.float64))).astype(np.int64)
    s = np.where(s * s > nf, s - 1, s)
    s = np.where((s + 1) * (s + 1) <= nf, s + 1, s)
    return s


class WinData:
    """Per-window normalisation data for a set of windows (subset by index)."""

    def __init__(self, **kw):
        self.__dict__.update(kw)

    def sub(self, idx):
        return WinData(**{k: (v[idx] if isinstance(v, np.ndarray) else v) for k, v in self.__dict__.items()})


QMODES = ('q12_isqrt', 'q16_val', 'q12_lut', 'q8_leaves')
# variants sharing the exact pyramid and the exact variance gate: evaluated jointly by
# detect_raw_multi (one gather per stage over the union of their alive windows)
SHARED = ('exact', 'q12_isqrt', 'q16_val', 'q12_lut', 'q8_leaves', 'no_norm', 'val_double', 'le', 'thr_sqrt')


def stage_v(prep, s, iif, base, W1):
    """Exact integer weighted feature sums v, shape (len(base), n_stumps_in_stage)."""
    casc = prep.casc
    a, n = int(casc.stage_start[s]), int(casc.stage_count[s])
    p00, p01, p10, p11 = _corner_offsets(prep, a, n, W1)
    wts = prep.w[a:a + n]
    b = base[:, None]
    v = np.zeros((len(base), n), np.int64)
    for k in range(3):
        if not np.any(wts[:, k]):
            continue
        rs = iif[b + p11[None, :, k]] - iif[b + p01[None, :, k]] - iif[b + p10[None, :, k]] + iif[b + p00[None, :, k]]
        v += wts[None, :, k] * rs
    return v


def stage_sums(prep, mode, s, iif, base, W1, wd):
    """Stage sum for windows with flat origins `base`.  Returns (acc, stage_threshold)."""
    n = int(prep.casc.stage_count[s])
    step = max(1, CHUNK // max(n, 1))
    accs = []
    thr = None
    for c0 in range(0, len(base), step):
        v = stage_v(prep, s, iif, base[c0:c0 + step], W1)
        acc, thr = stage_acc(prep, mode, s, v, wd.sub(slice(c0, c0 + step)))
        accs.append(acc)
    if not accs:
        return np.zeros(0), (prep.st_q8[s] if mode in QMODES else prep.st_d[s])
    return np.concatenate(accs), thr


def stage_acc(prep, mode, s, v, w):
    """Stage sums from feature sums v (nw, n) and per-window data w (length nw)."""
    casc = prep.casc
    a, n = int(casc.stage_start[s]), int(casc.stage_count[s])
    q = mode in QMODES
    if mode in ('exact', 'q8_leaves', 'gate_nfpos', 'norm576', 'no_norm', 'pyr_nn', 'pyr_casc'):
        lt = (v.astype(np.float32) * w.vnf[:, None]) < prep.thr[None, a:a + n]
    elif mode == 'le':
        lt = (v.astype(np.float32) * w.vnf[:, None]) <= prep.thr[None, a:a + n]
    elif mode == 'val_double':
        lt = v.astype(np.float64) * w.vnfd[:, None] < prep.thr_d[None, a:a + n]
    elif mode == 'thr_sqrt':
        lt = v.astype(np.float64) < prep.thr_d[None, a:a + n] * w.sqn[:, None]
    elif mode in ('q12_isqrt', 'q12_lut'):
        lt = v * 4096 < prep.thr_q12[None, a:a + n] * w.std[:, None]
    elif mode == 'q16_val':
        val = np.clip((v * w.rstd[:, None]) >> 20, -32768, 32767)
        lt = val < prep.thr_q12[None, a:a + n]
    else:
        raise ValueError(mode)
    if q:
        leaves = np.where(lt, prep.left_q8[None, a:a + n], prep.right_q8[None, a:a + n])
    else:
        leaves = np.where(lt, prep.left_d[None, a:a + n], prep.right_d[None, a:a + n])
    # leaves are multiples of 2^-38 and |sum| < 2^14, so every partial double sum is exact and
    # the summation order does not matter (same reason the hardware can use fixed point)
    acc = leaves.sum(axis=1)
    thr = prep.st_q8[s] if q else prep.st_d[s]
    return acc, thr


def norm_base(mode, ii, sq, xs, ys):
    """Variance gate (ok), nf and float32 vnf for all grid windows."""
    if mode == 'norm576':
        A = 576
        s = D.rect_sum(ii, xs, ys, 0, 0, 24, 24)
        q = D.rect_sum(sq, xs, ys, 0, 0, 24, 24)
    else:
        A = AREA
        s = D.rect_sum(ii, xs, ys, 1, 1, 22, 22)
        q = D.rect_sum(sq, xs, ys, 1, 1, 22, 22)
    nf = A * q - s * s
    ok, vnf = D.compute_vnf(nf, A)
    if mode == 'gate_nfpos':
        ok = nf > 0
    return ok, nf, vnf


def window_norm(mode, ii, sq, xs, ys):
    """Variance gate + normalisation data for all grid windows."""
    ok, nf, vnf = norm_base(mode, ii, sq, xs, ys)
    return ok, mode_wd(mode, nf, vnf)


def mode_wd(mode, nf, vnf):
    wd = WinData(nf=nf, vnf=vnf)
    if mode == 'no_norm':
        wd.vnf = np.full(len(nf), np.float32(1.0 / (AREA * SIGMA_REF)), np.float32)
    nfp = np.maximum(nf, 1)
    if mode == 'val_double':
        wd.vnfd = 1.0 / np.sqrt(nfp.astype(np.float64))
    if mode == 'thr_sqrt':
        wd.sqn = np.sqrt(nfp.astype(np.float64))
    if mode == 'q12_isqrt':
        wd.std = _isqrt(nfp)
    if mode == 'q12_lut':
        wd.std = SQRT_LUT[np.minimum(nfp >> 23, 255)]
    if mode == 'q16_val':
        wd.rstd = np.rint(4294967296.0 / np.sqrt(nfp.astype(np.float64))).astype(np.int64)
    return wd


def skip_eval(flag, nx):
    """Stage-0 skip rule of detect.detect_scale, vectorised over rows.
    flag = evaluated-candidate passed the gate and was rejected by stage 0 (computed for all
    positions).  Position c is evaluated iff the number L of consecutive flagged positions
    immediately before it is even (an evaluated flagged position skips the next one, and a
    skipped position never skips)."""
    f = flag.reshape(-1, nx)
    L = np.zeros(f.shape, np.int64)
    for c in range(1, nx):
        L[:, c] = (L[:, c - 1] + 1) * f[:, c - 1]
    return (L % 2 == 0).ravel()


def _grid(p, casc, scale):
    sh, sw = p.shape
    xs1 = np.arange(0, sw - casc.win_w + 1, scale.step)
    ys1 = np.arange(0, scale.ylimit, scale.step)
    if len(xs1) == 0 or len(ys1) == 0:
        return None
    YY, XX = np.meshgrid(ys1, xs1, indexing='ij')
    return XX.ravel(), YY.ravel(), len(xs1)


def detect_scale(p, prep, scale, mode):
    casc = prep.casc
    g = _grid(p, casc, scale)
    if g is None:
        return []
    xs, ys, nx = g
    ii, sq = D.integral(p)
    W1 = p.shape[1] + 1
    iif = ii.ravel()
    base = ys * W1 + xs
    ok, wd = window_norm(mode, ii, sq, xs, ys)
    idx = np.nonzero(ok)[0]
    acc, thr0 = stage_sums(prep, mode, 0, iif, base[idx], W1, wd.sub(idx))
    rej0 = np.zeros(len(xs), bool)
    rej0[idx] = acc < thr0
    ev = skip_eval(ok & rej0, nx)
    alive = np.nonzero(ev & ok & ~rej0)[0]
    for st in range(1, casc.nstages):
        if len(alive) == 0:
            break
        acc, thr = stage_sums(prep, mode, st, iif, base[alive], W1, wd.sub(alive))
        alive = alive[~(acc < thr)]
    alive = np.sort(alive)
    return [(int(xs[w]), int(ys[w])) for w in alive]


def detect_raw(img, prep, mode='exact', scaleFactor=1.1, table=None):
    """Raw window list (scale_index, x, y) in OpenCV order for variant `mode`."""
    H, W = img.shape
    casc = prep.casc
    if table is None:
        table = S.scale_table(W, H, scaleFactor, (0, 0), (0, 0), (casc.win_w, casc.win_h))
    pyr = pyramid(img, table, mode)
    out = []
    for si, (sc, p) in enumerate(zip(table, pyr)):
        for (x, y) in detect_scale(p, prep, sc, mode):
            out.append((si, x, y))
    return out, table


def detect_scale_multi(p, prep, scale, modes):
    """detect_scale for several SHARED modes at once (same gate, same pyramid)."""
    casc = prep.casc
    g = _grid(p, casc, scale)
    if g is None:
        return {m: [] for m in modes}
    xs, ys, nx = g
    ii, sq = D.integral(p)
    W1 = p.shape[1] + 1
    iif = ii.ravel()
    base = ys * W1 + xs
    ok, nf, vnf = norm_base('exact', ii, sq, xs, ys)
    wds = {m: mode_wd(m, nf, vnf) for m in modes}
    idx = np.nonzero(ok)[0]
    v0 = stage_v(prep, 0, iif, base[idx], W1)
    alive = {}
    for m in modes:
        acc, thr0 = stage_acc(prep, m, 0, v0, wds[m].sub(idx))
        rej0 = np.zeros(len(xs), bool)
        rej0[idx] = acc < thr0
        ev = skip_eval(ok & rej0, nx)
        alive[m] = np.nonzero(ev & ok & ~rej0)[0]
    for st in range(1, casc.nstages):
        live = [m for m in modes if len(alive[m])]
        if not live:
            break
        U = alive[live[0]]
        for m in live[1:]:
            U = np.union1d(U, alive[m])
        V = stage_v(prep, st, iif, base[U], W1)
        for m in live:
            pos = np.searchsorted(U, alive[m])
            acc, thr = stage_acc(prep, m, st, V[pos], wds[m].sub(alive[m]))
            alive[m] = alive[m][~(acc < thr)]
    return {m: [(int(xs[w]), int(ys[w])) for w in np.sort(alive[m])] for m in modes}


def detect_raw_multi(img, prep, modes, scaleFactor=1.1):
    """{mode: raw list} for several variants; SHARED modes are evaluated jointly."""
    H, W = img.shape
    casc = prep.casc
    table = S.scale_table(W, H, scaleFactor, (0, 0), (0, 0), (casc.win_w, casc.win_h))
    out = {}
    shared = [m for m in modes if m in SHARED]
    if shared:
        res = {m: [] for m in shared}
        for si, (sc, p) in enumerate(zip(table, pyramid(img, table, 'exact'))):
            for m, lst in detect_scale_multi(p, prep, sc, shared).items():
                res[m] += [(si, x, y) for (x, y) in lst]
        out.update(res)
    for m in modes:
        if m not in SHARED:
            out[m] = detect_raw(img, prep, m, scaleFactor, table)[0]
    return out, table
