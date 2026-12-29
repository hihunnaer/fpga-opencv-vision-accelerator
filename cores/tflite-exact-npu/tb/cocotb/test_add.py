"""ADD datapath (rtl/add_unit.sv + rtl/ppu.sv as wired in npu_top) against golden/int_ref.add:
>= 100k random (q1, q2, layer parameter) tuples, 8 lanes per word, two operand reads per word
(back to back, as the sequencer issues them). Parameter sets cover realistic converter scales,
random multipliers / shifts, exact rounding ties in the input stage (M = 2^30, rs >= 20: v*2^19 / 2^rs)
and in the output stage (Mo = 2^30: SRDHM .5 ties; RDPOT ties), and saturation at both ends."""
import os

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, ReadOnly, RisingEdge

from common import int_ref, pack, unpack

N_SETS = int(os.environ.get("ADD_SETS", "128"))
WORDS = int(os.environ.get("ADD_WORDS", "100"))
I64 = np.int64


def param_set(rng, k):
    cat = k % 6
    P = dict(off1=int(rng.integers(-127, 129)), M1=int(rng.integers(1 << 30, 1 << 31)), rs1=int(rng.integers(0, 28)),
             off2=int(rng.integers(-127, 129)), M2=int(rng.integers(1 << 30, 1 << 31)), rs2=int(rng.integers(0, 28)),
             Mo=int(rng.integers(1 << 30, 1 << 31)), rso=int(rng.integers(0, 32)), zp_out=int(rng.integers(-128, 128)))
    if cat == 1:   # realistic (converter-like): input shifts 0..3, output shift 16..20
        P.update(rs1=int(rng.integers(0, 4)), rs2=int(rng.integers(0, 4)), rso=int(rng.integers(16, 21)))
    if cat == 2:   # input-stage RDPOT ties: M = 2^30 -> h = v * 2^19, rs 20..27
        P.update(M1=1 << 30, M2=1 << 30, rs1=int(rng.integers(20, 28)), rs2=int(rng.integers(20, 28)),
                 rso=int(rng.integers(0, 12)))
    if cat == 3:   # output-stage ties: Mo = 2^30 (SRDHM .5 on odd sums), small rso
        P.update(Mo=1 << 30, rso=int(rng.integers(0, 6)), rs1=int(rng.integers(8, 20)), rs2=int(rng.integers(8, 20)))
    if cat == 4:   # saturation: big sums, no output shift
        P.update(rs1=0, rs2=0, rso=int(rng.integers(0, 3)))
    if cat == 5:   # multiplier extremes
        P.update(M1=(1 << 31) - 1, M2=1 << 30, Mo=(1 << 31) - 1)
    relu = k % 2
    P["act_min"] = P["zp_out"] if relu else -128
    return P


@cocotb.test()
async def add_random(dut):
    rng = np.random.default_rng(1404)
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.rst.value = 1
    dut.in_valid.value = 0
    dut.in_sec.value = 0
    dut.in_data.value = 0
    for _ in range(3):
        await RisingEdge(dut.clk)
    dut.rst.value = 0
    total = bad = ties_in = ties_out = sat = 0
    for k in range(N_SETS):
        P = param_set(rng, k)
        a1 = rng.integers(0, 256, (WORDS, 8)).astype(I64)
        a2 = rng.integers(0, 256, (WORDS, 8)).astype(I64)
        if k % 7 == 0:
            a1[:] = rng.choice([0, 255], a1.shape)
            a2[:] = rng.choice([0, 255], a2.shape)
        exp, raw = int_ref.add(a1, a2, P, 0, return_sum=True)
        # tie statistics (reference side)
        for off, M, rs, a in ((P["off1"], P["M1"], P["rs1"], a1), (P["off2"], P["M2"], P["rs2"], a2)):
            h = int_ref.srdhm(((a - 128) + off) << 20, M)
            if rs > 0:
                ties_in += int(np.count_nonzero((h & ((1 << rs) - 1)) == (1 << (rs - 1))))
        ho = int_ref.srdhm(raw, P["Mo"])
        ties_out += int(np.count_nonzero(((raw * P["Mo"]) & ((1 << 31) - 1)) == (1 << 30)))
        if P["rso"] > 0:
            ties_out += int(np.count_nonzero((ho & ((1 << P["rso"]) - 1)) == (1 << (P["rso"] - 1))))
        sat += int(np.count_nonzero((exp == 127) | (exp == P["act_min"])))
        await FallingEdge(dut.clk)
        dut.c1.value = (-128 + P["off1"]) & 0x3FF
        dut.c2.value = (-128 + P["off2"]) & 0x3FF
        dut.m1.value, dut.rs1.value = P["M1"], P["rs1"]
        dut.m2.value, dut.rs2.value = P["M2"], P["rs2"]
        dut.mo.value, dut.rso.value = P["Mo"], P["rso"]
        dut.zp_out.value = P["zp_out"] & 0xFF
        dut.act_min.value = P["act_min"] & 0xFF
        got_q, got_s = [], []
        feed = []
        for w in range(WORDS):
            feed.append((0, pack(a1[w], 8)))
            feed.append((1, pack(a2[w], 8)))
        i = 0
        while len(got_q) < WORDS:
            await FallingEdge(dut.clk)
            if i < len(feed):
                dut.in_valid.value = 1
                dut.in_sec.value, dut.in_data.value = feed[i]
            else:
                dut.in_valid.value = 0
            i += 1
            await RisingEdge(dut.clk)
            await ReadOnly()
            if int(dut.sum_valid.value):
                got_s.append(unpack(dut.sum.value, 8, 32))
            if int(dut.out_valid.value):
                got_q.append(unpack(dut.q_s8.value, 8, 8))
            if i > len(feed) + 64:
                break
        got_q = np.array(got_q, I64)
        got_s = np.array(got_s, I64)
        assert got_q.shape == exp.shape, f"set {k}: {got_q.shape} outputs, expected {exp.shape}"
        nb = int(np.count_nonzero(got_q != exp)) + int(np.count_nonzero(got_s != raw))
        bad += nb
        total += exp.size
        if nb:
            dut._log.error(f"set {k} {P}: {nb} mismatches")
    dut._log.info(f"ADD: {total} tuples, {bad} mismatches, input-stage ties {ties_in}, output-stage ties {ties_out}, "
                  f"saturated/clamped outputs {sat}")
    assert total >= 100000
    assert ties_in > 0 and ties_out > 0 and sat > 0
    assert bad == 0
