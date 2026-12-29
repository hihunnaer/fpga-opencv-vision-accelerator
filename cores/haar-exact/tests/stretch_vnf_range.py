"""Stretch item 2 helper: where does OpenCV's vnf = (float)(1/sqrt((double)nf)) differ from the
correctly rounded float32 of nf^-1/2 (what the RTL's integer rsqrt computes before its patch table)?

The RTL patch table was derived for the 24x24 cascade range nf in [23425601, 3808124100]
(scripts/vnf_exhaustive.c).  A 20x20 cascade (normrect area 324, gate nf > 10497600, nf_max =
162^2*255^2 = 1706516100) also needs nf in [10497601, 23425600], which is below the rsqrt's
documented 2^24 lower bound for part of it.  This script scans every nf in [LO, HI] with numpy
(double reference), selects the nf whose double result lies within 8 double ulps of a float32
rounding midpoint, and decides those exactly with integer arithmetic.

  python tests/stretch_vnf_range.py [LO HI]     -> build/reports/stretch_vnf_range.json
"""
import json
import os
import sys
import time

import numpy as np

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
REPORTS = os.path.join(REPO, 'build', 'reports')
os.makedirs(REPORTS, exist_ok=True)


def exact_greater(m, nf):
    """True iff nf^-1/2 > m (m a double, exactly)."""
    p, q = float(m).as_integer_ratio()
    return p * p * nf < q * q


def scan(lo, hi, chunk=1 << 22):
    diffs, ncand = [], 0
    for a in range(lo, hi + 1, chunk):
        nf = np.arange(a, min(a + chunk, hi + 1), dtype=np.int64)
        x = 1.0 / np.sqrt(nf.astype(np.float64))
        f = x.astype(np.float32)
        up = np.nextafter(f, np.float32(np.inf))
        dn = np.nextafter(f, np.float32(0))
        mh = (f.astype(np.float64) + up.astype(np.float64)) * 0.5     # exact in double
        ml = (f.astype(np.float64) + dn.astype(np.float64)) * 0.5
        tol = 8 * np.spacing(x)
        cand = np.nonzero((np.abs(x - mh) <= tol) | (np.abs(x - ml) <= tol))[0]
        ncand += len(cand)
        for i in cand:
            n = int(nf[i])
            if exact_greater(mh[i], n):
                cr = up[i]
            elif not exact_greater(ml[i], n):
                cr = dn[i]
            else:
                cr = f[i]
            if cr != f[i]:
                diffs.append(dict(nf=n, opencv=float(f[i]), correctly_rounded=float(cr)))
    return diffs, ncand


def main():
    lo, hi = (int(sys.argv[1]), int(sys.argv[2])) if len(sys.argv) == 3 else (10497601, 3808124100)
    t0 = time.time()
    diffs, ncand = scan(lo, hi)
    r = dict(lo=lo, hi=hi, candidates_checked_exactly=ncand, differences=diffs,
             in_324_range=[d['nf'] for d in diffs if d['nf'] <= 1706516100],
             in_324_range_below_484_gate=[d['nf'] for d in diffs if d['nf'] <= 23425601],
             in_484_range=[d['nf'] for d in diffs if d['nf'] >= 23425601],
             runtime_s=round(time.time() - t0, 1))
    with open(os.path.join(REPORTS, 'stretch_vnf_range.json'), 'w') as f:
        json.dump(r, f, indent=1)
    print(json.dumps({k: v for k, v in r.items() if k != 'differences'}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
