"""Pure-python cross-check of the golden transform/quant code against
independent implementations written from the H.264 spec formulas, so that the
golden model and the RTL cannot be wrong together.

Run: python3 -m pytest -q test_golden_crosscheck.py   (also run by the Makefile)
"""
import os
import random
import sys

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "golden")))
import h264_golden as G  # noqa: E402

RNG_SEED = 2024
N = 20000

# forward core transform matrix (Richardson / JM, H.264 encoder side)
CF = np.array([[1, 1, 1, 1], [2, 1, -1, -2], [1, -1, -1, 1], [1, -2, 2, -1]], dtype=np.int64)
HM = np.array([[1, 1, 1, 1], [1, 1, -1, -1], [1, -1, -1, 1], [1, -1, 1, -1]], dtype=np.int64)


# ---------------------------------------------------------------------------
# independent spec implementation of 8.5.12.2 (written from the e/f/g/h
# equations; d[i][j]: i = row (vertical), j = column (horizontal))
# ---------------------------------------------------------------------------
def spec_idct(dflat):
    d = [[dflat[4 * i + j] for j in range(4)] for i in range(4)]
    e = [[0] * 4 for _ in range(4)]
    f = [[0] * 4 for _ in range(4)]
    g = [[0] * 4 for _ in range(4)]
    h = [[0] * 4 for _ in range(4)]
    for i in range(4):                       # (8-338)..(8-345): each row
        e[i][0] = d[i][0] + d[i][2]
        e[i][1] = d[i][0] - d[i][2]
        e[i][2] = (d[i][1] >> 1) - d[i][3]
        e[i][3] = d[i][1] + (d[i][3] >> 1)
        f[i][0] = e[i][0] + e[i][3]
        f[i][1] = e[i][1] + e[i][2]
        f[i][2] = e[i][1] - e[i][2]
        f[i][3] = e[i][0] - e[i][3]
    for j in range(4):                       # (8-346)..(8-353): each column
        g[0][j] = f[0][j] + f[2][j]
        g[1][j] = f[0][j] - f[2][j]
        g[2][j] = (f[1][j] >> 1) - f[3][j]
        g[3][j] = f[1][j] + (f[3][j] >> 1)
        h[0][j] = g[0][j] + g[3][j]
        h[1][j] = g[1][j] + g[2][j]
        h[2][j] = g[1][j] - g[2][j]
        h[3][j] = g[0][j] - g[3][j]
    r = [(h[i][j] + 32) >> 6 for i in range(4) for j in range(4)]   # (8-354)
    return r, [f[i][j] for i in range(4) for j in range(4)]


# spec Table 8-15 (QPc as a function of qPI), typed independently
SPEC_QPC = {30: 29, 31: 30, 32: 31, 33: 32, 34: 32, 35: 33, 36: 34, 37: 34, 38: 35,
            39: 35, 40: 36, 41: 36, 42: 37, 43: 37, 44: 37, 45: 38, 46: 38, 47: 38,
            48: 39, 49: 39, 50: 39, 51: 39}
# spec normAdjust4x4 v(m, idx) columns: (even,even) / (odd,odd) / other
SPEC_V = [(10, 16, 13), (11, 18, 14), (13, 20, 16), (14, 23, 18), (16, 25, 20), (18, 29, 23)]
# JM / Richardson forward quant multipliers (quant_coef[m][0][0], [1][1], [0][1])
JM_MF = [(13107, 5243, 8066), (11916, 4660, 7490), (10082, 4194, 6554),
         (9362, 3647, 5825), (8192, 3355, 5243), (7282, 2893, 4559)]


def test_fwd4x4_matrix():
    rng = random.Random(RNG_SEED)
    vecs = [[255] * 16, [-255] * 16] + [[rng.randint(-255, 255) for _ in range(16)] for _ in range(N)]
    for x in vecs:
        X = np.array(x, dtype=np.int64).reshape(4, 4)
        ref = (CF @ X @ CF.T).reshape(16).tolist()
        assert G.fwd4x4(x) == ref, x


def test_hadamard_matrix():
    rng = random.Random(RNG_SEED + 1)
    for _ in range(N):
        x = [rng.randint(-32768, 32767) for _ in range(16)]
        X = np.array(x, dtype=np.int64).reshape(4, 4)
        assert G.hadamard4x4(x) == (HM @ X @ HM).reshape(16).tolist(), x


def test_idct_vs_spec():
    rng = random.Random(RNG_SEED + 2)
    vecs = [[32767] * 16, [-32768] * 16]
    for _ in range(N):
        m = rng.choice((3, 64, 2048, 32767))
        vecs.append([rng.randint(-m - 1, m) for _ in range(16)])
    for d in vecs:
        out, f = G.idct4x4(d)
        rout, rf = spec_idct(d)
        assert out == rout, d
        assert f == rf, d


def test_idct_is_not_transposed():
    """a pure horizontal frequency must produce a pattern varying along x only."""
    d = [0] * 16
    d[1] = 640                    # row 0, column 1 -> horizontal frequency 1
    out, _ = G.idct4x4(d)
    rows = [out[4 * i:4 * i + 4] for i in range(4)]
    assert all(r == rows[0] for r in rows) and len(set(rows[0])) > 1


def test_tables():
    assert [tuple(r) for r in G.V] == SPEC_V
    assert [tuple(r) for r in G.MF] == JM_MF
    for qp in range(64):
        q = min(qp, 51)
        assert G.chroma_qp(qp) == (q if q < 30 else SPEC_QPC[q]), qp
    for i in range(16):
        r, c = divmod(i, 4)
        exp = 0 if (r % 2 == 0 and c % 2 == 0) else (1 if (r % 2 == 1 and c % 2 == 1) else 2)
        assert G.POS_CLASS[i] == exp
    assert G.ZIGZAG4x4 == [0, 1, 4, 8, 5, 2, 3, 6, 9, 12, 13, 10, 7, 11, 14, 15]
    # quantiser / dequantiser consistency per class: MF*V ~= 2^17 * (1, 16/25, 4/5)
    # (forward post-scale a^2, b^2/4, ab/2 times inverse pre-scale a^2, b^2, ab with
    # a=1/2, b=sqrt(2/5) gives the class ratios 1 : 16/25 : 4/5 for every qp%6)
    for m in range(6):
        for k, ratio in enumerate((1.0, 16 / 25, 4 / 5)):
            prod = G.MF[m][k] * G.V[m][k]
            assert abs(prod / (2 ** 17 * ratio) - 1) < 2e-3, (m, k, prod)


def test_quant_vs_independent():
    """sign(w) * floor((|w|*MF + f) / 2^qbits), via divmod instead of shifts."""
    rng = random.Random(RNG_SEED + 3)
    for _ in range(N):
        w = rng.randint(-131072, 131071)
        qp = rng.randint(0, 51)
        mf = G.MF[qp % 6][rng.randint(0, 2)]
        qbits = 15 + qp // 6 + rng.randint(0, 1)
        f = (2 ** qbits) // 3 if rng.random() < 0.5 else 2 * ((2 ** (qbits - 1)) // 3)
        z = (abs(w) * mf + f) // (2 ** qbits)
        assert G.quant(w, mf, qbits, f) == (z if w >= 0 else -z)


def test_roundtrip_luma_low_qp():
    """fwd -> quant -> dequant -> idct reproduces the residual closely at low QP
    (validates MF/V consistency and transform scaling end to end, AC + DC paths)."""
    rng = random.Random(RNG_SEED + 4)
    for _ in range(300):
        qp = rng.randint(0, 6)
        res = [[rng.randint(-255, 255) for _ in range(16)] for _ in range(16)]   # 16 blocks
        W = [G.fwd4x4(r) for r in res]
        dcm = [W[b][0] for b in range(16)]              # block order == DC raster here
        hd = [v >> 1 for v in G.hadamard4x4(dcm)]
        qbits = 15 + qp // 6
        f = (1 << qbits) // 3
        dc_lev = [G.quant(v, G.MF[qp % 6][0], qbits + 1, 2 * f) for v in hd]
        fdc = G.hadamard4x4(dc_lev)
        ls0 = 16 * G.V[qp % 6][0]
        dcy = [(v * ls0 + (1 << (5 - qp // 6))) >> (6 - qp // 6) for v in fdc]
        for b in range(16):
            lev = G.quant_ac_block(W[b], qp, 1)
            d = G.dequant_ac(lev, qp)
            d[0] = dcy[b]
            out, _ = G.idct4x4(d)
            err = max(abs(o - x) for o, x in zip(out, res[b]))
            assert err <= 3 + qp, (qp, err)


def test_roundtrip_chroma_dc_low_qp():
    rng = random.Random(RNG_SEED + 5)
    for _ in range(500):
        qpc = rng.randint(0, 6)
        res = [[rng.randint(-255, 255) for _ in range(16)] for _ in range(4)]
        W = [G.fwd4x4(r) for r in res]
        d0, d1, d2, d3 = (W[b][0] for b in range(4))
        hdc = [d0 + d1 + d2 + d3, d0 - d1 + d2 - d3, d0 + d1 - d2 - d3, d0 - d1 - d2 + d3]
        qb = 15 + qpc // 6
        fc = (1 << qb) // 3
        c = [G.quant(v, G.MF[qpc % 6][0], qb + 1, 2 * fc) for v in hdc]
        fc2 = [c[0] + c[1] + c[2] + c[3], c[0] - c[1] + c[2] - c[3], c[0] + c[1] - c[2] - c[3],
               c[0] - c[1] - c[2] + c[3]]
        dcc = [((v * 16 * G.V[qpc % 6][0]) << (qpc // 6)) >> 5 for v in fc2]
        for b in range(4):
            d = G.dequant_ac(G.quant_ac_block(W[b], qpc, 1), qpc)
            d[0] = dcc[b]
            out, _ = G.idct4x4(d)
            assert max(abs(o - x) for o, x in zip(out, res[b])) <= 3 + qpc


def test_dc_formulas_vs_spec():
    """golden dcY / dcC expressions (copied by the RTL tests) vs the spec text of
    8.5.10 (luma DC, Intra16x16) and 8.5.11.2 (chroma DC, 4:2:0)."""
    rng = random.Random(RNG_SEED + 6)

    def level_scale(m):                  # LevelScale4x4(m, 0, 0) = weightScale(16) * normAdjust
        return 16 * SPEC_V[m][0]

    for _ in range(N):
        qp = rng.randint(0, 51)
        v = rng.randint(-40000, 40000)
        ls = level_scale(qp % 6)
        if qp >= 36:
            spec = (v * ls) << (qp // 6 - 6)
        else:
            spec = (v * ls + 2 ** (5 - qp // 6)) >> (6 - qp // 6)
        # golden expression as in encode_mb
        ls0 = 16 * G.V[qp % 6][0]
        gold = (v * ls0) << (qp // 6 - 6) if qp >= 36 else (v * ls0 + (1 << (5 - qp // 6))) >> (6 - qp // 6)
        assert gold == spec
        qpc = G.chroma_qp(qp)
        spec_c = ((v * level_scale(qpc % 6)) << (qpc // 6)) >> 5
        gold_c = ((v * 16 * G.V[qpc % 6][0]) << (qpc // 6)) >> 5
        assert gold_c == spec_c


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
