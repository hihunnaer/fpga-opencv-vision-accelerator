"""G1 grid: accept-all cascade probe of the scan grid.

The cascade has 1 stage with 1 stump (threshold 1e30, both leaves 1.0, stage threshold -1.0,
feature (0,0,24,24,1.0)), so detectMultiScale(img, sf, 0) returns every evaluated window that
passes the variance gate (stage 0 never rejects -> no skip).  The golden expectation is built
independently from scales.scale_table + resize + the integer variance rule + rect mapping +
clipping, and compared with OpenCV including order.

Negative controls (case counts that must be > 0): step rule with '>' instead of '>=',
no stripe y-limit, W'/H' via floor instead of cvRound.
"""
import math
import time

import g1_common as G
from g1_common import cv2, np

from haarexact import detect as Dt
from haarexact import resize as R
from haarexact import scales as S

NF_MIN = 23425600      # variance gate: nf > 4840^2  <=>  484 * vnf < 0.1


def table_variant(W, H, sf, mins=(0, 0), maxs=(0, 0), step_gt=False, no_stripe=False, floor_sz=False):
    """Re-derivation of scales.scale_table with switchable (wrong) rules for negative controls."""
    scs = S.scale_list(W, H, sf, mins, maxs)
    tab = []
    nstripes = None
    for sc in scs:
        if floor_sz:
            sw, sh = int(math.floor(np.float32(W) / sc)), int(math.floor(np.float32(H) / sc))
        else:
            sw, sh = S.cvround(np.float32(W) / sc), S.cvround(np.float32(H) / sc)
        step = 1 if ((sc > np.float32(2.0)) if step_gt else (sc >= np.float32(2.0))) else 2
        if nstripes is None:
            nstripes = max(-(-(sw - 23) // 32), 1)
        szh = sh - 23
        if szh <= 0 or sw - 23 <= 0:
            ylimit = 0
        elif no_stripe:
            ylimit = szh
        else:
            stripe = max((szh // step + nstripes - 1) // nstripes, 1) * step
            ylimit = min(nstripes * stripe, szh)
        tab.append(S.Scale(sc, S.cvround(np.float32(24) * sc), S.cvround(np.float32(24) * sc), sw, sh, step, ylimit))
    return tab


def expected_windows(img, tab, return_nf=False):
    """All grid windows passing the integer variance gate, mapped + clipped, in OpenCV order (Nx4 int)."""
    H, W = img.shape
    out = []
    nfs = []
    for s in tab:
        xs1 = np.arange(0, s.sw - 24 + 1, s.step)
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
        xs, ys = xs[ok], ys[ok]
        rx = np.rint(xs.astype(np.float32) * s.sc).astype(np.int64)
        ry = np.rint(ys.astype(np.float32) * s.sc).astype(np.int64)
        x1 = np.minimum(rx + s.win_w, W)
        y1 = np.minimum(ry + s.win_h, H)
        x0 = np.maximum(rx, 0)
        y0 = np.maximum(ry, 0)
        keep = (x1 > x0) & (y1 > y0)
        out.append(np.stack([x0, y0, x1 - x0, y1 - y0], 1)[keep])
        if return_nf:
            nfs.append(nf[ok][keep])
    e = np.concatenate(out) if out else np.zeros((0, 4), np.int64)
    if return_nf:
        return e, (np.concatenate(nfs) if nfs else np.zeros(0, np.int64))
    return e


def ocv_windows(img, sf, mins=(0, 0), maxs=(0, 0)):
    r = G.cc_accept_all().detectMultiScale(img, sf, 0, 0, mins, maxs)
    return np.asarray(r, np.int64).reshape(-1, 4) if len(r) else np.zeros((0, 4), np.int64)


def noisy_image(rng, W, H):
    """Smooth background + noise whose std varies spatially over ~0..25 (window std straddles 10)."""
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float64)
    base = 128 + 50 * np.sin(xx / max(W, 1) * rng.uniform(1, 6) + rng.uniform(0, 6)) * \
        np.cos(yy / max(H, 1) * rng.uniform(1, 6))
    g = rng.random((4, 4)).astype(np.float32)
    stdmap = cv2.resize(g, (W, H), interpolation=cv2.INTER_LINEAR).astype(np.float64) * rng.uniform(15, 30)
    img = base + rng.normal(0, 1, (H, W)) * stdmap
    return np.clip(np.rint(img), 0, 255).astype(np.uint8)


SIZES = [(24, 24), (25, 24), (24, 25), (23, 40), (40, 23), (24, 30), (31, 47), (64, 48), (97, 203),
         (161, 121), (321, 239), (320, 240), (640, 480), (499, 77)]
SFS = [1.01, 1.05, 1.1, 1.1000001, 1.2, 1.25, math.sqrt(2.0), 1.5, 2.0, 2.5, 3.0]
MM_SIZES = [(320, 240), (640, 480), (161, 121)]
MM_SFS = [1.05, 1.1, 1.2, 1.25, math.sqrt(2.0), 1.5, 2.0]
MM = [((30, 30), (0, 0)), ((0, 0), (100, 100)), ((40, 40), (120, 120)), ((1000, 1000), (0, 0)),
      ((0, 0), (20, 20)), ((60, 60), (50, 50)), ((27, 27), (27, 27))]

NEG = {'step >': dict(step_gt=True), 'no stripe limit': dict(no_stripe=True), "W' floor": dict(floor_sz=True)}


def cases():
    out = []
    for (W, H) in SIZES:
        for sf in SFS:
            out.append((W, H, sf, (0, 0), (0, 0)))
    for (W, H) in MM_SIZES:
        for sf in MM_SFS:
            for mins, maxs in MM:
                out.append((W, H, sf, mins, maxs))
    return out


def _work(i):
    W, H, sf, mins, maxs = CASES[i]
    rng = np.random.default_rng([99, i, W, H])
    img = noisy_image(rng, W, H)
    tab = S.scale_table(W, H, sf, mins, maxs)
    tv = table_variant(W, H, sf, mins, maxs)
    assert [(t.sc, t.sw, t.sh, t.step, t.ylimit, t.win_w) for t in tab] == \
           [(t.sc, t.sw, t.sh, t.step, t.ylimit, t.win_w) for t in tv]
    exp = expected_windows(img, tab)
    o = ocv_windows(img, sf, mins, maxs)
    eq = exp.shape == o.shape and np.array_equal(exp, o)
    neg = {}
    for k, kw in NEG.items():
        e2 = expected_windows(img, table_variant(W, H, sf, mins, maxs, **kw))
        neg[k] = not (e2.shape == o.shape and np.array_equal(e2, o))
    # how many grid positions were rejected by the variance gate (gate exercised?)
    npos = sum(len(range(0, t.sw - 23, t.step)) * len(range(0, t.ylimit, t.step)) for t in tab)
    return dict(W=W, H=H, sf=sf, mins=mins, maxs=maxs, equal=bool(eq), n_exp=len(exp), n_ocv=len(o),
                positions=npos, nscales=len(tab), neg=neg)


CASES = None


def run():
    global CASES
    t0 = time.time()
    G.accept_all_xml()
    CASES = cases()
    order = sorted(range(len(CASES)), key=lambda i: -(CASES[i][0] * CASES[i][1]) / math.log(CASES[i][2]))
    res_o = G.pool_map(_work, order)
    res = [None] * len(CASES)
    for i, r in zip(order, res_o):
        res[i] = r
    bad = [r for r in res if not r['equal']]
    neg = {k: sum(r['neg'][k] for r in res) for k in NEG}
    r = G.result('g1_grid', len(res), sum(r['n_ocv'] for r in res), len(bad), neg=neg, t0=t0,
                 notes='items = windows compared (accept-all cascade); %d grid positions, %d variance-rejected; '
                       'mismatches/neg = failing cases' % (
                           sum(r['positions'] for r in res), sum(r['positions'] - r['n_exp'] for r in res)),
                 extra=dict(bad=bad[:20], positions=sum(r['positions'] for r in res)))
    G.save_json('g1_grid.json', dict(summary=r, cases=res))
    return r


if __name__ == '__main__':
    G.print_result(run())
