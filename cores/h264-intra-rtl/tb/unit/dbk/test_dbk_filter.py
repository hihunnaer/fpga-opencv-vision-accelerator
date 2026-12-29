"""h264_dbk_filter vs golden/deblock.py filter_line: every bS (0..4), luma and chroma,
every indexA 0..51 (alpha/beta/tC0 from the same generated tables), random and
threshold-straddling sample patterns."""
import os
import random
import sys

import cocotb
from cocotb.triggers import Timer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', 'golden'))
from deblock import ALPHA, BETA, TC0, filter_line  # noqa: E402


def pack(v):
    return sum((x & 0xFF) << (8 * i) for i, x in enumerate(v))


def unpack(x, n):
    return [(x >> (8 * i)) & 0xFF for i in range(n)]


async def run_vectors(dut, settle, name):
    rng = random.Random(1234)
    n = mism = 0
    changed = 0
    for it in range(120000):
        idx = rng.randrange(52)
        bs = rng.choice([0, 1, 2, 3, 4, 4, 3])
        chroma = rng.random() < 0.3
        a, b = ALPHA[idx], BETA[idx]
        base = rng.randrange(256)
        mode = rng.randrange(4)
        def s(spread):
            return max(0, min(255, base + rng.randint(-spread, spread)))
        if mode == 0:
            p = [rng.randrange(256) for _ in range(4)]; q = [rng.randrange(256) for _ in range(4)]
        else:
            sp = [1, max(1, b), max(1, a), 3][mode]
            p = [s(sp) for _ in range(4)]; q = [s(sp) for _ in range(4)]
        tc0 = TC0[idx][bs - 1] if 1 <= bs <= 3 else 0
        dut.p.value = pack(p); dut.q.value = pack(q); dut.bs.value = bs; dut.chroma.value = int(chroma)
        dut.alpha.value = a; dut.beta.value = b; dut.tc0.value = tc0
        await settle()
        ns = 2 if chroma else 4
        pe, qe = filter_line(p[:ns], q[:ns], bs, idx, chroma)
        pe = pe + p[ns:]; qe = qe + q[ns:]
        pg = unpack(dut.po.value.to_unsigned(), 4); qg = unpack(dut.qo.value.to_unsigned(), 4)
        n += 1
        if (pe, qe) != (p, q):
            changed += 1
        if pg != pe or qg != qe:
            mism += 1
            if mism < 5:
                dut._log.error('idx %d bs %d chroma %d p %s q %s: rtl %s %s golden %s %s', idx, bs, chroma, p, q, pg, qg, pe, qe)
    dut._log.info('SUMMARY %s vectors=%d filtered=%d mismatches=%d', name, n, changed, mism)
    assert mism == 0
    assert changed > 15000


@cocotb.test()
async def dbk_filter_vectors(dut):
    async def settle():
        await Timer(1, unit='ns')
    await run_vectors(dut, settle, 'dbk_filter')
