"""h264_luma_dc_dequant vs golden encode_mb luma-DC reconstruction (fdc / dcY).

fdc = hadamard4x4(lev); ls0 = 16*V[qp%6][0]
qp >= 36: dcY = (fdc*ls0) << (qp//6 - 6)
qp <  36: dcY = (fdc*ls0 + (1 << (5 - qp//6))) >> (6 - qp//6)
RTL output = exact low 16 bits of dcY (also checked for qp 52..63).
"""
import random

import cocotb

from tqutil import G, Checker, SEED, pack, settle, to_s, unpack


def golden(lev, qp):
    fdc = G.hadamard4x4(lev)
    ls0 = 16 * G.V[qp % 6][0]
    if qp >= 36:
        dcy = [(v * ls0) << (qp // 6 - 6) for v in fdc]
    else:
        dcy = [(v * ls0 + (1 << (5 - qp // 6))) >> (6 - qp // 6) for v in fdc]
    return dcy


def level_sets(rng):
    hm = [[1, 1, 1, 1], [1, 1, -1, -1], [1, -1, -1, 1], [1, -1, 1, -1]]
    s = [[0] * 16, [1] * 16, [-1] * 16, [2063] * 16, [-2063] * 16, [32767] * 16, [-32768] * 16]
    for u in range(4):
        for v in range(4):
            for m in (2063, 32767):
                s.append([m if hm[u][i >> 2] * hm[v][i & 3] > 0 else -m for i in range(16)])
    for i in range(16):
        for m in (1, -1, 2063, -2063, 32767, -32768):
            x = [0] * 16
            x[i] = m
            s.append(x)
    s += [[rng.randint(-2, 2) for _ in range(16)] for _ in range(4)]       # rounding-sensitive
    s += [[rng.randint(-2063, 2063) for _ in range(16)] for _ in range(4)]
    s += [[rng.randint(-32768, 32767) for _ in range(16)] for _ in range(4)]
    return s


@cocotb.test()
async def luma_dc_vectors(dut):
    rng = random.Random(SEED)
    ck = Checker(dut, "luma_dc_dequant")
    vecs = []
    for qp in range(64):
        for lev in level_sets(rng):
            vecs.append((lev, qp))
    for _ in range(20000):
        kind = rng.random()
        if kind < 0.4:
            lev = [rng.randint(-8, 8) for _ in range(16)]
        elif kind < 0.8:
            lev = [rng.randint(-2063, 2063) for _ in range(16)]
        else:
            lev = [rng.randint(-32768, 32767) for _ in range(16)]
        vecs.append((lev, rng.randint(0, 63)))
    nrange = 0
    for lev, qp in vecs:
        dut.lev.value = pack(lev, 16)
        dut.qp.value = qp
        await settle()
        full = golden(lev, qp)
        nrange += all(-32768 <= v <= 32767 for v in full)
        ck.eq(unpack(dut.dc.value.to_unsigned(), 16, 16), [to_s(v, 16) for v in full], (lev, qp))
    dut._log.info(f"{nrange} vectors had dcY in int16 range (exact), rest checked as low 16 bits")
    ck.report()
