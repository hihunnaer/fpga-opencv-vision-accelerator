#!/usr/bin/env python3
"""Vector generator for the ae_fp64mul / ae_i2d Verilator test.

Writes lines
  M a b y      (hex)  y = fp64.fmul(a, b)
  I w v d      (hex)  d = fp64.i2d(v), w = which ae_i2d instance (IW = 53, 46, 32)
and checks in Python that fp64.fmul == numpy float64 multiplication and
fp64.i2d == numpy float64(int) for every vector.
usage: gen_fp64.py OUT [N_RANDOM] [SEED]
"""
import os
import sys
import random
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "golden"))
from aexact import fp64  # noqa: E402

M52 = (1 << 52) - 1


def mk(e, m):
    return (e << 52) | (m & M52)


def rand_pair(rng):
    ea = rng.randint(1, 2046)
    lo = max(1, 1024 - ea + 1)          # e = ea+eb-1023 (+1) must stay in 1..2046
    hi = min(2046, 2045 + 1023 - ea)
    eb = rng.randint(lo, hi)
    return mk(ea, rng.getrandbits(52)), mk(eb, rng.getrandbits(52))


def ties(rng, cnt):
    """Products whose discarded part is exactly one half ulp (both normalisations)."""
    out = []
    while len(out) < cnt:
        ma = rng.getrandbits(52) | 1 | (1 << 52)
        sh = rng.choice((52, 53))
        mod = 1 << sh
        mb = ((1 << (sh - 1)) * pow(ma, -1, mod)) % mod
        if mb < (1 << 52):
            mb += 1 << 52          # still congruent mod 2^52; for sh=53 this breaks the tie
            if sh == 53:
                continue
        if not ((1 << 52) <= mb < (1 << 53)):
            continue
        p = ma * mb
        if (p >> 105) != (sh == 53):
            continue
        # also shift some low zero bits into a (still a tie after re-pairing? keep as is)
        ea = rng.randint(900, 1100)
        eb = rng.randint(900, 1100)
        a, b = mk(ea, ma), mk(eb, mb)
        out.append((a, b) if rng.random() < .5 else (b, a))
    return out


def carry(rng, cnt):
    """Round-up that carries into the next binade (q = 2^53-1 rounded up)."""
    out = []
    while len(out) < cnt:
        top = rng.random() < .5
        sh = 53 if top else 52
        L = ((1 << 53) - 1) * (1 << sh) + (1 << (sh - 1))       # >= -> rounds up (q odd)
        Hb = (1 << (105 if not top else 106))
        ma = rng.randint(1 << 52, (1 << 53) - 1)
        mb = -(-L // ma)
        if not ((1 << 52) <= mb < (1 << 53)) or ma * mb >= Hb:
            continue
        out.append((mk(1000, ma), mk(1030, mb)))
    return out


def main():
    out = sys.argv[1]
    nrand = int(sys.argv[2]) if len(sys.argv) > 2 else 1000000
    seed = int(sys.argv[3]) if len(sys.argv) > 3 else 1
    rng = random.Random(seed)
    pairs = []
    # application values: eps = n*rate, eps^2, eps^2*L, Eh*L, c*c, m*m
    rates = [0.03, 0.05, 0.01, 0.1, 0.02, 0.07, 0.3, 1.0 / 3, 0.123456789, 4.0, 1e-3]
    for r in rates:
        rb = fp64.f2b(r)
        for n in range(1, 5001):
            nb = fp64.i2d(n)
            e = fp64.fmul(nb, rb)
            pairs.append((nb, rb))
            pairs.append((e, e))
            E = fp64.fmul(e, e)
            for _ in range(2):
                L = rng.randint(1, 1 << 22)
                pairs.append((E, fp64.i2d(L)))
                pairs.append((fp64.half(E), fp64.i2d(L)))
            pairs.append((E, fp64.i2d(n * n)))
    for m in range(1, 4097):
        pairs.append((fp64.i2d(m), fp64.i2d(m)))
    # integer products up to 2^22 x 2^22 (exact) and around
    for _ in range(20000):
        x, y = rng.randint(1, 1 << 22), rng.randint(1, 1 << 22)
        pairs.append((fp64.i2d(x), fp64.i2d(y)))
    # zeros
    for _ in range(2000):
        a, b = rand_pair(rng)
        pairs.append((0, b))
        pairs.append((a, 0))
    pairs.append((0, 0))
    # special mantissas
    for ma in (0, 1, M52, M52 - 1, 1 << 51, (1 << 51) - 1, (1 << 51) + 1):
        for mb in (0, 1, M52, M52 - 1, 1 << 51, (1 << 51) - 1, (1 << 51) + 1):
            pairs.append((mk(1023, ma), mk(1023, mb)))
            pairs.append((mk(1, ma), mk(2045, mb)))
            pairs.append((mk(1022, ma), mk(1024, mb)))
    pairs += ties(rng, 50000)
    pairs += carry(rng, 50000)
    n_adv = len(pairs)
    for _ in range(nrand):
        pairs.append(rand_pair(rng))

    A = np.array([p[0] for p in pairs], dtype=np.uint64)
    B = np.array([p[1] for p in pairs], dtype=np.uint64)
    Y = (A.view(np.float64) * B.view(np.float64)).view(np.uint64)
    ys = [fp64.fmul(int(a), int(b)) for a, b in pairs]
    bad = sum(1 for y, yn in zip(ys, Y.tolist()) if y != yn)
    nt = nc = 0
    for a, b in pairs:
        if (a >> 52) == 0 or (b >> 52) == 0:
            continue
        pm = ((a & M52) | (1 << 52)) * ((b & M52) | (1 << 52))
        sh = 53 if pm >> 105 else 52
        if pm & ((1 << sh) - 1) == 1 << (sh - 1):
            nt += 1
        q = pm >> sh
        r = pm & ((1 << sh) - 1)
        if q == (1 << 53) - 1 and (r > (1 << (sh - 1)) or r == 1 << (sh - 1)):
            nc += 1
    print(f"gen_fp64: exact-tie products: {nt}, round-carry-to-next-binade: {nc}")
    print(f"gen_fp64: {len(pairs)} mul vectors ({n_adv} adversarial/application, {nrand} random), "
          f"fp64.fmul vs numpy mismatches: {bad}")

    ivec = []
    for w in (53, 46, 32):
        vals = set([0, 1, 2, 3, (1 << w) - 1, (1 << w) - 2])
        for k in range(w):
            vals |= {1 << k, (1 << k) - 1 if k else 0, (1 << k) + 1}
        vals = sorted(v for v in vals if 0 <= v < (1 << w))
        for _ in range(100000):
            k = rng.randint(1, w)
            vals.append(rng.getrandbits(k))
        for v in vals:
            ivec.append((w, v))
    V = np.array([v for _, v in ivec], dtype=np.uint64)
    D = V.astype(np.float64).view(np.uint64)
    ds = [fp64.i2d(v) for _, v in ivec]
    ibad = sum(1 for d, dn in zip(ds, D.tolist()) if d != dn)
    print(f"gen_fp64: {len(ivec)} i2d vectors, fp64.i2d vs numpy mismatches: {ibad}")

    # saturation vectors (product leaves the normal range): golden saturates; check that the
    # saturated value orders like the IEEE result against non-negative integers
    sat = []
    for _ in range(20000):
        ea = rng.randint(1, 2046)
        if rng.random() < .5:   # underflow side: e = ea+eb-1023(+1) <= 0 (+ boundary)
            eb = rng.randint(1, max(1, 1024 - ea))
        else:                   # overflow side: e >= 2047 (+ boundary)
            eb = rng.randint(min(2046, 2045 + 1023 - ea), 2046)
        sat.append((mk(ea, rng.getrandbits(52)), mk(eb, rng.getrandbits(52))))
    for ma in (0, M52):
        for mb in (0, M52):
            for ea, eb in ((1, 1), (1, 1022), (1, 1023), (512, 511), (512, 512), (2046, 2046), (1024, 2046), (1023, 2047 - 1023)):
                sat.append((mk(ea, ma), mk(eb, mb)))
    SA = np.array([p[0] for p in sat], dtype=np.uint64)
    SB = np.array([p[1] for p in sat], dtype=np.uint64)
    with np.errstate(over="ignore", under="ignore"):
        SY = (SA.view(np.float64) * SB.view(np.float64)).tolist()
    ys_sat = [fp64.fmul(int(a), int(b)) for a, b in sat]
    sbad = nsat = 0
    for (a, b), yg, yi in zip(sat, ys_sat, SY):
        if yi == 0.0:
            continue                     # IEEE rounds to 0: outside the documented exact range
        nsat += 1
        for m in (0, 1, 2, 1 << 40):
            if fp64.le_int(m, yg) != (m <= yi) or fp64.lt_int(m, yg) != (m < yi):
                sbad += 1
                break
    print(f"gen_fp64: {len(sat)} saturation vectors ({nsat} with IEEE result != 0), order mismatches vs IEEE: {sbad}")
    bad += sbad

    with open(out, "w") as f:
        for (a, b), y in zip(pairs, ys):
            f.write(f"M {a:016x} {b:016x} {y:016x}\n")
        for (a, b), y in zip(sat, ys_sat):
            f.write(f"S {a:016x} {b:016x} {y:016x}\n")
        for (w, v), d in zip(ivec, ds):
            f.write(f"I {w} {v:016x} {d:016x}\n")
    sys.exit(1 if (bad or ibad) else 0)


if __name__ == "__main__":
    main()
