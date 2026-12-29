"""Exhaustive checks of the arithmetic rewrites used inside h264_mb_core, against the
golden (spec) formulas, over every QP and the full input range the RTL registers can hold.
  chroma DC : ((f*16*V0) << q6) >> 5  ==  bits[16:1] of (f * K0) mod 2^18,  K0 = V0 << q6
  AC dequant: ((c*V[cls]) << q6) mod 2^16  ==  (c * K[cls]) mod 2^16,      K  = V[cls] << q6
  plane     : clip((a + b*(x-7) + c*(y-7) + 16) >> 5) == clip((CT[y] + BT[x]) >> 5) with the
              incremental tables built in S_PTAB (luma and chroma variants)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', 'golden'))
import h264_golden as G  # noqa: E402


def to_s(v, w):
    v &= (1 << w) - 1
    return v - (1 << w) if v >> (w - 1) else v


def test_chroma_dc_k():
    n = 0
    for qpc in range(52):
        k0 = (G.V[qpc % 6][0] << (qpc // 6)) & 0xFFFF
        for f in range(-131072, 131072):             # every 18-bit value
            gold = ((f * 16 * G.V[qpc % 6][0]) << (qpc // 6)) >> 5
            pr = (f * k0) & 0x3FFFF
            assert to_s(pr >> 1, 16) == to_s(gold, 16), (qpc, f)
            n += 1
    assert n == 52 * 262144


def test_ac_dequant_k():
    for qp in range(52):
        for cls in range(3):
            k = (G.V[qp % 6][cls] << (qp // 6)) & 0xFFFF
            for c in range(-4096, 4096):
                gold = (c * G.V[qp % 6][cls]) << (qp // 6)
                assert to_s(c * k, 16) == to_s(gold, 16), (qp, cls, c)


def plane_tables(a, b, c, n, ctr):
    bt, ct = [], []
    nb, nc = -ctr * b, a + 16 - ctr * c
    for i in range(n):
        if i:
            nb, nc = nb + b, nc + c
        bt.append(nb); ct.append(nc)
    return bt, ct


def test_plane_tables():
    import random
    rng = random.Random(1)
    for _ in range(3000):
        for n, ctr, amax, bmax in ((16, 7, 8160, 717), (8, 3, 8160, 1355)):
            a = rng.randint(0, amax); b = rng.randint(-bmax, bmax); c = rng.randint(-bmax, bmax)
            bt, ct = plane_tables(a, b, c, n, ctr)
            for y in range(n):
                for x in range(n):
                    gold = G.clip255((a + b * (x - ctr) + c * (y - ctr) + 16) >> 5)
                    assert G.clip255((ct[y] + bt[x]) >> 5) == gold
