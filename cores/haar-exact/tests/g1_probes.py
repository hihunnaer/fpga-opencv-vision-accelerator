"""G1 probes: designed-window probes that re-verify the numeric rules the hardware relies on.

a) variance gate: integer rule nf > 23425600 vs OpenCV on designed 24x24 windows with exact
   nf in 23425560..23425660 (accept-all cascade), plus a mosaic of the designed windows inside a
   larger flat image compared window-by-window.  Negative controls: std >= 10, nf > 0.
b) stump decision bits: stage 0 = always-pass stump, stage 1 = 48 real stumps with leaves
   (2^j, 0) and stage threshold -1, so every variance-passing window is reported by
   detectMultiScale3(..., outputRejectLevels=True) and its levelWeight is the sum of the 48
   decision bits.  All 2913 stumps (61 groups) are compared with the golden value-compare
   semantics on real images.  Negative controls: '<=' instead of '<', value in double,
   threshold scaled by sqrt(nf) instead of normalising the value.
c) vnf: float32(1/sqrt(double nf)) is confirmed by (b); controls: vnf computed in float32
   arithmetic, vnf left unrounded (double) before the float32 product rounding.
(A 1-stage cascade with outputRejectLevels would also report variance-rejected windows,
since their result -1 equals -nstages; hence the always-pass stage 0.)
"""
import os
import time

import g1_common as G
from g1_common import cv2, np

import g1_grid as GR
from haarexact import detect as Dt
from haarexact import resize as R
from haarexact import scales as S

NF_MIN = GR.NF_MIN
LO, HI = 23425560, 23425660


# ------------------------------------------------------------------ (a) variance gate
def nf_of(win):
    a = win[1:23, 1:23].astype(np.int64)
    return int(484 * (a * a).sum() - a.sum() ** 2)


def _residues(t):
    """S mod 3872 such that nf=t is reachable: 484 | t+S^2 and Q=(t+S^2)/484 == S (mod 2) (p^2 = p mod 2)."""
    return [s for s in range(3872) if (s * s + t) % 484 == 0 and ((s * s + t) // 484 - s) % 2 == 0]


def construct_window(t, rng):
    """A 24x24 uint8 window whose inner 22x22 has nf == t exactly (None if t is not achievable).

    Pick S with S^2 = -t (mod 484), Q = (t + S^2)/484; start from rounded gaussian pixels, fix the
    sum to S with +-1 steps, then fix the sum of squares with sum-preserving moves
    (a -> a+1, b -> b-1 changes Q by 2(a-b+1))."""
    res = _residues(t)
    if not res:
        return None
    r = res[int(rng.integers(len(res)))]
    S0 = 3872 * int(rng.integers(10, 21)) + r
    Q = (t + S0 * S0) // 484
    p = np.clip(np.rint(rng.normal(S0 / 484.0, 10.0, 484)), 1, 254).astype(np.int64)
    while p.sum() != S0:
        d = 1 if S0 > p.sum() else -1
        i = int(rng.integers(484))
        if 1 <= p[i] + d <= 254:
            p[i] += d
    for _ in range(100000):
        dq = Q - int((p * p).sum())
        if dq == 0:
            break
        h = dq // 2                      # move (a+1, b-1) changes Q by 2*(a - b + 1); want a - b + 1 -> h
        vals, cnt = np.unique(p, return_counts=True)
        D = vals[:, None] - vals[None, :]                  # a - b for value pairs
        valid = ((D != 0) | (cnt[:, None] >= 2)) & (vals[:, None] < 255) & (vals[None, :] > 0)
        step = D + 1
        if h > 0:
            valid &= (step >= 1) & (step <= h)            # no overshoot
            score = np.where(valid, step, -10 ** 9)
            k = np.argmax(score)
        else:
            valid &= (step <= -1) & (step >= h)
            score = np.where(valid, step, 10 ** 9)
            k = np.argmin(score)
        if not valid.ravel()[k]:
            return None
        ai, bi = np.unravel_index(k, D.shape)
        a_i = int(np.nonzero(p == vals[ai])[0][0])
        b_i = int([i for i in np.nonzero(p == vals[bi])[0] if i != a_i][0])
        p[a_i] += 1
        p[b_i] -= 1
    w = np.clip(np.rint(rng.normal(S0 / 484.0, 10.0, (24, 24))), 0, 255).astype(np.uint8)
    w[1:23, 1:23] = p.reshape(22, 22)
    if nf_of(w) != t:
        return None
    return w


def design_windows(lo=LO, hi=HI, seed=2026, per_value=3):
    """Return (list of (nf, 24x24 uint8), achievable set).  nf = 484*Q - S^2 needs S^2 = -nf (mod 484)
    and Q = S (mod 2)."""
    achievable = {t for t in range(lo, hi + 1) if _residues(t)}
    rng = np.random.default_rng(seed)
    out = []
    for t in sorted(achievable):
        k = 0
        for _ in range(50 * per_value):
            w = construct_window(t, rng)
            if w is not None:
                out.append((t, w))
                k += 1
                if k == per_value:
                    break
    return out, achievable


def probe_variance():
    t0 = time.time()
    designed, achievable = design_windows()
    wide, wide_ach = design_windows(NF_MIN - 4000, NF_MIN + 4000, seed=77, per_value=1)
    designed = designed + wide
    cc = G.cc_accept_all()
    mism = 0
    neg = {'std>=10': 0, 'nf>0': 0, 'float rule 484*vnf<0.1 (should be 0)': 0}
    nfs = [t for t, _ in designed]
    rows = []
    for t, w in designed:
        o = len(cc.detectMultiScale(w, 1.1, 0)) == 1
        g = t > NF_MIN
        mism += o != g
        neg['std>=10'] += int(o != bool(np.sqrt(float(t)) / 484.0 >= 10.0))
        neg['nf>0'] += o != (t > 0)
        okf, _ = Dt.compute_vnf(np.array([t], np.int64), 484)
        neg['float rule 484*vnf<0.1 (should be 0)'] += o != bool(okf[0])
        rows.append((t, int(o)))
    # mosaic: designed windows inside a larger flat image, compared window by window
    k = len(nfs)
    cols = 12
    nrow = -(-k // cols)
    Wm, Hm = cols * 48, nrow * 48
    mosaic = np.full((Hm, Wm), 128, np.uint8)
    for i, (t, w) in enumerate(designed):
        y, x = 48 * (i // cols), 48 * (i % cols)
        mosaic[y:y + 24, x:x + 24] = w
    exp = GR.expected_windows(mosaic, S.scale_table(Wm, Hm, 1.1))
    o = GR.ocv_windows(mosaic, 1.1)
    meq = exp.shape == o.shape and np.array_equal(exp, o)
    # designed windows at scale 1 inside the mosaic: pass/fail as predicted?
    s0 = set(map(tuple, o[(o[:, 2] == 24) & (o[:, 3] == 24)].tolist()))
    mos_mism = 0
    for i, t in enumerate(nfs):
        y, x = 48 * (i // cols), 48 * (i % cols)
        mos_mism += ((x, y, 24, 24) in s0) != (t > NF_MIN)
    r = G.result('g1_probe_variance', len(nfs) + 1, len(nfs) + len(o), mism + (not meq) + mos_mism, neg=neg, t0=t0,
                 notes='%d designed 24x24 windows with exact nf in [%d, %d] (%d distinct nf = all %d values '
                       'achievable in that range: S^2 = -nf mod 484 and Q = S mod 2; nf=%d present: %s; %d pass), '
                       'plus 1 window for each of the %d achievable nf in [%d, %d]; '
                       '+ mosaic %dx%d of all of them on flat 128: %d windows compared (equal: %s)' % (
                           len(nfs) - len(wide), LO, HI, len(set(nfs) & achievable), len(achievable), NF_MIN,
                           NF_MIN in nfs, sum(o for _, o in rows), len(wide), NF_MIN - 4000, NF_MIN + 4000,
                           Wm, Hm, len(o), meq),
                 extra=dict(nf_pass=rows, achievable_missing=sorted((achievable | wide_ach) - set(nfs))))
    return r


# ------------------------------------------------------------------ (b,c) stump decision bits
GROUP = 48
BITS_IMAGES = [((320, 240), 'photo_astronaut'), ((320, 240), 'photo_coffee'), ((320, 240), 'photo_camera'),
               ((320, 240), 'photo_chelsea'), ((320, 240), 'photo_rocket'), ((320, 240), 'lowc_face_std10.1'),
               ((320, 240), 'scene_000'), ((320, 240), 'scene_001'), ((320, 240), 'scene_002'),
               ((320, 240), 'noise_blurred_1'), ((640, 480), 'photo_astronaut')]
CHUNKS = 4
CONTROLS = ['<= instead of <', 'value in double', 'thr*sqrt(nf)', 'vnf float32 math', 'vnf unrounded (double)']


def group_xml(g):
    casc = G.casc()
    p = os.path.join(G.WORK, 'bits_g%02d.xml' % g)
    feats = [G.ACCEPT_ALL_FEATURE]
    wcs = []
    for j, i in enumerate(range(g * GROUP, min((g + 1) * GROUP, casc.nstumps))):
        feats.append([tuple(int(v) for v in casc.rects[i, k]) + (float(casc.weights[i, k]),)
                      for k in range(casc.nrects[i])])
        wcs.append((len(feats) - 1, float(casc.thr[i]), 2.0 ** j, 0.0))
    G.write_xml_atomic(p, 24, 24, [(-1.0, [(0, 1e30, 1.0, 1.0)]), (-1.0, wcs)], feats)
    return p


def ngroups():
    return -(-G.casc().nstumps // GROUP)


def _scale_data(img):
    H, W = img.shape
    out = []
    for s in S.scale_table(W, H, 1.1):
        xs1 = np.arange(0, s.sw - 23, s.step)
        ys1 = np.arange(0, s.ylimit, s.step)
        if len(xs1) == 0 or len(ys1) == 0:
            continue
        p = R.resize(img, s.sw, s.sh)
        ii, sq = Dt.integral(p)
        YY, XX = np.meshgrid(ys1, xs1, indexing='ij')
        xs, ys = XX.ravel(), YY.ravel()
        sm = Dt.rect_sum(ii, xs, ys, 1, 1, 22, 22)
        q = Dt.rect_sum(sq, xs, ys, 1, 1, 22, 22)
        nf = 484 * q - sm * sm
        ok = nf > NF_MIN
        okf, vnf = Dt.compute_vnf(nf, 484)
        assert np.array_equal(ok, okf)
        out.append((ii, xs[ok], ys[ok], nf[ok], vnf[ok]))
    return out


def _stump_bits(casc, i, sd):
    """Golden decision bit + control bits of stump i for all windows (concatenated over scales)."""
    vals, vd, nfs, vnfs = [], [], [], []
    for ii, xs, ys, nf, vnf in sd:
        v = np.zeros(len(xs), np.float32)
        for k in range(int(casc.nrects[i])):
            rx, ry, rw, rh = (int(t) for t in casc.rects[i, k])
            v = v + casc.weights[i, k] * Dt.rect_sum(ii, xs, ys, rx, ry, rw, rh).astype(np.float32)
        vals.append(v)
        nfs.append(nf)
        vnfs.append(vnf)
    v = np.concatenate(vals) if vals else np.zeros(0, np.float32)
    nf = np.concatenate(nfs) if nfs else np.zeros(0, np.int64)
    vnf = np.concatenate(vnfs) if vnfs else np.zeros(0, np.float32)
    thr = casc.thr[i]
    val = v * vnf
    vdbl = v.astype(np.float64)
    sqn = np.sqrt(nf.astype(np.float64))
    bits = val < thr
    ctrl = {
        '<= instead of <': val <= thr,
        'value in double': vdbl / sqn < np.float64(thr),
        'thr*sqrt(nf)': vdbl < np.float64(thr) * sqn,
        'vnf float32 math': v * (np.float32(1.0) / np.sqrt(nf.astype(np.float32))) < thr,
        'vnf unrounded (double)': (vdbl * (1.0 / sqn)).astype(np.float32) < thr,
    }
    return bits, ctrl


def _bits_work(key):
    (wh, name), chunk = key
    img = dict(G.datasets()[wh])[name]
    H, W = img.shape
    casc = G.casc()
    sd = _scale_data(img)
    exp = GR.expected_windows(img, S.scale_table(W, H, 1.1))
    ng = ngroups()
    gs = [g for g in range(ng) if g % CHUNKS == chunk]
    out = dict(image='%s@%dx%d' % (name, W, H), windows=len(exp), decisions=0, mism=0, rect_mism=0,
               neg={k: 0 for k in CONTROLS}, ones=0, stumps=0)
    for g in gs:
        cc = cv2.CascadeClassifier(os.path.join(G.WORK, 'bits_g%02d.xml' % g))
        objs, lev, lw = cc.detectMultiScale3(img, 1.1, 0, 0, (0, 0), (0, 0), True)
        o = np.asarray(objs, np.int64).reshape(-1, 4) if len(objs) else np.zeros((0, 4), np.int64)
        lw = np.asarray(lw, np.float64).ravel()
        if not (o.shape == exp.shape and np.array_equal(o, exp)):
            out['rect_mism'] += 1
            continue
        lwi = lw.astype(np.int64)
        assert np.all(lwi.astype(np.float64) == lw)
        for j, i in enumerate(range(g * GROUP, min((g + 1) * GROUP, casc.nstumps))):
            ob = ((lwi >> j) & 1).astype(bool)
            bits, ctrl = _stump_bits(casc, i, sd)
            out['decisions'] += len(ob)
            out['stumps'] += 1
            out['mism'] += int((ob != bits).sum())
            out['ones'] += int(ob.sum())
            for k in CONTROLS:
                out['neg'][k] += int((ob != ctrl[k]).sum())
    return out


def probe_bits():
    t0 = time.time()
    for g in range(ngroups()):
        group_xml(g)
    G.accept_all_xml()
    keys = [(im, c) for im in BITS_IMAGES for c in range(CHUNKS)]
    keys.sort(key=lambda k: -k[0][0][0])
    res = G.pool_map(_bits_work, keys)
    per = {}
    for r in res:
        p = per.setdefault(r['image'], dict(windows=r['windows'], decisions=0, mism=0, rect_mism=0, stumps=0, ones=0))
        for k in ('decisions', 'mism', 'rect_mism', 'stumps', 'ones'):
            p[k] += r[k]
    neg = {k: sum(r['neg'][k] for r in res) for k in CONTROLS}
    stumps_ok = all(p['stumps'] == G.casc().nstumps for p in per.values())
    rect_m = sum(r['rect_mism'] for r in res)
    r = G.result('g1_probe_stump_bits', len(per), sum(r['decisions'] for r in res),
                 sum(r['mism'] for r in res) + rect_m, neg=neg, t0=t0,
                 notes='items = stump decisions (windows x %d stumps, %d groups of %d) on %s; window lists of all '
                       '%d group cascades equal to golden (rect list mismatches: %d); all stumps covered: %s; '
                       'decision bits = 1: %d; mismatch 0 also confirms vnf = float32(1/sqrt(double nf))' % (
                           G.casc().nstumps, ngroups(), GROUP, ', '.join(per), ngroups(), rect_m, stumps_ok,
                           sum(p['ones'] for p in per.values())),
                 extra=dict(per_image=per))
    return r


def run():
    rv = probe_variance()
    rb = probe_bits()
    G.save_json('g1_probes.json', dict(variance=rv, stump_bits=rb))
    return [rv, rb]


if __name__ == '__main__':
    for _r in run():
        G.print_result(_r)
