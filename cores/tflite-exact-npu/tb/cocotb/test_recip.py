"""v2.0 softmax reciprocal unit (rtl/smax_recip.sv) against golden/int_ref.get_reciprocal (gemmlowp GetReciprocal,
part of the SOFTMAX path that equals TFLite BUILTIN_REF on every Net-ViT tensor): the Q12 exp-sums of every softmax
row of Net-ViT on 100 test images, plus random sums and the edges (1, 2^k, 2^k - 1, the largest legal sum)."""
import os

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, ReadOnly, RisingEdge

from common import ROOT, int_ref

I64 = np.int64


def vit_sums(n_img):
    from compiler.tflite_graph import parse_graph
    G = parse_graph(os.path.join(ROOT, "models", "net_vit.tflite"))
    x = np.load(os.path.join(ROOT, "data", "mnist.npz"))["x_test"]
    sm = [P for P in G["ops"] if P["op"] == "SOFTMAX"]
    sums = []
    for i in range(n_img):
        _, env = int_ref.run_graph(G, x[i], return_env=True)
        for P in sm:
            _, s12 = int_ref.g_softmax(env[P["x"]], P, return_parts=True)
            sums.append(s12.reshape(-1))
    return np.unique(np.concatenate(sums))


@cocotb.test()
async def reciprocal(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.rst.value = 1
    dut.ce.value = 1
    dut.start.value = 0
    dut.x.value = 0
    for _ in range(3):
        await RisingEdge(dut.clk)
    dut.rst.value = 0
    rng = np.random.default_rng(31)
    real = vit_sums(int(os.environ.get("RECIP_IMAGES", "100")))
    edges = [1, 2, 3, 4095, 4096, 4097, (1 << 31) - 1, 1 << 30, (1 << 30) - 1, 16 * 4096]
    edges += [1 << k for k in range(31)] + [(1 << k) - 1 for k in range(2, 31)]
    xs = np.concatenate([real, np.array(edges, I64), rng.integers(1, 1 << 31, 2000), rng.integers(1, 1 << 17, 2000)])
    exp_r, exp_n = int_ref.get_reciprocal(xs)
    bad = 0
    lat = None
    for i, v in enumerate(xs):
        await FallingEdge(dut.clk)
        dut.x.value = int(v)
        dut.start.value = 1
        await FallingEdge(dut.clk)
        dut.start.value = 0
        n = 1
        while True:
            await RisingEdge(dut.clk)
            await ReadOnly()
            n += 1
            if int(dut.done.value):
                break
            assert n < 40, "reciprocal did not finish"
        lat = n
        r = int(dut.recip.value)
        r = r - (1 << 32) if r >= (1 << 31) else r
        nb = dut.nbo.value.to_signed()
        if r != int(exp_r[i]) or nb != int(exp_n[i]):
            bad += 1
            if bad < 5:
                dut._log.error(f"x={int(v)}: got ({r}, {nb}) expected ({int(exp_r[i])}, {int(exp_n[i])})")
    dut._log.info(f"RECIP: {len(xs)} sums ({len(real)} distinct Net-ViT softmax sums), {bad} mismatches, "
                  f"latency {lat} cycles")
    assert bad == 0 and len(real) > 100
