"""h264_chroma_dc_dequant vs golden encode_mb chroma-DC reconstruction (fc2 / dcC).

fc2 = [c0+c1+c2+c3, c0-c1+c2-c3, c0+c1-c2-c3, c0-c1-c2+c3]
dcC = ((fc2 * 16 * V[qpc%6][0]) << (qpc//6)) >> 5;  RTL = exact low 16 bits.
"""
import itertools
import random

import cocotb

from tqutil import G, Checker, SEED, pack, settle, to_s, unpack


def golden(c, qpc):
    fc2 = [c[0] + c[1] + c[2] + c[3], c[0] - c[1] + c[2] - c[3],
           c[0] + c[1] - c[2] - c[3], c[0] - c[1] - c[2] + c[3]]
    return [((v * 16 * G.V[qpc % 6][0]) << (qpc // 6)) >> 5 for v in fc2]


@cocotb.test()
async def chroma_dc_vectors(dut):
    rng = random.Random(SEED)
    ck = Checker(dut, "chroma_dc_dequant")
    vecs = []
    corner = [0, 1, -1, 2063, -2063, 32767, -32768]
    for qpc in range(64):
        for c in itertools.product((0, 1, -1, 32767, -32768), repeat=4):   # 625 per qp
            vecs.append((list(c), qpc))
        for _ in range(30):
            vecs.append(([rng.choice(corner + [rng.randint(-3, 3), rng.randint(-2063, 2063)])
                          for _ in range(4)], qpc))
    for _ in range(20000):
        r = rng.choice((3, 2063, 32767))
        vecs.append(([rng.randint(-r - 1 if r == 32767 else -r, r) for _ in range(4)], rng.randint(0, 63)))
    for c, qpc in vecs:
        dut.lev.value = pack(c, 16)
        dut.qpc.value = qpc
        await settle()
        ck.eq(unpack(dut.dc.value.to_unsigned(), 4, 16), [to_s(v, 16) for v in golden(c, qpc)], (c, qpc))
    ck.report()
