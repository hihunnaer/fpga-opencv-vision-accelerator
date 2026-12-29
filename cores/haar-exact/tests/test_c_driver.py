"""Cross-check the C reference driver (driver/c) against the Python driver and OpenCV.

Compiles driver/c/{haar_driver,test_driver}.c with gcc into build/cdriver/test_driver and runs
  scale  : random (W, H, scaleFactor, minSize, maxSize) -> scale table + LINEAR_EXACT coefficient
           tables vs scales.scale_table / resize.axis_coefs
  decode : random record streams (and corrupted ones) vs haar_driver.decode_records
  group  : random rectangle clusters (random eps / threshold) vs cv2.groupRectangles and group.py
  real   : golden raw window lists of the 600 dataset images (build/cache, from g1_raw) grouped
           with thresholds 1..3 vs cv2.groupRectangles
  e2e    : (scale, x, y) raw lists from the exact model -> C map/group/clip vs
           haar_driver.detections and cv2.detectMultiScale(img, 1.1, minNeighbors)
Writes build/reports/cdriver.json; exits 1 on any mismatch.
"""
import json
import os
import random
import subprocess
import sys
import time

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, os.path.join(REPO, 'golden'))
sys.path.insert(0, os.path.join(REPO, 'driver'))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

import haar_driver as HD  # noqa: E402
from haarexact import approx as A  # noqa: E402
from haarexact import cascade as C  # noqa: E402
from haarexact import dataset as DS  # noqa: E402
from haarexact import group as G  # noqa: E402
from haarexact import hwmodel as HM  # noqa: E402
from haarexact import resize as R  # noqa: E402
from haarexact import scales as S  # noqa: E402

cv2.setNumThreads(1)
BUILD = os.path.join(REPO, 'build', 'cdriver')
REPORTS = os.path.join(REPO, 'build', 'reports')
EXE = os.path.join(BUILD, 'test_driver')
CFLAGS = ['-std=c11', '-O2', '-Wall', '-Wextra', '-Werror', '-ffp-contract=off']


def build():
    os.makedirs(BUILD, exist_ok=True)
    src = [os.path.join(REPO, 'driver', 'c', f) for f in ('haar_driver.c', 'test_driver.c')]
    cmd = ['gcc'] + CFLAGS + ['-I', os.path.join(REPO, 'driver', 'c'), '-o', EXE] + src + ['-lm']
    subprocess.run(cmd, check=True)
    return ' '.join(cmd)


def run_c(lines):
    p = subprocess.run([EXE], input='\n'.join(lines + ['Q']) + '\n', capture_output=True, text=True, check=True)
    out = p.stdout.strip('\n').split('\n')
    assert len(out) == len(lines), (len(out), len(lines))
    return out


# ------------------------------------------------------------------ expected values (Python)
def py_scale(W, H, sf, mn, mx):
    tab = S.scale_table(W, H, sf, mn, mx)
    v = [len(tab)]
    for s in tab:
        v += [HM.f32bits(s.sc), s.win_w, s.win_h, s.sw, s.sh, s.step, s.ylimit]
    for s in tab:
        for n, m in ((W, s.sw), (H, s.sh)):
            i0, _, c1 = R.axis_coefs(n, m)
            v += [x for pair in zip(i0.tolist(), c1.tolist()) for x in pair]
    return v


def cv_group(rects, thr, eps):
    if not rects:
        return []
    r, w = cv2.groupRectangles([list(x) for x in rects], thr, eps)
    r = [tuple(int(t) for t in row) for row in np.asarray(r).reshape(-1, 4)] if len(r) else []
    w = [int(t) for t in np.asarray(w).ravel()] if len(r) else []
    return [x + (y,) for x, y in zip(r, w)]


def parse_group(line):
    v = [int(t) for t in line.split()]
    return [tuple(v[1 + 5 * i:6 + 5 * i]) for i in range(v[0])]


def parse_rects(line):
    v = [int(t) for t in line.split()]
    return [tuple(v[1 + 4 * i:5 + 4 * i]) for i in range(v[0])]


def g_line(rects, thr, eps):
    return 'G %d %r %d %s' % (thr, eps, len(rects), ' '.join('%d %d %d %d' % r for r in rects))


class Tab:
    def __init__(self, W, H, sf=1.1):
        self.W, self.H = W, H
        self.table = S.scale_table(W, H, sf)


# ------------------------------------------------------------------ case generators
def scale_cases(rng, n):
    sfs = [1.05, 1.1, 1.2, 1.25, 1.3, 1 / 0.75, 1.5, 2.0]
    out = []
    fixed = [(320, 240), (640, 480), (1280, 720), (1920, 1080), (24, 24), (25, 24), (24, 25), (23, 40),
             (24, 30), (30, 24), (47, 47), (48, 48), (100, 30), (2000, 25)]
    for k in range(n):
        if k < len(fixed) * 4:
            W, H = fixed[k % len(fixed)]
            sf = [1.1, 1.2, 1.05, 1.3][k // len(fixed)]
        else:
            if rng.random() < 0.3:
                W, H = rng.randint(1, 80), rng.randint(1, 80)
            else:
                W, H = rng.randint(20, 1280), rng.randint(20, 1024)
            sf = rng.choice(sfs) if rng.random() < 0.5 else round(rng.uniform(1.02, 2.5), rng.randint(2, 6))
        mn = (0, 0)
        mx = (0, 0)
        r = rng.random()
        if r < 0.3:
            mn = (rng.randint(0, 200), rng.randint(0, 200))
        elif r < 0.5:
            mx = (rng.randint(1, 400), rng.randint(1, 400))
        elif r < 0.7:
            mn = (rng.randint(0, 300), rng.randint(0, 300))
            mx = (rng.randint(1, 300), rng.randint(1, 300))      # sometimes max < min -> fallback
        out.append((W, H, sf, mn, mx))
    return out


def decode_cases(rng, n):
    out = []
    for k in range(n):
        words, frames = [], []
        for _ in range(rng.randint(1, 4)):
            recs = [(rng.randint(0, 63), rng.randint(0, 4095), rng.randint(0, 4095))
                    for _ in range(rng.choice([0, 1, 3, rng.randint(0, 300)]))]
            frames.append(recs)
            words += [(s << 24) | (y << 12) | x | (rng.randint(0, 1) << 30) for (s, x, y) in recs]
            words.append((1 << 31) | len(recs) | (rng.randint(0, 127) << 24))
        bad = None
        if k % 10 == 9:
            if rng.random() < 0.5 and words:
                words = words[:-1]
                bad = 'missing trailer'
            else:
                words[-1] = (1 << 31) | ((words[-1] + 1) & 0xffffff)
                bad = 'count mismatch'
        out.append((words, bad))
    return out


def group_cases(rng, n):
    out = []
    for k in range(n):
        rects = []
        for _ in range(rng.randint(0, 8)):
            cx, cy = rng.randint(-40, 600), rng.randint(-40, 450)
            s = rng.randint(20, 200)
            for _ in range(rng.randint(1, 12)):
                d = max(1, s // rng.choice([4, 8, 16]))
                ss = s + rng.randint(-d, d)
                rects.append((cx + rng.randint(-d, d), cy + rng.randint(-d, d), ss, ss + rng.choice([0, 0, rng.randint(-d, d)])))
        rng.shuffle(rects)
        if rects and rng.random() < 0.2:                       # exact duplicates
            rects += [rects[rng.randrange(len(rects))] for _ in range(rng.randint(1, 5))]
        thr = rng.choice([0, 1, 2, 3, 3, 3, 4, 5])
        eps = rng.choice([0.2, 0.2, 0.2, 0.1, 0.3, 0.5, round(rng.uniform(0.05, 0.6), 3)])
        out.append((rects, thr, eps))
    return out


def main():
    t0 = time.time()
    rng = random.Random(20261209)
    cmd = build()
    res = {}
    lines, checks = [], []

    # ---- scale tables + coefficient tables
    for (W, H, sf, mn, mx) in scale_cases(rng, 1200):
        lines.append('S %d %d %r %d %d %d %d' % (W, H, sf, mn[0], mn[1], mx[0], mx[1]))
        checks.append(('scale', lambda o, a=(W, H, sf, mn, mx): [int(t) for t in o.split()] == py_scale(*a)))

    # ---- decode
    for words, bad in decode_cases(rng, 300):
        lines.append('D %d %s' % (len(words), ' '.join(str(w) for w in words)))

        def chk(o, words=words, bad=bad):
            try:
                exp = HD.decode_records(words)
            except AssertionError:
                exp = None
            if exp is None:                   # Python rejects the stream -> C must report an error
                return o.startswith('E')
            if o.startswith('E'):
                return False
            v = [int(t) for t in o.split()[1:]]
            got, p = [], 1
            for _ in range(v[0]):
                c = v[p]
                got.append([tuple(v[p + 1 + 3 * i:p + 4 + 3 * i]) for i in range(c)])
                p += 1 + 3 * c
            return got == exp
        checks.append(('decode', chk))

    # ---- synthetic grouping vs cv2 and group.py
    for rects, thr, eps in group_cases(rng, 1000):
        lines.append(g_line(rects, thr, eps))

        def chk(o, rects=rects, thr=thr, eps=eps):
            got = parse_group(o)
            pr, pw = G.group_rectangles(rects, thr, eps)
            py = [tuple(r) + (w,) for r, w in zip(pr, pw)]
            if thr <= 0:
                return got == py          # cv2 returns its input unchanged with no weights
            return got == cv_group(rects, thr, eps) == py
        checks.append(('group_synthetic', chk))

    # ---- real raw window lists (golden, unclipped) vs cv2.groupRectangles
    for wh in ((320, 240), (640, 480)):
        p = os.path.join(REPO, 'build', 'cache', 'g1_raw_rects_%dx%d_%s.json' % (wh[0], wh[1], DS._src_hash()))
        if not os.path.exists(p):
            print('note: %s missing (run make g1); real raw grouping cases skipped' % p)
            continue
        cache = json.load(open(p))
        for name in sorted(cache):
            rects = [tuple(r) for r in cache[name]]
            for thr in (1, 2, 3):
                lines.append(g_line(rects, thr, 0.2))
                checks.append(('group_real', lambda o, rects=rects, thr=thr: parse_group(o) == cv_group(rects, thr, 0.2)))

    # ---- end to end: exact raw (scale, x, y) -> C map/group/clip vs Python driver and cv2
    casc = C.load(C.default_path())
    prep = A.Prep(casc)
    cc = cv2.CascadeClassifier(C.default_path())
    for wh, nimg in (((320, 240), 40), ((640, 480), 16)):
        ds = DS.get_dataset(*wh)
        idx = list(range(0, 24)) + rng.sample(range(24, len(ds)), nimg - 24) if nimg > 24 else list(range(nimg))
        for i in idx:
            img = ds[i][1]
            raw, tab = A.detect_raw(img, prep, 'exact')
            cfg = Tab(*wh)
            for mn in (0, 1, 3, 5):
                lines.append('E %d %d %r %d %d %s' % (wh[0], wh[1], 1.1, mn, len(raw),
                                                    ' '.join('%d %d %d' % r for r in raw)))

                def chk(o, raw=raw, cfg=cfg, mn=mn, img=img):
                    got = parse_rects(o)
                    py = HD.detections(raw, cfg, mn)
                    ocv = [tuple(int(t) for t in r) for r in np.asarray(cc.detectMultiScale(img, 1.1, mn)).reshape(-1, 4)]
                    return got == py == ocv
                checks.append(('e2e', chk))

    t1 = time.time()
    outs = run_c(lines)
    t_c = time.time() - t1
    bad = []
    for (kind, chk), o, ln in zip(checks, outs, lines):
        r = res.setdefault(kind, dict(cases=0, mismatches=0))
        r['cases'] += 1
        if not chk(o):
            r['mismatches'] += 1
            if len(bad) < 10:
                bad.append(dict(kind=kind, input=ln[:300], c_output=o[:300]))
    total = sum(r['cases'] for r in res.values())
    mism = sum(r['mismatches'] for r in res.values())
    rep = dict(compiler=subprocess.run(['gcc', '--version'], capture_output=True, text=True).stdout.split('\n')[0],
               build=cmd, opencv=cv2.__version__, checks=res, total_cases=total, total_mismatches=mism,
               c_runtime_s=round(t_c, 2), runtime_s=round(time.time() - t0, 1), first_mismatches=bad)
    os.makedirs(REPORTS, exist_ok=True)
    p = os.path.join(REPORTS, 'cdriver.json')
    with open(p + '.part', 'w') as f:
        json.dump(rep, f, indent=1)
    os.replace(p + '.part', p)
    for k, r in res.items():
        print('%-16s cases %5d  mismatches %d' % (k, r['cases'], r['mismatches']))
    print('total cases %d, mismatches %d (%.1f s)' % (total, mism, time.time() - t0))
    for b in bad:
        print('MISMATCH', b)
    sys.exit(1 if mism else 0)


if __name__ == '__main__':
    main()
