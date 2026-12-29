"""G1 resize: golden resize.resize vs cv2.resize(INTER_LINEAR_EXACT) for every scale of the 1.1 table.

Negative controls (golden compared against oracles that must NOT match):
  INTER_LINEAR, INTER_AREA, INTER_NEAREST from the original, and cascaded LINEAR_EXACT
  (each pyramid level resized from the previous level instead of from the original).
"""
import time

import g1_common as G
from g1_common import cv2, np

from haarexact import resize as R
from haarexact import scales as S

NEG = {'INTER_LINEAR': cv2.INTER_LINEAR, 'INTER_AREA': cv2.INTER_AREA, 'INTER_NEAREST': cv2.INTER_NEAREST}


def _work(key):
    wh, idx = key
    name, img = G.datasets()[wh][idx]
    H, W = img.shape
    tab = S.scale_table(W, H, 1.1)
    out = dict(name=name, scales=len(tab), pixels=0, mism_px=0, mism_scales=0,
               neg_scales={k: 0 for k in list(NEG) + ['cascaded']})
    prev = img
    for s in tab:
        g = R.resize(img, s.sw, s.sh)
        o = cv2.resize(img, (s.sw, s.sh), interpolation=cv2.INTER_LINEAR_EXACT)
        assert o.shape == g.shape
        d = int((g != o).sum())
        out['pixels'] += g.size
        out['mism_px'] += d
        out['mism_scales'] += d > 0
        for k, interp in NEG.items():
            n = cv2.resize(img, (s.sw, s.sh), interpolation=interp)
            out['neg_scales'][k] += int(not np.array_equal(n, g))
        cas = cv2.resize(prev, (s.sw, s.sh), interpolation=cv2.INTER_LINEAR_EXACT)
        out['neg_scales']['cascaded'] += int(not np.array_equal(cas, g))
        prev = cas
    return out


def run():
    t0 = time.time()
    ds = G.datasets()
    keys = [(wh, i) for wh in G.SIZES for i in range(len(ds[wh]))]
    res = G.pool_map(_work, keys, chunksize=4)
    neg_img = {k: sum(r['neg_scales'][k] > 0 for r in res) for k in res[0]['neg_scales']}
    neg_sc = {k: sum(r['neg_scales'][k] for r in res) for k in res[0]['neg_scales']}
    nscales = sum(r['scales'] for r in res)
    r = G.result('g1_resize', len(res), sum(r['pixels'] for r in res), sum(r['mism_px'] for r in res),
                 neg={'%s (images differing)' % k: v for k, v in neg_img.items()}, t0=t0,
                 notes='items = output pixels over %d (image, scale) resizes; mismatching resizes: %d' % (
                     nscales, sum(r['mism_scales'] for r in res)),
                 extra=dict(resizes=nscales, neg_resizes_differing=neg_sc))
    G.save_json('g1_resize.json', dict(summary=r, per_image=res))
    return r


if __name__ == '__main__':
    G.print_result(run())
