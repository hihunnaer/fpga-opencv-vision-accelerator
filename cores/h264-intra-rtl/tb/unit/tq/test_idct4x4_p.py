"""h264_idct4x4_p (row pass registered, used by h264_mb_core) vs golden idct4x4,
same vector set as test_idct4x4: one clock edge between applying d and reading r."""
import random

import cocotb
from cocotb.triggers import Timer

from tqutil import G, Checker, SEED, pack, unpack, to_s
from test_idct4x4 import edge_sets, realistic, in_range


@cocotb.test()
async def idct_p_vectors(dut):
    rng = random.Random(SEED + 1)
    ck = Checker(dut, "idct4x4_p")
    vecs = edge_sets() + [realistic(rng) for _ in range(15000)] + \
        [[rng.randint(-32768, 32767) for _ in range(16)] for _ in range(8000)]
    dut.clk.value = 0
    await Timer(1, unit="ns")
    n_exact = 0
    for d in vecs:
        dut.d.value = pack(d, 16)
        await Timer(1, unit="ns")
        dut.clk.value = 1
        await Timer(1, unit="ns")
        dut.clk.value = 0
        await Timer(1, unit="ns")
        got = unpack(dut.r.value.to_unsigned(), 16, 12)
        out, f = G.idct4x4(d)
        if in_range(d) and in_range(f):
            n_exact += 1
            ck.eq(got, out, d)
        else:
            ck.eq(got, [to_s(v, 12) for v in out], ("low12", d))
    assert n_exact > 8000          # ~60 % of the realistic vectors are inside the RangeCheck
    ck.report()
