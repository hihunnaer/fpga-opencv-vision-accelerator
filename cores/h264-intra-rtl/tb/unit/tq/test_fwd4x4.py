"""h264_fwd4x4 vs golden fwd4x4."""
import random

import cocotb

from tqutil import G, Checker, SEED, pack, settle, unpack

CF = [[1, 1, 1, 1], [2, 1, -1, -2], [1, -1, -1, 1], [1, -2, 2, -1]]


def edge_vectors():
    v = []
    for val in (255, -255, 256 - 512, 0, 1, -1):          # incl. -256 (9-bit min)
        v.append([val] * 16)
    for p in (255, -255):
        v.append([p if ((i >> 2) + (i & 3)) % 2 == 0 else -p for i in range(16)])   # checkerboard
        v.append([p if (i & 3) % 2 == 0 else -p for i in range(16)])                # column stripes
        v.append([p if (i >> 2) % 2 == 0 else -p for i in range(16)])               # row stripes
    # max |W| per coefficient: residual = +-255 * sign(Cf[u][r] * Cf[v][c])
    for u in range(4):
        for w in range(4):
            for s in (255, -255, -256):
                v.append([s if CF[u][i >> 2] * CF[w][i & 3] > 0 else -s if s != -256 else 255
                          for i in range(16)])
    # single-impulse residuals
    for i in range(16):
        for s in (255, -255, -256):
            x = [0] * 16
            x[i] = s
            v.append(x)
    return v


@cocotb.test()
async def fwd4x4_vectors(dut):
    rng = random.Random(SEED)
    ck = Checker(dut, "fwd4x4")
    vecs = edge_vectors()
    for _ in range(20000):
        vecs.append([rng.randint(-255, 255) for _ in range(16)])
    for _ in range(5000):                                   # full 9-bit range
        vecs.append([rng.randint(-256, 255) for _ in range(16)])
    for _ in range(2000):                                   # small residuals
        vecs.append([rng.randint(-3, 3) for _ in range(16)])
    maxw = 0
    for x in vecs:
        dut.res.value = pack(x, 9)
        await settle()
        got = unpack(dut.coef.value.to_unsigned(), 16, 16)
        exp = G.fwd4x4(x)
        maxw = max(maxw, max(abs(e) for e in exp))
        ck.eq(got, exp, x)
    assert maxw >= 9180, maxw
    ck.report()
