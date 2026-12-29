"""sd_maxpool2 vs golden.maxpool2: random uint8 tensors (incl. all-equal/extreme values),
several frames back to back per size, random valid/ready, sizes from 2x2 up to MAX_W."""
import random

import cocotb
import numpy as np
from cocotb.triggers import ClockCycles, ReadOnly, RisingEdge

from tb_common import StreamDriver, StreamMonitor, clock, report, reset  # noqa: I001 (sets sys.path)
from streamdet import golden


def pack(vec):
    v = 0
    for i, x in enumerate(vec):
        v |= int(x) << (8 * i)
    return v


async def run_size(dut, W, H, n_frames, seed, p_valid, p_ready):
    C = int(dut.C.value)
    rng = np.random.default_rng(seed)
    dut.cfg_w.value = W
    dut.cfg_h.value = H
    dut.m_ready.value = 0
    dut.s_valid.value = 0
    await reset(dut)
    drv = StreamDriver(dut, dut.s_valid, dut.s_ready,
                       dict(d=dut.s_data, sof=dut.s_sof, eol=dut.s_eol),
                       p_valid=p_valid, rng=random.Random(seed))
    mon = StreamMonitor(dut, dut.m_valid, dut.m_ready,
                        dict(d=dut.m_data, sof=dut.m_sof, eol=dut.m_eol),
                        p_ready=p_ready, rng=random.Random(seed + 1))
    exp = []
    for f in range(n_frames):
        kind = f % 4
        if kind == 0:
            x = rng.integers(0, 256, size=(C, H, W))
        elif kind == 1:
            x = rng.integers(250, 256, size=(C, H, W))        # many ties near 255
        elif kind == 2:
            x = rng.choice([0, 255], size=(C, H, W))
        else:
            x = rng.integers(0, 4, size=(C, H, W))
        for r in range(H):
            for c in range(W):
                drv.push(dict(d=pack(x[:, r, c]), sof=int(r == 0 and c == 0), eol=int(c == W - 1)))
        y = golden.maxpool2(x)
        for r in range(H // 2):
            for c in range(W // 2):
                exp.append(dict(d=pack(y[:, r, c]), sof=int(r == 0 and c == 0), eol=int(c == W // 2 - 1)))
    stalls = [0]

    async def count_stalls():
        while True:
            await RisingEdge(dut.clk)
            await ReadOnly()
            if dut.s_valid.value == 1 and dut.s_ready.value == 0:
                stalls[0] += 1

    tasks = [cocotb.start_soon(drv.run()), cocotb.start_soon(mon.run()),
             cocotb.start_soon(count_stalls())]
    for _ in range(20 * n_frames * W * H + 1000):
        await RisingEdge(dut.clk)
        if len(mon.beats) >= len(exp) and drv.idle():
            break
    await ClockCycles(dut.clk, 20)
    for t in tasks:
        t.cancel()
    mism = abs(len(mon.beats) - len(exp)) + mon.stability_errors
    for i, (g, e) in enumerate(zip(mon.beats, exp)):
        if g != e:
            mism += 1
            if mism < 5:
                dut._log.error(f"beat {i}: got {g} want {e}")
    if p_ready == 1.0 and stalls[0]:
        dut._log.error(f"{stalls[0]} input stall cycles with m_ready=1")
        mism += 1
    dut._log.info(f"C={C} {W}x{H} frames={n_frames} beats_out={len(mon.beats)} stalls={stalls[0]} mism={mism}")
    return mism


@cocotb.test()
async def maxpool_sizes(dut):
    clock(dut)
    maxw = int(dut.MAX_W.value)
    sizes = [(2, 2), (2, 4), (4, 2), (6, 4), (8, 8), (16, 6), (maxw, 4), (maxw, 2)]
    total = 0
    for i, (W, H) in enumerate(sizes):
        if W > maxw:
            continue
        total += await run_size(dut, W, H, n_frames=4, seed=100 + i, p_valid=0.7, p_ready=0.6)
    report(dut, f"sd_maxpool2 C={int(dut.C.value)} sizes", total)


@cocotb.test()
async def maxpool_full_rate(dut):
    """valid=ready=1 always: must accept one input beat every clock."""
    clock(dut)
    W, H = min(16, int(dut.MAX_W.value)), 4
    m = await run_size(dut, W, H, n_frames=3, seed=7, p_valid=1.0, p_ready=1.0)
    report(dut, f"sd_maxpool2 C={int(dut.C.value)} full-rate", m)
