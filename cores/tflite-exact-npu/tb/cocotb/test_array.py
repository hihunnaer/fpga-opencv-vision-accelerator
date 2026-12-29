"""mac_array_a / mac_array_b (NPU_VARIANT=B): per-column dot products, extremes {0,255} x {-127,127}, random,
weight double-buffering (swap / shadow-load ordering), clock-enable stalls."""
import random

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, ReadOnly

from common import ARRAY_LAT, build_schedule, pack, unpack

LAT = ARRAY_LAT


async def reset(dut):
    Clock(dut.clk, 10, unit="ns").start()
    dut.rst.value = 1
    dut.ce.value = 1
    dut.act_valid.value = 0
    dut.act_in.value = 0
    dut.wl_valid.value = 0
    dut.wl_row.value = 0
    dut.wl_data.value = 0
    dut.w_swap.value = 0
    for _ in range(3):
        await RisingEdge(dut.clk)
    dut.rst.value = 0


class Driver:
    """Drives one input set per clock and collects psum outputs."""

    def __init__(self, dut, ce_prob=1.0, rng=None):
        self.dut = dut
        self.out = []
        self.ce_prob = ce_prob
        self.rng = rng or random.Random(0)

    async def step(self, act=None, wl=None, swap=False):
        dut = self.dut
        # hold everything on ce=0 cycles (inputs are only sampled when ce=1)
        while True:
            ce = 1 if self.rng.random() < self.ce_prob else 0
            dut.ce.value = ce
            dut.act_valid.value = 1 if act is not None else 0
            dut.act_in.value = pack(act, 8) if act is not None else 0
            dut.wl_valid.value = 1 if wl is not None else 0
            if wl is not None:
                dut.wl_row.value = wl[0]
                dut.wl_data.value = pack(wl[1], 8)
            dut.w_swap.value = 1 if swap else 0
            await ReadOnly()
            if ce and int(dut.psum_valid.value):
                self.out.append(unpack(dut.psum_out.value.to_unsigned(), 8, 20))
            await RisingEdge(dut.clk)
            if ce:
                return

    async def load(self, w):  # w: 8x8 (row r = input lane, col c)
        for r in range(8):
            await self.step(wl=(r, [int(x) for x in w[r]]))
        await self.step(swap=True)

    async def flush(self):
        for _ in range(LAT + 2):
            await self.step()


def ref(acts, w):
    return [list((np.array(a, dtype=np.int64) @ np.array(w, dtype=np.int64)).tolist()) for a in acts]


@cocotb.test()
async def test_extremes(dut):
    await reset(dut)
    drv = Driver(dut)
    combos = 0
    for av in (0, 255):
        for wv in (-127, 127):
            w = np.full((8, 8), wv)
            await drv.load(w)
            acts = [[av] * 8]
            drv.out.clear()
            for a in acts:
                await drv.step(act=a)
            await drv.flush()
            assert drv.out == ref(acts, w), (av, wv, drv.out)
            combos += 1
    # mixed extremes, every lane/column pattern
    rng = np.random.default_rng(1)
    for _ in range(40):
        w = rng.choice([-127, 127, 0], (8, 8))
        await drv.load(w)
        acts = [list(rng.choice([0, 255], 8)) for _ in range(16)]
        drv.out.clear()
        for a in acts:
            await drv.step(act=a)
        await drv.flush()
        assert drv.out == ref(acts, w)
        combos += 1
    dut._log.info("extreme patterns checked: %d", combos)


@cocotb.test()
async def test_random_and_swap_order(dut):
    """Random tiles driven with the sequencer's exact schedule (common.build_schedule):
    the shadow load of tile k+1 overlaps tile k, the swap shares its clock edge with the last
    activation of tile k (which must still use the old weights) and shadow row 0 of tile k+1
    shares an edge with the swap of tile k (must not leak). Random ce stalls."""
    await reset(dut)
    rng = np.random.default_rng(2)
    drv = Driver(dut, ce_prob=0.8, rng=random.Random(3))
    tiles = [rng.integers(-127, 128, (8, 8)) for _ in range(40)]
    acts = [[list(rng.integers(0, 256, 8)) for _ in range(int(rng.integers(1, 13)))] for _ in tiles]
    exp = []
    for t in range(len(tiles)):
        exp += ref(acts[t], tiles[t])
    for c in build_schedule(tiles, acts):
        await drv.step(act=c["act"], wl=c["wl"], swap=c["swap"])
    await drv.flush()
    assert len(drv.out) == len(exp)
    assert drv.out == exp
    dut._log.info("random vectors checked: %d", len(exp))
