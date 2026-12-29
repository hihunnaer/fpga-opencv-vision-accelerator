"""h264_luma_dc_scale (the scaling half of the Intra16x16 luma DC dequant that
h264_mb_core actually instantiates) vs the spec formula as written in the golden
encode_mb():  qp>=36: (f*LS) << (qp//6-6)   else (f*LS + 2^(5-qp//6)) >> (6-qp//6),
LS = 16*V[qp%6][0].  RTL = exact low 16 bits for any 18-bit signed f."""
import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, ReadOnly, FallingEdge

from tqutil import G, Checker, SEED, to_s


def golden(f, qp):
    ls0 = 16 * G.V[qp % 6][0]
    if qp >= 36:
        return (f * ls0) << (qp // 6 - 6)
    return (f * ls0 + (1 << (5 - qp // 6))) >> (6 - qp // 6)


@cocotb.test()
async def luma_dc_scale_vectors(dut):
    rng = random.Random(SEED)
    ck = Checker(dut, "luma_dc_scale")
    edge = [0, 1, -1, 2, -2, 3, -3, 31, -31, 32, -32, 33, -33, 63, -64, 2063, -2063, 4126, -4126,
            33008, -33008, 65535, -65536, 131071, -131072]
    vecs = [(f, qp) for qp in range(52) for f in edge]
    vecs += [(f, qp) for qp in range(52) for f in range(-300, 301)]       # every rounding phase
    vecs += [(rng.randint(-131072, 131071), rng.randint(0, 51)) for _ in range(20000)]
    cocotb.start_soon(Clock(dut.clk, 10, unit='ns').start())
    for f, qp in vecs:          # pipelined: qp 2 clocks before the check, f 1 clock before
        await FallingEdge(dut.clk)
        dut.f.value = f & 0x3FFFF
        dut.qp.value = qp
        await RisingEdge(dut.clk)
        await RisingEdge(dut.clk)
        await RisingEdge(dut.clk)
        await ReadOnly()
        ck.eq(to_s(dut.dc.value.to_unsigned(), 16), to_s(golden(f, qp) & 0xFFFF, 16), (f, qp))
    ck.report()
