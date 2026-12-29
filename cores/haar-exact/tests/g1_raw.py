"""G1 raw: golden detect_raw + raw_to_rects + clip_rects vs cc.detectMultiScale(img, 1.1, 0).

Exact list equality including order, for all 600 dataset images plus the stress patterns.
Also writes per-image detect.Stats to build/reports/g1_stats_<w>x<h>.json (input of the
hardware performance model) and caches the unclipped golden raw rect lists in
build/cache/g1_raw_rects_<w>x<h>.json for g1_group / g1_e2e.
"""
import json
import os
import time

import g1_common as G

from haarexact import dataset as DS
from haarexact import detect as Dt
from haarexact import group as Gr
from haarexact import scales as S

STRESS = None


def _stats_dict(st, tab):
    return dict(positions=st.positions, evaluated=st.evaluated, var_reject=st.var_reject,
                skipped=st.skipped, stage_enter=[int(v) for v in st.stage_enter], stumps=st.stumps,
                rects=st.rects, passed=st.passed, hw_queue=st.hw_queue, nscales=len(tab))


def _one(name, img):
    H, W = img.shape
    t = time.time()
    st = Dt.Stats()
    raw, tab = Dt.detect_raw(img, G.casc(), stats=st)
    rects = Dt.raw_to_rects(raw, tab)
    gold = Gr.clip_rects(rects, W, H)
    tg = time.time() - t
    ocv = G.rects_list(G.cc_default().detectMultiScale(img, 1.1, 0))
    fd = [1.0]                      # double (unrounded) accumulated scale factors, for negative controls
    while len(fd) < len(tab):
        fd.append(fd[-1] * 1.1)
    d = _stats_dict(st, tab)
    d.update(name=name, W=W, H=H, golden_s=round(tg, 3), n_raw=len(gold), equal=gold == ocv,
             n_ocv=len(ocv), first_diff=_first_diff(gold, ocv),
             neg_noclip=[tuple(r) for r in rects] != ocv,
             neg_map_double=Gr.clip_rects([(S.cvround(x * fd[si]), S.cvround(y * fd[si]),
                                            tab[si].win_w, tab[si].win_h) for (si, x, y) in raw], W, H) != ocv,
             neg_win_double=Gr.clip_rects([(r[0], r[1], S.cvround(24 * fd[si]), S.cvround(24 * fd[si]))
                                           for r, (si, x, y) in zip(rects, raw)], W, H) != ocv)
    return d, rects


def _first_diff(a, b):
    if a == b:
        return None
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return [i, list(x), list(y)]
    return [min(len(a), len(b)), len(a), len(b)]


def _work(key):
    if key[0] == 'stress':
        n, img = STRESS[key[1]]
    else:
        n, img = G.datasets()[key[0]][key[1]]
    return _one(n, img)


def raw_cache_path(wh):
    return os.path.join(G.CACHE, 'g1_raw_rects_%dx%d_%s.json' % (wh[0], wh[1], DS._src_hash()))


def run():
    global STRESS
    t0 = time.time()
    ds = G.datasets()
    STRESS = G.stress_cases()
    keys = [(wh, i) for wh in G.SIZES for i in range(len(ds[wh]))]
    keys += [('stress', i) for i in range(len(STRESS))]
    # largest first for load balance, then restore order
    order = sorted(range(len(keys)), key=lambda k: 0 if keys[k][0] == (640, 480) else 1)
    res_o = G.pool_map(_work, [keys[k] for k in order])
    res = [None] * len(keys)
    for k, r in zip(order, res_o):
        res[k] = r
    nd = 0
    for wh in G.SIZES:
        per = [res[k][0] for k in range(len(keys)) if keys[k][0] == wh]
        G.save_json('g1_stats_%dx%d.json' % wh, dict(
            description='per-image golden detect.Stats, haarcascade_frontalface_default, scaleFactor 1.1, '
                        'dataset.make_dataset(%d,%d)' % wh,
            cascade_sha256=G.casc().sha256, nstages=int(G.casc().nstages),
            stage_count=[int(v) for v in G.casc().stage_count], images=per))
        cache = {res[k][0]['name']: res[k][1] for k in range(len(keys)) if keys[k][0] == wh}
        tmp = raw_cache_path(wh) + '.part'
        with open(tmp, 'w') as f:
            json.dump(cache, f)
        os.replace(tmp, raw_cache_path(wh))
    stress = [res[k][0] for k in range(len(keys)) if keys[k][0] == 'stress']
    G.save_json('g1_stats_stress.json', dict(images=stress))
    nd = sum(1 for k in range(len(keys)) if keys[k][0] != 'stress')
    allr = [r[0] for r in res]
    mism = sum(not r['equal'] for r in allr)
    items = sum(max(r['n_raw'], r['n_ocv']) for r in allr)
    bad = [(r['name'], r['W'], r['H'], r['first_diff']) for r in allr if not r['equal']]
    neg = {'no clipping (images differing)': sum(r['neg_noclip'] for r in allr),
           'x,y * double factor (images differing)': sum(r['neg_map_double'] for r in allr),
           'win size 24 * double factor (images differing)': sum(r['neg_win_double'] for r in allr)}
    r = G.result('g1_raw', len(allr), items, mism, neg=neg, t0=t0,
                 notes='cases = %d dataset images + %d stress frames; items = raw windows; '
                       'mismatches = images whose ordered raw list differs' % (nd, len(stress)),
                 extra=dict(bad=bad[:20], windows_evaluated=sum(r['evaluated'] for r in allr),
                            stumps_evaluated=sum(r['stumps'] for r in allr)))
    G.save_json('g1_raw.json', r)
    return r


if __name__ == '__main__':
    G.print_result(run())
