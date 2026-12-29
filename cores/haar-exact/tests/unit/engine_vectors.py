#!/usr/bin/env python3
"""Golden vectors for the haar_engine unit test (tests/unit/tb_engine.cpp).

Every vector is one 24x24 window that passes the variance gate:
  * real windows from the scikit-image astronaut / coffee photos (fit to 320x240, then an
    INTER_LINEAR_EXACT pyramid with factor 1.1), stratified by exit stage so that every
    stage 0..24 and full passes are represented;
  * random noise windows (uniform, blobs, Haar-like rectangles, 0/255 checkerboards);
  * flat-ish windows (low contrast, just above the variance gate).
Expected results use the golden model directly (detect.integral / detect.eval_stage,
detect.compute_vnf): value = float32(v*vnf), stump `<`, double stage sum, reject if
sum < float32 stage_thr_eff.  Each vector gets a random max_stages (mostly 25).

Output (text):
    N <count>
    W <id> <category> <max_stages> <vnf_hex> <s0_rej> <pass> <exit> <nf>
    I <625 integers: 25x25 integral image of the window, row-major, I[0][*]=I[*][0]=0>
usage: engine_vectors.py <out> [n_total] [seed]
"""
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
from haarexact import cascade as C, dataset as DS, detect as D, resize as R, hwmodel as HW  # noqa: E402

WIN = 24


def window_nf(ii, sq, xs, ys):
    nw = nh = WIN - 2
    s = D.rect_sum(ii, xs, ys, 1, 1, nw, nh)
    q = D.rect_sum(sq, xs, ys, 1, 1, nw, nh)
    return (nw * nh) * q - s * s


def run_cascade(casc, ii, xs, ys, vnf, max_stages):
    """Golden early-exit evaluation. max_stages: per-window array. Returns (s0rej, passed, exit)."""
    n = len(xs)
    ext = np.full(n, -1, np.int64)
    alive = np.arange(n)
    for st in range(casc.nstages):
        alive = alive[max_stages[alive] > st]
        if len(alive) == 0:
            break
        acc = D.eval_stage(casc, st, ii, xs[alive], ys[alive], vnf[alive])
        rej = acc < np.float64(casc.stage_thr_eff[st])
        ext[alive[rej]] = st
        alive = alive[~rej]
    passed = ext < 0
    ext[passed] = max_stages[passed]
    return ext == 0, passed, ext


def real_candidates(casc, rng):
    """All variance-passing windows of the photo pyramids, as patches with full exit stage."""
    P = DS.base_photos()
    patches, exits = [], []
    for name in ('astronaut', 'coffee'):
        img = DS.fit(P[name], 320, 240)
        w, h = 320, 240
        while w >= WIN and h >= WIN:
            p = img if (w, h) == (320, 240) else R.resize(img, w, h)
            ii, sq = D.integral(p)
            ys, xs = np.mgrid[0:h - WIN + 1, 0:w - WIN + 1]
            xs, ys = xs.ravel(), ys.ravel()
            ok, vnf = D.compute_vnf(window_nf(ii, sq, xs, ys), (WIN - 2) ** 2)
            xs, ys, vnf = xs[ok], ys[ok], vnf[ok]
            _, _, ext = run_cascade(casc, ii, xs, ys, vnf, np.full(len(xs), 25))
            for x, y, e in zip(xs, ys, ext):
                patches.append(p[y:y + WIN, x:x + WIN])
                exits.append(int(e))
            w, h = int(round(w / 1.1)), int(round(h / 1.1))
    # scikit-image lfw_subset faces (25x25): four 24x24 crops and a resize of each, so that
    # the deep stages and full passes are well represented
    lf = []
    for f in DS.lfw_faces():
        lf += [f[dy:dy + WIN, dx:dx + WIN] for dy in (0, 1) for dx in (0, 1)]
        lf.append(R.resize(f, WIN, WIN))
    strip = np.concatenate(lf, axis=1)
    ii, sq = D.integral(strip)
    xs = np.arange(len(lf)) * WIN
    ys = np.zeros(len(lf), np.int64)
    ok, vnf = D.compute_vnf(window_nf(ii, sq, xs, ys), (WIN - 2) ** 2)
    _, _, ext = run_cascade(casc, ii, xs[ok], ys[ok], vnf[ok], np.full(int(ok.sum()), 25))
    for p, e in zip([lf[i] for i in np.nonzero(ok)[0]], ext):
        patches.append(p)
        exits.append(int(e))
    return patches, np.array(exits)


def synthetic(rng, n_noise, n_flat):
    out = []
    for i in range(n_noise):
        k = i % 5
        if k == 0:
            a = rng.integers(0, 256, (WIN, WIN))
        elif k == 1:   # smooth blobs
            a = np.zeros((WIN, WIN))
            yy, xx = np.mgrid[0:WIN, 0:WIN]
            for _ in range(rng.integers(1, 6)):
                cx, cy, r = rng.uniform(0, WIN, 2).tolist() + [rng.uniform(2, 10)]
                a += rng.uniform(-150, 150) * np.exp(-((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * r * r))
            a = a - a.min() + rng.uniform(0, 60)
        elif k == 2:   # Haar-like rectangles (dark eyes band, bright cheeks, ...)
            a = np.full((WIN, WIN), rng.uniform(60, 200))
            for _ in range(rng.integers(2, 8)):
                x0, y0 = rng.integers(0, WIN - 2, 2)
                x1, y1 = x0 + rng.integers(2, WIN - x0 + 1), y0 + rng.integers(2, WIN - y0 + 1)
                a[y0:y1, x0:x1] += rng.uniform(-120, 120)
            a += rng.normal(0, 4, (WIN, WIN))
        elif k == 3:   # extreme contrast (nf near its maximum)
            a = ((np.add.outer(np.arange(WIN), np.arange(WIN)) // rng.integers(1, 4)) % 2) * 255
            if rng.random() < 0.5:
                a = 255 - a
        else:          # gaussian noise around a random mean
            a = rng.normal(rng.uniform(40, 220), rng.uniform(15, 80), (WIN, WIN))
        out.append(('noise', np.clip(np.rint(a), 0, 255).astype(np.uint8)))
    for i in range(n_flat):
        base = rng.uniform(30, 225)
        amp = rng.uniform(17.5, 30)     # uniform noise std = amp/sqrt(3): just above 10
        a = base + rng.uniform(-amp, amp, (WIN, WIN))
        if i % 2:
            a += np.linspace(-6, 6, WIN)[None, :] * rng.uniform(-1, 1)
        out.append(('flat', np.clip(np.rint(a), 0, 255).astype(np.uint8)))
    return out


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, 'build', 'unit', 'engine_vectors.txt')
    n_total = int(sys.argv[2]) if len(sys.argv) > 2 else 4000
    seed = int(sys.argv[3]) if len(sys.argv) > 3 else 1
    rng = np.random.default_rng(seed)
    casc = C.load(C.default_path())
    assert casc.nstages == 25 and casc.nstumps == 2913

    # ---- real windows, stratified by exit stage
    patches, exits = real_candidates(casc, rng)
    print('  real candidates: %d, full exit histogram %s' % (len(exits), np.bincount(exits, minlength=26).tolist()))
    n_real = n_total * 6 // 10
    quota = {0: n_real // 6, 25: n_real // 4}
    rest = (n_real - quota[0] - quota[25]) // 24
    sel = []
    for e in range(26):
        idx = np.nonzero(exits == e)[0]
        q = quota.get(e, rest)
        if len(idx):
            sel += rng.choice(idx, min(q, len(idx)), replace=False).tolist()
    cand = [('real', patches[i]) for i in sel]
    n_syn = n_total - len(cand)
    # synthetic: generate extra, keep only variance-passing ones
    syn = synthetic(rng, n_syn, n_syn)
    flat_keep = [s for s in syn if s[0] == 'flat']
    noise_keep = [s for s in syn if s[0] == 'noise']
    cand_syn = []
    for grp, want in ((noise_keep, n_syn * 6 // 10), (flat_keep, n_syn - n_syn * 6 // 10)):
        got = 0
        for c in grp:
            ii, sq = D.integral(c[1])
            nf = window_nf(ii, sq, np.array([0]), np.array([0]))
            ok, _ = D.compute_vnf(nf, (WIN - 2) ** 2)
            if ok[0] and got < want:
                cand_syn.append(c)
                got += 1
    cand += cand_syn
    order = rng.permutation(len(cand))
    cand = [cand[i] for i in order]
    n = len(cand)

    # ---- expected results, golden model on all windows side by side
    strip = np.concatenate([c[1] for c in cand], axis=1)
    ii, sq = D.integral(strip)
    xs = np.arange(n) * WIN
    ys = np.zeros(n, np.int64)
    nf = window_nf(ii, sq, xs, ys)
    ok, vnf = D.compute_vnf(nf, (WIN - 2) ** 2)
    assert ok.all()
    ms = np.where(rng.random(n) < 0.8, 25, rng.integers(1, 26, n))
    s0rej, passed, ext = run_cascade(casc, ii, xs, ys, vnf, ms)

    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    cnt = {}
    with open(out, 'w') as f:
        f.write('N %d\n' % n)
        for i, (cat, p) in enumerate(cand):
            vb = HW.f32bits(vnf[i])
            assert vb == HW.rsqrt_hw(int(nf[i])), "hwmodel rsqrt disagrees"
            f.write('W %d %s %d %08x %d %d %d %d\n' % (i, cat, ms[i], vb, int(s0rej[i]), int(passed[i]),
                                                     int(ext[i]), int(nf[i])))
            wi = ii[:, xs[i]:xs[i] + WIN + 1] - ii[:, xs[i]:xs[i] + 1]
            assert wi.shape == (WIN + 1, WIN + 1) and (wi[0] == 0).all() and (wi[:, 0] == 0).all()
            f.write('I ' + ' '.join(str(int(v)) for v in wi.ravel()) + '\n')
            k = (cat, 'pass' if passed[i] else 'rej')
            cnt[k] = cnt.get(k, 0) + 1
    hist = np.bincount(ext, minlength=26)
    print('engine vectors: %d windows -> %s' % (n, out))
    print('  by category/result: %s' % sorted(cnt.items()))
    print('  exit histogram: %s' % hist.tolist())
    print('  max_stages < 25: %d' % int((ms < 25).sum()))


if __name__ == '__main__':
    main()
