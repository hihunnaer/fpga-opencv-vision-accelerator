"""G1 group: golden group.group_rectangles vs cv2.groupRectangles (rects, weights, order).

Cases: random synthetic rectangle clusters (incl. nested small-in-large clusters, outliers,
duplicates, big coordinates), the real raw window lists from g1_raw (as-is, shuffled and
random subsets), and edge cases; groupThreshold 0..5, eps 0.1..1.0.
"""
import json
import os
import time

import g1_common as G
from g1_common import cv2, np

from haarexact import group as Gr

CASES = None


def cv_group(rects, thr, eps):
    if len(rects) == 0:
        rl = []
    else:
        rl = [list(map(int, r)) for r in rects]
    out = cv2.groupRectangles(rl, int(thr), float(eps))
    r, w = out
    if len(r) == 0:
        return [], []
    return G.rects_list(r), [int(v) for v in np.asarray(w).ravel()]


def _synthetic(rng):
    rects = []
    big = rng.random() < 0.05
    ncl = int(rng.integers(1, 9))
    for _ in range(ncl):
        s = int(rng.integers(20, 200))
        if big:
            s = int(rng.integers(1000, 200000))
        cx = int(rng.integers(-50, 640)) if not big else int(rng.integers(-10 ** 6, 10 ** 6))
        cy = int(rng.integers(-50, 480)) if not big else int(rng.integers(-10 ** 6, 10 ** 6))
        n = int(rng.integers(1, 13))
        jit = max(1, int(s * rng.uniform(0.0, 0.35)))
        for _ in range(n):
            ss = max(1, s + int(rng.integers(-jit // 2, jit // 2 + 1)))
            rects.append((cx + int(rng.integers(-jit, jit + 1)), cy + int(rng.integers(-jit, jit + 1)), ss,
                          max(1, ss + int(rng.integers(-2, 3)))))
        if rng.random() < 0.3:      # nested smaller cluster inside
            k = int(rng.integers(1, 8))
            for _ in range(k):
                q = max(1, s // int(rng.integers(2, 5)))
                rects.append((cx + int(rng.integers(0, max(1, s - q))), cy + int(rng.integers(0, max(1, s - q))), q, q))
    for _ in range(int(rng.integers(0, 6))):   # outliers
        rects.append(tuple(int(v) for v in rng.integers(0, 600, 2)) + (int(rng.integers(5, 100)),) * 2)
    if rng.random() < 0.2 and rects:            # duplicates
        rects += [rects[int(rng.integers(len(rects)))]] * int(rng.integers(1, 5))
    perm = rng.permutation(len(rects))
    return [rects[i] for i in perm]


def _eps(rng):
    if rng.random() < 0.2:
        return float(rng.choice([0.1, 0.2, 0.25, 0.5, 0.75, 1.0]))
    return float(rng.uniform(0.1, 1.0))


def build_cases(raw_lists):
    rng = np.random.default_rng(424242)
    cases = []
    for i in range(2000):
        cases.append(('syn_%d' % i, _synthetic(rng), int(rng.integers(0, 6)), _eps(rng)))
    # edge cases
    cases.append(('empty_t3', [], 3, 0.2))
    cases.append(('empty_t0', [], 0, 0.2))
    cases.append(('single_t0', [(5, 5, 30, 30)], 0, 0.2))
    cases.append(('single_t1', [(5, 5, 30, 30)], 1, 0.2))
    cases.append(('two_t1', [(5, 5, 30, 30), (6, 5, 30, 30)], 1, 0.2))
    cases.append(('ident_x10', [(7, 9, 40, 41)] * 10, 3, 0.2))
    # real raw window lists
    for name, rl in raw_lists:
        if not rl:
            continue
        cases.append(('raw_default:' + name, rl, 3, 0.2))
        perm = rng.permutation(len(rl))
        cases.append(('raw_shuffled:' + name, [rl[i] for i in perm], int(rng.integers(0, 6)), _eps(rng)))
        k = int(rng.integers(1, len(rl) + 1))
        sub = sorted(rng.choice(len(rl), k, replace=False))
        cases.append(('raw_subset:' + name, [rl[i] for i in sub], int(rng.integers(0, 6)), _eps(rng)))
    return cases


NEG = ['avg by int division', 'avg in double', 'no inner-rect filter', 'n2 >= max(3,n1)', 'similar strict <']


def group_variant(rects, thr, eps, mode):
    """Deliberately wrong groupRectangles variants (negative controls)."""
    rects = [tuple(int(v) for v in r) for r in rects]
    if thr <= 0 or not rects:
        return rects, [1] * len(rects)
    if mode == 'similar strict <':
        n = len(rects)
        parent = list(range(n))

        def find(i):
            while parent[i] != i:
                i = parent[i]
            return i

        def sim(a, b):
            d = eps * (min(a[2], b[2]) + min(a[3], b[3])) * 0.5
            return (abs(a[0] - b[0]) < d and abs(a[1] - b[1]) < d and
                    abs(a[0] + a[2] - b[0] - b[2]) < d and abs(a[1] + a[3] - b[1] - b[3]) < d)
        for i in range(n):
            for j in range(i + 1, n):
                if sim(rects[i], rects[j]):
                    ri, rj = find(i), find(j)
                    if ri != rj:
                        parent[max(ri, rj)] = min(ri, rj)
        remap, labels = {}, []
        for i in range(n):
            labels.append(remap.setdefault(find(i), len(remap)))
        ncls = len(remap)
    else:
        labels, ncls = Gr.partition(rects, eps)
    sums = [[0] * 4 for _ in range(ncls)]
    cnt = [0] * ncls
    for r, l in zip(rects, labels):
        for k in range(4):
            sums[l][k] += r[k]
        cnt[l] += 1
    avg = []
    for c in range(ncls):
        if mode == 'avg by int division':
            avg.append(tuple(sums[c][k] // cnt[c] for k in range(4)))
        elif mode == 'avg in double':
            avg.append(tuple(int(np.rint(sums[c][k] / cnt[c])) for k in range(4)))
        else:
            s = np.float32(1.0) / np.float32(cnt[c])
            avg.append(tuple(int(np.rint(np.float32(sums[c][k]) * s)) for k in range(4)))
    out, w = [], []
    for i in range(ncls):
        r1, n1 = avg[i], cnt[i]
        if n1 <= thr:
            continue
        keep = True
        for j in range(ncls):
            n2 = cnt[j]
            if mode == 'no inner-rect filter' or j == i or n2 <= thr:
                continue
            r2 = avg[j]
            dx, dy = int(np.rint(r2[2] * eps)), int(np.rint(r2[3] * eps))
            big = (n2 >= max(3, n1)) if mode == 'n2 >= max(3,n1)' else (n2 > max(3, n1))
            if (r1[0] >= r2[0] - dx and r1[1] >= r2[1] - dy and r1[0] + r1[2] <= r2[0] + r2[2] + dx and
                    r1[1] + r1[3] <= r2[1] + r2[3] + dy and (big or n1 < 3)):
                keep = False
                break
        if keep:
            out.append(r1)
            w.append(n1)
    return out, w


def _work(i):
    name, rects, thr, eps = CASES[i]
    g = Gr.group_rectangles(rects, thr, eps)
    g = ([tuple(r) for r in g[0]], [int(v) for v in g[1]])
    o = cv_group(rects, thr, eps)
    neg = {}
    for m in NEG:
        v = group_variant(rects, thr, eps, m)
        neg[m] = not (v[0] == o[0] and v[1] == o[1])
    return dict(name=name, n=len(rects), thr=thr, eps=eps, equal=(g[0] == o[0] and g[1] == o[1]),
                nout=len(o[0]), neg=neg)


def load_raw_lists():
    import g1_raw
    out = []
    for wh in G.SIZES:
        p = g1_raw.raw_cache_path(wh)
        if not os.path.exists(p):
            raise SystemExit('missing %s: run g1_raw first' % p)
        d = json.load(open(p))
        out += [('%dx%d/%s' % (wh[0], wh[1], k), [tuple(r) for r in v]) for k, v in d.items()]
    return out


def run():
    global CASES
    t0 = time.time()
    CASES = build_cases(load_raw_lists())
    order = sorted(range(len(CASES)), key=lambda i: -len(CASES[i][1]))
    res_o = G.pool_map(_work, order, chunksize=8)
    res = [None] * len(CASES)
    for i, r in zip(order, res_o):
        res[i] = r
    mism = [r for r in res if not r['equal']]
    kinds = {}
    for r in res:
        k = r['name'].split(':')[0].split('_')[0]
        kinds[k] = kinds.get(k, 0) + 1
    neg = {'%s (cases differing)' % m: sum(r['neg'][m] for r in res) for m in NEG}
    r = G.result('g1_group', len(res), sum(r['n'] for r in res), len(mism), neg=neg, t0=t0,
                 notes='items = input rectangles; case kinds %s; output groups compared: %d' % (
                     kinds, sum(r['nout'] for r in res)),
                 extra=dict(bad=mism[:20], outputs=sum(r['nout'] for r in res)))
    G.save_json('g1_group.json', r)
    return r


if __name__ == '__main__':
    G.print_result(run())
