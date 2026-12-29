"""h264_idct4x4 vs golden idct4x4.

Exact r whenever the golden RangeCheck holds (d and row-pass f in int16);
for every other 16-bit input the RTL must still give the exact low 12 bits
of (h+32)>>6 (its internal widths are exact for all inputs).
"""
import random

import cocotb

from tqutil import G, Checker, SEED, pack, settle, to_s, unpack


def in_range(vals):
    return all(-32768 <= v <= 32767 for v in vals)


def realistic(rng):
    """d as produced by the decoder path: dequantised levels + a DC value."""
    qp = rng.randint(0, 51)
    lv = [0] * 16
    for i in range(16):
        if rng.random() < 0.4:
            lv[i] = rng.choice([rng.randint(-3, 3), rng.randint(-60, 60), rng.randint(-2063, 2063)])
    d = G.dequant_ac(lv, qp)
    d[0] = rng.randint(-32768, 32767) if rng.random() < 0.3 else rng.randint(-4000, 4000)
    return [to_s(v, 16) for v in d]          # d port = low 16 bits (dequant contract)


def edge_sets():
    s = []
    for m in (32767, -32768, 1, -1, 2, -2, 31, 32, -32, -33, 63, 64, -64, -65):
        s.append([m] * 16)
    for a, b in ((32767, -32768), (-32768, 32767), (32767, 0), (0, -32768), (8191, -8192)):
        s.append([a if ((i >> 2) + (i & 3)) % 2 == 0 else b for i in range(16)])
        s.append([a if (i & 1) == 0 else b for i in range(16)])
        s.append([a if (i >> 2) % 2 == 0 else b for i in range(16)])
    for i in range(16):                                   # impulses
        for m in (32767, -32768, 1, -1, 64, -64):
            x = [0] * 16
            x[i] = m
            s.append(x)
    return s


@cocotb.test()
async def idct_vectors(dut):
    rng = random.Random(SEED)
    ck = Checker(dut, "idct4x4")
    vecs = edge_sets()
    for _ in range(15000):
        vecs.append(realistic(rng))
    for _ in range(8000):
        vecs.append([rng.randint(-2048, 2047) for _ in range(16)])
    for _ in range(4000):
        vecs.append([rng.randint(-6000, 6000) for _ in range(16)])
    for _ in range(8000):
        vecs.append([rng.randint(-32768, 32767) for _ in range(16)])
    n_exact = 0
    for d in vecs:
        dut.d.value = pack(d, 16)
        await settle()
        got = unpack(dut.r.value.to_unsigned(), 16, 12)
        out, f = G.idct4x4(d)
        if in_range(d) and in_range(f):
            n_exact += 1
            assert all(-2048 <= v <= 2047 for v in out), (d, out)
            ck.eq(got, out, d)
        else:
            ck.eq(got, [to_s(v, 12) for v in out], ("low12", d))
    dut._log.info(f"{n_exact} vectors inside the golden RangeCheck (exact r)")
    assert n_exact > 20000
    ck.report()
