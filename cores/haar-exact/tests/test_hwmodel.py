"""Cross-check the integer hardware formulations (golden/haarexact/hwmodel.py) against
float reference semantics (numpy float32 / double as OpenCV computes them)."""
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
from haarexact import cascade as C, hwmodel as M  # noqa: E402


def main():
    rng = np.random.default_rng(1)
    res = {}
    # 1) rsqrt: random + boundary + exception nf values
    nfs = list(rng.integers(23425601, 3808124101, 200000)) + list(M.VNF_EXCEPTIONS) + \
        [23425601, 23425604, 3808124100, 2 ** 25, 2 ** 26, 2 ** 30, 2 ** 31, 4 * 10 ** 8]
    bad = 0
    for nf in nfs:
        nf = int(nf)
        ref = M.f32bits(np.float32(1.0 / np.sqrt(np.float64(nf))))
        if M.rsqrt_hw(nf) != ref:
            bad += 1
    res['rsqrt'] = dict(n=len(nfs), mismatches=bad)
    # 2) float multiply + compare against numpy float32
    casc = C.load(C.default_path())
    thr_bits = [M.f32bits(t) for t in casc.thr]
    bad_mul = bad_cmp = 0
    n = 0
    for _ in range(300000):
        v = int(rng.integers(-440640, 440641)) if rng.random() < 0.5 else int(rng.integers(-2000, 2001))
        nf = int(rng.integers(23425601, 3808124101))
        vb = M.f32bits(np.float32(1.0 / np.sqrt(np.float64(nf))))
        ref = np.float32(v) * M.bits2f32(vb)
        hw = M.fmul_int_f32(v, vb)
        if hw != M.f32bits(ref) and not (v == 0 and float(ref) == 0.0):
            bad_mul += 1
        t = int(rng.integers(0, len(thr_bits)))
        if M.f32_lt(hw, thr_bits[t]) != bool(ref < casc.thr[t]):
            bad_cmp += 1
        n += 1
    # adversarial: values sitting exactly on / around thresholds
    for t in range(len(thr_bits)):
        thr = casc.thr[t]
        for nb in (np.nextafter(thr, np.float32(-1e9)), thr, np.nextafter(thr, np.float32(1e9))):
            for _ in range(3):
                nf = int(rng.integers(23425601, 3808124101))
                vb = M.f32bits(np.float32(1.0 / np.sqrt(np.float64(nf))))
                v = int(np.rint(float(nb) / float(M.bits2f32(vb))))
                for dv in (-1, 0, 1):
                    ref = np.float32(v + dv) * M.bits2f32(vb)
                    hw = M.fmul_int_f32(v + dv, vb)
                    if M.f32_lt(hw, thr_bits[t]) != bool(ref < thr):
                        bad_cmp += 1
                    n += 1
    res['fmul_cmp'] = dict(n=n, mul_mismatches=bad_mul, cmp_mismatches=bad_cmp)
    # 3) leaves / stage thresholds as fixed point
    bad = 0
    for arr in (casc.left, casc.right):
        for v in arr:
            if M.leaf_fixed(M.f32bits(v)) != int(np.float64(v) * 2.0 ** 38):
                bad += 1
    res['leaf_fixed'] = dict(n=2 * casc.nstumps, mismatches=bad)
    print(json.dumps(res, indent=1))
    os.makedirs(os.path.join(ROOT, 'build', 'reports'), exist_ok=True)
    json.dump(res, open(os.path.join(ROOT, 'build', 'reports', 'hwmodel.json'), 'w'), indent=1)
    assert all(v.get('mismatches', 0) == 0 and v.get('mul_mismatches', 0) == 0 and v.get('cmp_mismatches', 0) == 0
               for v in res.values())


if __name__ == '__main__':
    main()
