"""h264_dequant_ac vs golden dequant_ac: d = low 16 bits of (c*V[qp%6][cls]) << (qp//6)."""
import random

import cocotb

from tqutil import G, Checker, SEED, settle, to_s

POS_OF_CLASS = {k: G.POS_CLASS.index(k) for k in range(3)}


def golden(level, qp, cls):
    d = G.dequant_ac([level] * 16, qp)[POS_OF_CLASS[min(cls, 2)]]
    return to_s(d, 16)


@cocotb.test()
async def dequant_ac_vectors(dut):
    rng = random.Random(SEED)
    ck = Checker(dut, "dequant_ac")
    vecs = []
    edges = [0, 1, -1, 2, -2, 2063, -2063, 6528, -6528, 32767, -32768, 32766, -32767, 255, -256]
    for qp in range(64):                         # every qp (incl. 52..63) x every class
        for cls in range(4):
            for lv in edges + [rng.randint(-32768, 32767) for _ in range(20)] + \
                    [rng.randint(-2063, 2063) for _ in range(20)]:
                vecs.append((lv, qp, cls))
    for _ in range(20000):
        vecs.append((rng.randint(-32768, 32767), rng.randint(0, 63), rng.randint(0, 3)))
    nwrap = 0
    for lv, qp, cls in vecs:
        dut.level.value = lv & 0xFFFF
        dut.qp.value = qp
        dut.cls.value = cls
        await settle()
        exp = golden(lv, qp, cls)
        full = (lv * G.V[qp % 6][min(cls, 2)]) << (qp // 6)
        nwrap += exp != full
        ck.eq(dut.d.value.to_signed(), exp, (lv, qp, cls))
    dut._log.info(f"{nwrap} vectors exercised 16-bit wrap-around")
    ck.report()
