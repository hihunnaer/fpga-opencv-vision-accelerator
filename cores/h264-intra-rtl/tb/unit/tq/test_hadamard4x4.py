"""h264_hadamard4x4 #(IW,OW) vs golden hadamard4x4 (exact, or low OW bits)."""
import random

import cocotb

from tqutil import G, Checker, SEED, pack, settle, to_s, unpack


@cocotb.test()
async def hadamard_vectors(dut):
    iw = len(dut.x) // 16
    ow = len(dut.y) // 16
    exact = ow >= iw + 4
    dut._log.info(f"IW={iw} OW={ow} ({'exact' if exact else 'low OW bits'})")
    rng = random.Random(SEED + iw * 100 + ow)
    lo, hi = -(1 << (iw - 1)), (1 << (iw - 1)) - 1
    ck = Checker(dut, f"hadamard{iw}_{ow}")
    vecs = [[lo] * 16, [hi] * 16, [0] * 16]
    hm = [[1, 1, 1, 1], [1, 1, -1, -1], [1, -1, -1, 1], [1, -1, 1, -1]]
    for u in range(4):                     # max-magnitude pattern per output
        for v in range(4):
            vecs.append([hi if hm[u][i >> 2] * hm[v][i & 3] > 0 else lo for i in range(16)])
            vecs.append([lo if hm[u][i >> 2] * hm[v][i & 3] > 0 else hi for i in range(16)])
    if iw <= 13:                           # luma DC forward use: |W00| <= 4080
        vecs += [[4080] * 16, [-4080] * 16]
        for u in range(4):
            for v in range(4):
                vecs.append([4080 if hm[u][i >> 2] * hm[v][i & 3] > 0 else -4080 for i in range(16)])
        for _ in range(10000):
            vecs.append([rng.randint(-4080, 4080) for _ in range(16)])
    else:                                  # level range used by the DC inverse
        for _ in range(5000):
            vecs.append([rng.randint(-2063, 2063) for _ in range(16)])
    for _ in range(20000):
        vecs.append([rng.randint(lo, hi) for _ in range(16)])
    for x in vecs:
        dut.x.value = pack(x, iw)
        await settle()
        got = unpack(dut.y.value.to_unsigned(), 16, ow)
        exp = G.hadamard4x4(x)
        if not exact:
            exp = [to_s(e, ow) for e in exp]
        ck.eq(got, exp, x)
    ck.report()
