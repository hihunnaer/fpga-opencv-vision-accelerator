"""G1 end-to-end: golden group.postprocess(raw rects, W, H) vs cc.detectMultiScale(img) (defaults).

Part 1: all 600 dataset images + stress frames, default parameters (raw rects from the
g1_raw cache when present, otherwise recomputed).
Part 2: a subset of images with other scaleFactors and minSize/maxSize combinations
(including combinations that leave no scale, so the closest-window fallback triggers),
comparing both the raw list (minNeighbors=0) and the grouped list (minNeighbors=3).
"""
import json
import math
import os
import time

import g1_common as G

from haarexact import detect as Dt
from haarexact import group as Gr
from haarexact import scales as S

ITEMS = None
RAW = None

SF_VARIANTS = [1.05, 1.2, 1.3, 1.5, 2.0, math.sqrt(2.0)]
SIZE_VARIANTS = [  # (minSize, maxSize) at scaleFactor 1.1
    ((30, 30), (0, 0)), ((48, 48), (0, 0)), ((80, 80), (0, 0)), ((60, 100), (0, 0)),
    ((0, 0), (100, 100)), ((0, 0), (150, 150)), ((0, 0), (40, 40)), ((0, 0), (25, 25)),
    ((30, 30), (120, 120)), ((50, 50), (50, 50)), ((26, 26), (26, 26)),
    # no scale survives -> fallback
    ((1000, 1000), (0, 0)), ((0, 0), (20, 20)), ((100, 100), (50, 50)), ((27, 27), (27, 27)),
    ((200, 30), (0, 0)), ((0, 0), (23, 1000)),
]
SUBSET_STEP = 10   # every 10th image of each size -> 30 + 30 images


def _postcmp(img, raw_rects, mn, sf=1.1, mins=(0, 0), maxs=(0, 0)):
    H, W = img.shape
    o = G.rects_list(G.cc_default().detectMultiScale(img, sf, mn, 0, mins, maxs))
    if mn == 0:
        g = Gr.clip_rects(raw_rects, W, H)
    else:
        g = Gr.postprocess(raw_rects, W, H, mn)
    return g == o, len(o)


def _work(i):
    kind, name, img, extra = ITEMS[i]
    H, W = img.shape
    if kind == 'default':
        rr = RAW.get('%dx%d/%s' % (W, H, name)) if RAW is not None else None
        src = 'cache'
        if rr is None:
            raw, tab = Dt.detect_raw(img, G.casc())
            rr = Dt.raw_to_rects(raw, tab)
            src = 'recomputed'
        rr = [tuple(r) for r in rr]
        eq, n = _postcmp(img, rr, 3)
        # negative controls: clip before grouping / no final clip / minNeighbors 2
        o = G.rects_list(G.cc_default().detectMultiScale(img))
        neg = {'clip before group': Gr.postprocess(Gr.clip_rects(rr, W, H), W, H) != o,
               'no final clip': Gr.group_rectangles(rr, 3, 0.2)[0] != o,
               'minNeighbors 2': Gr.postprocess(rr, W, H, 2) != o}
        return dict(kind=kind, name=name, equal=eq, n=n, src=src, comps=1, neg=neg)
    sf, mins, maxs = extra
    raw, tab = Dt.detect_raw(img, G.casc(), sf, mins, maxs)
    rr = Dt.raw_to_rects(raw, tab)
    e0, n0 = _postcmp(img, rr, 0, sf, mins, maxs)
    e3, n3 = _postcmp(img, rr, 3, sf, mins, maxs)
    fallback = len(S.scale_list(W, H, sf, mins, maxs)) == 1 and _no_scale_in_range(W, H, sf, mins, maxs)
    return dict(kind=kind, name=name, sf=sf, mins=mins, maxs=maxs, equal=e0 and e3, eq_raw=e0, eq_grp=e3,
                n=n0 + n3, comps=2, fallback=fallback, nscales=len(tab))


def _no_scale_in_range(W, H, sf, mins, maxs):
    tab = S.scale_list(W, H, sf, (0, 0), (0, 0))
    if maxs[0] == 0 or maxs[1] == 0:
        maxs = (W, H)
    for sc in tab:
        w = S.cvround(24 * sc)
        if mins[0] <= w <= maxs[0] and mins[1] <= w <= maxs[1]:
            return False
    return True


def run():
    global ITEMS, RAW
    t0 = time.time()
    import g1_raw
    RAW = {}
    for wh in G.SIZES:
        p = g1_raw.raw_cache_path(wh)
        if os.path.exists(p):
            # names repeat across sizes (photo_astronaut at 320x240 and 640x480): key by size too
            for n, rl in json.load(open(p)).items():
                RAW['%dx%d/%s' % (wh[0], wh[1], n)] = rl
    ITEMS = []
    ds = G.datasets()
    for wh in G.SIZES:
        for n, im in ds[wh]:
            ITEMS.append(('default', n, im, None))
    for n, im in G.stress_cases():
        ITEMS.append(('default', n, im, None))
    nvar_img = 0
    for wh in G.SIZES:
        for n, im in ds[wh][::SUBSET_STEP]:
            nvar_img += 1
            for sf in SF_VARIANTS:
                ITEMS.append(('sf', n, im, (sf, (0, 0), (0, 0))))
            for mins, maxs in SIZE_VARIANTS:
                ITEMS.append(('size', n, im, (1.1, mins, maxs)))
    # tiny frames with size variants too
    for n, im in G.stress_cases():
        if n.startswith('tiny_'):
            for sf in SF_VARIANTS:
                ITEMS.append(('sf', n, im, (sf, (0, 0), (0, 0))))
            for mins, maxs in SIZE_VARIANTS:
                ITEMS.append(('size', n, im, (1.1, mins, maxs)))
    cost = lambda i: (ITEMS[i][0] != 'default') * ITEMS[i][2].size * (2.5 if ITEMS[i][3] and ITEMS[i][3][0] == 1.05 else 1)
    order = sorted(range(len(ITEMS)), key=lambda i: -cost(i))
    res_o = G.pool_map(_work, order)
    res = [None] * len(ITEMS)
    for i, r in zip(order, res_o):
        res[i] = r
    d = [r for r in res if r['kind'] == 'default']
    v = [r for r in res if r['kind'] != 'default']
    bad = [r for r in res if not r['equal']]
    neg = {'%s (default cases differing)' % k: sum(x['neg'][k] for x in d) for k in d[0]['neg']}
    r = G.result('g1_e2e', len(res), sum(r['n'] for r in res), len(bad), neg=neg, t0=t0,
                 notes='%d default-parameter cases (raw from %s) + %d variant cases on %d images + tiny frames '
                       '(%d scaleFactor, %d min/max combos; %d cases use the no-scale fallback); '
                       'items = output rects compared' % (
                           len(d), 'g1_raw cache' if all(x['src'] == 'cache' for x in d) else 'cache/recomputed',
                           len(v), nvar_img, len(SF_VARIANTS), len(SIZE_VARIANTS),
                           sum(1 for x in v if x.get('fallback'))),
                 extra=dict(default_cases=len(d), default_mismatch=sum(not x['equal'] for x in d),
                            variant_cases=len(v), variant_mismatch=sum(not x['equal'] for x in v),
                            fallback_cases=sum(1 for x in v if x.get('fallback')),
                            faces_default=sum(x['n'] for x in d), bad=bad[:20]))
    G.save_json('g1_e2e.json', dict(summary=r, variants=v))
    return r


if __name__ == '__main__':
    G.print_result(run())
