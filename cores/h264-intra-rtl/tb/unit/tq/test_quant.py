"""h264_quant (LAT=2, 1 coef/cycle) vs golden quant().

AC : quant(w, MF[qp%6][cls], qbits, f)            qbits = 15+qp//6, f = (1<<qbits)//3
DC : quant(w, MF[qp%6][0],   qbits+1, 2*f)        (encode_mb dc_lev / c_dc)
level saturated to +-32767, big = |unsaturated level| > 2063.
cls 3 (not a POS_CLASS value) is defined to behave as class 2.
"""
import math
import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge

from tqutil import G, SEED

LAT = 2


def golden(w, qp, cls, is_dc, inter=0):
    qbits = 15 + qp // 6
    f = (1 << qbits) // (6 if inter else 3)     # inter: golden pframe.quant_inter / P chroma
    if is_dc:
        z = G.quant(w, G.MF[qp % 6][0], qbits + 1, 2 * f)
    else:
        z = G.quant(w, G.MF[qp % 6][min(cls, 2)], qbits, f)
    lev = max(-32767, min(32767, z))
    return lev, int(abs(z) > G.LEVEL_MAX)


def boundary_ws(qp, cls, is_dc, rng, wmax):
    """|w| values right at / around rounding steps of the quantiser."""
    qbits = 15 + qp // 6
    f = (1 << qbits) // 3
    mf = G.MF[qp % 6][0 if is_dc else min(cls, 2)]
    if is_dc:
        qbits, f = qbits + 1, 2 * f
    out = []
    ks = [1, 2, 3, 2063, 2064, 32767, 32768] + [rng.randint(1, 3000) for _ in range(4)]
    for k in ks:
        a = -((f - (k << qbits)) // mf)          # ceil((k*2^qbits - f)/mf): first |w| with level k
        for d in (-1, 0, 1):
            v = a + d
            if 0 <= v <= wmax:
                out += [v, -v]
    # exact hits: |w|*mf + f == 0 or -1 (mod 2^qbits) -> any off-by-one in f
    # (or in the rounding/shift) flips the level for these inputs
    M = 1 << qbits
    for target in (0, M - 1):
        rhs = (target - f) % M
        g = math.gcd(mf, M)
        if rhs % g:
            continue
        m2 = M // g
        w0 = (rhs // g) * pow(mf // g, -1, m2) % m2
        for t in range(3):
            v = w0 + t * m2
            if v <= wmax:
                out += [v, -v]
    return out


async def run_stream(dut, vecs, rng, gap_prob):
    """drive vecs (list of (w,qp,cls,dc)) with random valid gaps; check order + latency.

    Inputs are driven and outputs sampled at the falling edge, so an input
    driven in cycle n must show up (out_valid=1) in cycle n+LAT exactly."""
    exp_q = []           # (cycle_in, vec)
    n_out = 0
    cyc = 0
    i = 0
    idle_tail = 0
    while i < len(vecs) or idle_tail < LAT + 2:
        await FallingEdge(dut.clk)
        cyc += 1
        # ---- check this cycle's outputs
        if int(dut.out_valid.value):
            assert exp_q, f"out_valid without pending input at cycle {cyc}"
            c_in, v = exp_q.pop(0)
            w, qp, cls, dc = v[:4]
            inter = v[4] if len(v) > 4 else 0
            assert cyc - c_in == LAT, f"latency {cyc - c_in} != {LAT} for {(w, qp, cls, dc)}"
            lev = dut.level.value.to_signed()
            big = int(dut.big.value)
            e = golden(w, qp, cls, dc, inter)
            assert (lev, big) == e, f"quant w={w} qp={qp} cls={cls} dc={dc} inter={inter}: got {(lev, big)} exp {e}"
            n_out += 1
        else:
            assert not exp_q or cyc - exp_q[0][0] < LAT, f"missing output at cycle {cyc}"
        # ---- drive this cycle's inputs
        if i < len(vecs) and rng.random() >= gap_prob:
            w, qp, cls, dc = vecs[i][:4]
            dut.inter.value = vecs[i][4] if len(vecs[i]) > 4 else 0
            dut.in_valid.value = 1
            dut.w.value = w & 0x3FFFF
            dut.qp.value = qp
            dut.cls.value = cls
            dut.is_dc.value = dc
            exp_q.append((cyc, vecs[i]))
            i += 1
        else:
            dut.in_valid.value = 0
            # garbage on the data inputs while invalid
            dut.w.value = rng.getrandbits(18)
            dut.qp.value = rng.getrandbits(6)
            dut.cls.value = rng.getrandbits(2)
            dut.is_dc.value = rng.getrandbits(1)
            dut.inter.value = rng.getrandbits(1)
            if i >= len(vecs):
                idle_tail += 1
    assert not exp_q, f"{len(exp_q)} outputs missing"
    return n_out


async def reset(dut):
    dut.rst_n.value = 0
    dut.in_valid.value = 0
    dut.w.value = 0
    dut.qp.value = 0
    dut.cls.value = 0
    dut.is_dc.value = 0
    dut.inter.value = 0
    for _ in range(3):
        await RisingEdge(dut.clk)
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)


def start_clock(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())


@cocotb.test()
async def quant_exhaustive_qp_edges(dut):
    """every qp 0..63 x cls 0..3 x dc, edge |w| values and rounding boundaries."""
    start_clock(dut)
    await reset(dut)
    rng = random.Random(SEED)
    vecs = []
    for qp in range(64):
        for dc in (0, 1):
            for cls in ((0,) if dc else (0, 1, 2, 3)):
                ws = [0, 1, -1, 2, -2, 9180, -9180, 32640, -32640, 131071, -131072, -131071]
                ws += boundary_ws(qp, cls, dc, rng, 131071)
                for w in ws:
                    vecs.append((w, qp, cls if not dc else rng.randint(0, 3), dc))
    n = await run_stream(dut, vecs, rng, gap_prob=0.0)
    dut._log.info(f"quant edges/boundaries (back-to-back): {n} vectors passed")


@cocotb.test()
async def quant_random_stream_gaps(dut):
    """random legal-range stream with random valid gaps (latency/order check)."""
    start_clock(dut)
    await reset(dut)
    rng = random.Random(SEED + 1)
    vecs = []
    for _ in range(30000):
        dc = rng.random() < 0.2
        qp = rng.randint(0, 51)
        if dc:
            w = rng.choice([rng.randint(-32640, 32640), rng.randint(-300, 300)])
            cls = rng.randint(0, 3)
        else:
            w = rng.choice([rng.randint(-9180, 9180), rng.randint(-100, 100)])
            cls = rng.randint(0, 2)
        vecs.append((w, qp, cls, int(dc)))
    n = await run_stream(dut, vecs, rng, gap_prob=0.3)
    dut._log.info(f"quant random legal stream with gaps: {n} vectors passed")


@cocotb.test()
async def quant_random_full_range(dut):
    """random over the full 18-bit input range and qp 0..63."""
    start_clock(dut)
    await reset(dut)
    rng = random.Random(SEED + 2)
    vecs = [(rng.randint(-131072, 131071), rng.randint(0, 63), rng.randint(0, 3), rng.randint(0, 1))
            for _ in range(20000)]
    n = await run_stream(dut, vecs, rng, gap_prob=0.1)
    dut._log.info(f"quant random full range: {n} vectors passed")


@cocotb.test()
async def quant_reset_clears_valid(dut):
    """valid in flight is dropped by a synchronous reset."""
    start_clock(dut)
    await reset(dut)
    await FallingEdge(dut.clk)
    dut.in_valid.value = 1
    dut.w.value = 100
    await FallingEdge(dut.clk)
    dut.rst_n.value = 0
    dut.in_valid.value = 0
    for _ in range(3):
        await FallingEdge(dut.clk)
        assert int(dut.out_valid.value) == 0
    dut.rst_n.value = 1


@cocotb.test()
async def quant_inter_rounding(dut):
    """inter rounding f = 2^qbits/6 (P macroblocks): every qp, AC classes and DC, random + small |w|."""
    start_clock(dut)
    await reset(dut)
    rng = random.Random(SEED + 7)
    vecs = []
    for qp in range(64):
        for dc in (0, 1):
            for _ in range(60):
                w = rng.choice([rng.randint(-9180, 9180), rng.randint(-400, 400), rng.randint(-131072, 131071)])
                vecs.append((w, qp, rng.randint(0, 3), dc, 1))
    vecs += [(rng.randint(-20000, 20000), rng.randint(0, 51), rng.randint(0, 3), rng.randint(0, 1), rng.randint(0, 1))
             for _ in range(10000)]
    n = await run_stream(dut, vecs, rng, gap_prob=0.2)
    dut._log.info(f"quant inter rounding (mixed with intra): {n} vectors passed")
