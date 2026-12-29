"""Shared helpers for the G1 golden-vs-OpenCV verification suite."""
import json
import multiprocessing as mp
import os
import sys
import time

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, os.path.join(REPO, 'golden'))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from haarexact import cascade as C  # noqa: E402
from haarexact import dataset as DS  # noqa: E402

cv2.setNumThreads(1)

REPORTS = os.path.join(REPO, 'build', 'reports')
CACHE = os.path.join(REPO, 'build', 'cache')
WORK = os.path.join(REPO, 'build', 'g1')
for _d in (REPORTS, CACHE, WORK):
    os.makedirs(_d, exist_ok=True)

SIZES = [(320, 240), (640, 480)]
WORKERS = 4

_G = {}


def casc():
    if 'casc' not in _G:
        _G['casc'] = C.load(C.default_path())
    return _G['casc']


def cc_default():
    if 'cc' not in _G:
        _G['cc'] = cv2.CascadeClassifier(C.default_path())
        assert not _G['cc'].empty()
    return _G['cc']


def datasets():
    """{(w,h): [(name, img), ...]} -- 300 images per size (cached under build/data)."""
    if 'ds' not in _G:
        _G['ds'] = {wh: DS.get_dataset(*wh) for wh in SIZES}
    return _G['ds']


def stress_cases():
    """Stress patterns for both sizes; tiny frames only once."""
    out = []
    for i, (w, h) in enumerate(SIZES):
        for n, im in DS.stress_patterns(w, h):
            if n.startswith('tiny_') and i > 0:
                continue
            out.append(('%s@%dx%d' % (n, w, h) if not n.startswith('tiny_') else n, im))
    return out


def rects_list(r):
    """cv2 rect output (ndarray Nx4 or ()) -> list of int tuples."""
    if r is None or len(r) == 0:
        return []
    return [tuple(int(v) for v in row) for row in np.asarray(r).reshape(-1, 4)]


def _init_worker():
    cv2.setNumThreads(1)


def pool_map(fn, items, workers=WORKERS, chunksize=1):
    """Ordered parallel map (fork: workers inherit module globals such as loaded datasets)."""
    items = list(items)
    if workers <= 1 or len(items) <= 1:
        return [fn(x) for x in items]
    ctx = mp.get_context('fork')
    with ctx.Pool(workers, initializer=_init_worker) as p:
        return list(p.imap(fn, items, chunksize=chunksize))


def result(name, cases, items, mismatches, neg=None, notes='', extra=None, t0=None):
    r = dict(check=name, cases=int(cases), items=int(items), mismatches=int(mismatches),
             neg=neg or {}, notes=notes, runtime_s=round(time.time() - t0, 1) if t0 else None)
    if extra:
        r.update(extra)
    return r


def save_json(name, obj):
    p = os.path.join(REPORTS, name)
    tmp = p + '.part'
    with open(tmp, 'w') as f:
        json.dump(obj, f, indent=1, default=_jdefault)
    os.replace(tmp, p)
    return p


def _jdefault(o):
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.floating):
        return float(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    raise TypeError(type(o))


def print_result(r):
    print('[%s] cases=%d items=%d mismatches=%d neg=%s (%.1fs)' % (
        r['check'], r['cases'], r['items'], r['mismatches'], r['neg'], r['runtime_s'] or 0))
    sys.stdout.flush()


# ---- custom probe cascades ------------------------------------------------------
ACCEPT_ALL_FEATURE = [(0, 0, 24, 24, 1.0)]


def accept_all_xml():
    """1 stage, 1 stump thr 1e30 (always left), leaves 1/1, stage thr -1, feature (0,0,24,24,1)."""
    p = os.path.join(WORK, 'accept_all.xml')
    write_xml_atomic(p, 24, 24, [(-1.0, [(0, 1e30, 1.0, 1.0)])], [ACCEPT_ALL_FEATURE])
    return p


def write_xml_atomic(p, *a):
    tmp = '%s.%d.part' % (p, os.getpid())
    C.write_xml(tmp, *a)
    os.replace(tmp, p)


def cc_accept_all():
    if 'cc_aa' not in _G:
        _G['cc_aa'] = cv2.CascadeClassifier(accept_all_xml())
        assert not _G['cc_aa'].empty()
    return _G['cc_aa']
