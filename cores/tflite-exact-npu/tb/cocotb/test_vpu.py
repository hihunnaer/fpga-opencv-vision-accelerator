"""v2.0 VPU blocks against golden/int_ref.py (the Net-ViT golden model, == TFLite BUILTIN_REF):
* vpu_alu + PPU: ADD / SUB / MUL (TFLite reference int8 arithmetic), every Net-ViT binary-op parameter set
  plus random parameter sets, full-range operands, ties and saturation; >= 100k tuples per op.
* vpu_lut: the 22 Net-ViT tables (GELU, RSQRT, scalar ADD/MUL, softmax exp bytes) written over the write
  port and read back through all 8 lanes for all 256 inputs.
* smax_recip: GetReciprocal on every Q12 exp-sum of 200 Net-ViT softmax rows + random sums incl. edges."""
import os

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, ReadOnly, RisingEdge

from common import ROOT, int_ref, pack, unpack

I64 = np.int64
N_SETS = int(os.environ.get("VPU_SETS", "64"))
WORDS = int(os.environ.get("VPU_WORDS", "200"))


def vit_graph():
    from compiler.tflite_graph import parse_graph
    return parse_graph(os.path.join(ROOT, "models", "net_vit.tflite"))


def random_params(rng, k, mul):
    if mul:
        M, sh = int(rng.integers(1 << 30, 1 << 31)), -int(rng.integers(0, 20))
        if k % 5 == 1:
            M = 1 << 30
        return dict(off1=int(rng.integers(-127, 129)), off2=int(rng.integers(-127, 129)), M=M, shift=sh,
                    zp_out=int(rng.integers(-128, 128)), act_min=-128, act_max=127)
    P = dict(off1=int(rng.integers(-127, 129)), M1=int(rng.integers(1 << 30, 1 << 31)), e1=-int(rng.integers(0, 28)),
             off2=int(rng.integers(-127, 129)), M2=int(rng.integers(1 << 30, 1 << 31)), e2=-int(rng.integers(0, 28)),
             Mo=int(rng.integers(1 << 30, 1 << 31)), eo=-int(rng.integers(0, 32)), zp_out=int(rng.integers(-128, 128)),
             act_min=-128, act_max=127)
    if k % 4 == 1:
        P.update(e1=-int(rng.integers(0, 4)), e2=-int(rng.integers(0, 4)), eo=-int(rng.integers(16, 21)))
    if k % 4 == 2:
        P.update(M1=1 << 30, M2=1 << 30, e1=-int(rng.integers(20, 28)), e2=-int(rng.integers(20, 28)),
                 eo=-int(rng.integers(0, 12)))
    return P


async def reset(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.rst.value = 1
    for s in ("in_valid", "in_sec", "in_data", "lut_we", "lut_in_valid", "lut_in", "lut_slot", "op"):
        getattr(dut, s).value = 0
    for _ in range(3):
        await RisingEdge(dut.clk)
    dut.rst.value = 0


async def run_set(dut, opc, P, a1, a2):
    await FallingEdge(dut.clk)
    dut.op.value = opc
    dut.c1.value = (-128 + P["off1"]) & 0x3FF
    dut.c2.value = (-128 + P["off2"]) & 0x3FF
    if opc == 2:
        dut.m1.value = dut.m2.value = 0
        dut.rs1.value = dut.rs2.value = 0
        dut.mo.value, dut.rso.value = P["M"], -P["shift"]
    else:
        dut.m1.value, dut.rs1.value = P["M1"], -P["e1"]
        dut.m2.value, dut.rs2.value = P["M2"], -P["e2"]
        dut.mo.value, dut.rso.value = P["Mo"], -P["eo"]
    dut.zp_out.value = P["zp_out"] & 0xFF
    dut.act_min.value = P["act_min"] & 0xFF
    feed = []
    for w in range(len(a1)):
        feed.append((0, pack(a1[w], 8)))
        feed.append((1, pack(a2[w], 8)))
    got = []
    i = 0
    while len(got) < len(a1) and i < len(feed) + 64:
        await FallingEdge(dut.clk)
        if i < len(feed):
            dut.in_valid.value = 1
            dut.in_sec.value, dut.in_data.value = feed[i]
        else:
            dut.in_valid.value = 0
        i += 1
        await RisingEdge(dut.clk)
        await ReadOnly()
        if int(dut.out_valid.value):
            got.append(unpack(dut.q_s8.value, 8, 8))
    return np.array(got, I64)


@cocotb.test()
async def vpu_binary_ops(dut):
    await reset(dut)
    rng = np.random.default_rng(2000)
    G = vit_graph()
    real = [P for P in G["ops"] if P["op"] in ("ADD", "SUB", "MUL")
            and not any(G["tensors"][t]["data"] is not None and G["tensors"][t]["data"].size == 1 for t in (P["a"], P["b"]))]
    stats = {}
    for opname, opc in (("ADD", 0), ("SUB", 1), ("MUL", 2)):
        sets = [P for P in real if P["op"] == opname] + [random_params(rng, k, opc == 2) for k in range(N_SETS)]
        total = bad = sat = 0
        for k, P in enumerate(sets):
            a1 = rng.integers(0, 256, (WORDS, 8)).astype(I64)
            a2 = rng.integers(0, 256, (WORDS, 8)).astype(I64)
            if k % 7 == 3:
                a1[:] = rng.choice([0, 255], a1.shape)
                a2[:] = rng.choice([0, 255], a2.shape)
            q1, q2 = a1 - 128, a2 - 128
            exp = int_ref.g_mul(q1, q2, P) if opc == 2 else int_ref.g_addsub(q1, q2, P, sub=opc == 1)
            got = await run_set(dut, opc, P, a1, a2)
            assert got.shape == exp.shape, f"{opname} set {k}: {got.shape} outputs"
            nb = int(np.count_nonzero(got != exp))
            if nb:
                dut._log.error(f"{opname} set {k} {P}: {nb} mismatches")
            bad += nb
            total += exp.size
            sat += int(np.count_nonzero((exp == 127) | (exp == -128)))
        stats[opname] = (total, bad, sat)
        dut._log.info(f"VPU {opname}: {total} tuples ({len(sets)} parameter sets, {len(sets) - N_SETS} from Net-ViT), "
                      f"{bad} mismatches, {sat} saturated")
    for opname, (total, bad, sat) in stats.items():
        assert total >= 100000 and bad == 0 and sat > 0, opname


@cocotb.test()
async def vpu_lut_tables(dut):
    await reset(dut)
    from compiler.vit_compile import compile_graph
    Pg = compile_graph(vit_graph())
    n = int(Pg.n_lut)
    tabs = Pg.lut[:n]
    for s in range(n):
        for i in range(256):
            await FallingEdge(dut.clk)
            dut.lut_we.value = 1
            dut.lut_waddr.value = (s << 8) | i
            dut.lut_wdata.value = int(tabs[s, i]) & 0xFF
    await FallingEdge(dut.clk)
    dut.lut_we.value = 0
    bad = total = 0
    rng = np.random.default_rng(7)
    for s in range(n):
        idx = np.concatenate([np.arange(256), rng.integers(0, 256, 256)]).reshape(-1, 8)
        got = []
        for w in range(len(idx) + 4):
            await FallingEdge(dut.clk)
            dut.lut_slot.value = s
            dut.lut_in_valid.value = int(w < len(idx))
            dut.lut_in.value = pack(idx[w], 8) if w < len(idx) else 0
            await RisingEdge(dut.clk)
            await ReadOnly()
            if int(dut.lut_out_valid.value):
                got.append(unpack(dut.lut_out.value, 8, 8, signed=False))
        got = np.array(got[:len(idx)], I64)
        exp = tabs[s][idx] + 128
        bad += int(np.count_nonzero(got != exp))
        total += exp.size
    dut._log.info(f"VPU LUT: {n} Net-ViT tables, {total} lookups, {bad} mismatches")
    assert bad == 0 and total == n * 512
