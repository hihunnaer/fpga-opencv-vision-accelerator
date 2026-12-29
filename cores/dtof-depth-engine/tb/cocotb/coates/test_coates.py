"""cocotb tests of rtl/coates_unit.sv standalone (Icarus, SIM_ASSERT) against golden/dtof_ref.coates().

Contract of the unit (module header): a scan is >= 16 beats, in_first on beat 0 and in_last on the
last beat; in_en / in_n are sampled with the first beat only (they are driven with garbage on the
other beats here); in_valid may drop anywhere, out_ready is free. Checked: every output beat (data
== golden C, or the raw count with Coates disabled), out_first / out_last positions, one output
pixel per input pixel in order, no beat lost or duplicated, and AXI-style hold of the output while
out_valid && !out_ready.
"""
from __future__ import annotations

import os
import random
import sys

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "golden"))
import dtof_ref  # noqa: E402


def u(sig):
    v = sig.value
    return v.to_unsigned() if hasattr(v, "to_unsigned") else int(v)


def make_pixels(rng: random.Random, npx: int):
    nrng = np.random.default_rng(rng.getrandbits(32))
    px = []
    for _ in range(npx):
        B = rng.choice([16, 16, 32, 64])
        N = rng.choice([0, 1, 2, 5, rng.randrange(1, 200), rng.randrange(200, 5000), 65535])
        en = rng.random() < 0.8
        kind = rng.random()
        if kind < 0.15:
            h = np.zeros(B, np.int64)
        elif kind < 0.3:                                          # D - h = 0 inside the window
            h = np.zeros(B, np.int64)
            k = rng.randrange(B)
            h[k] = N
            if k > 0:
                h[k - 1] = 0
        elif kind < 0.4:                                          # saturated counts, more than N
            h = nrng.integers(0, 65536, B).astype(np.int64)
        else:
            tot = int(nrng.integers(0, max(N, 1) + 3))
            h = nrng.multinomial(tot, nrng.dirichlet(np.ones(B) * float(rng.choice([0.1, 1.0])))).astype(np.int64)
        h = np.minimum(h, 65535)
        exp = dtof_ref.coates(h[None, :], N)[0] if en else h
        px.append(dict(B=B, N=N, en=en, h=[int(x) for x in h], exp=[int(x) for x in exp]))
    return px


async def run(dut, seed, npx, gap, stall):
    rng = random.Random(seed)
    d = dut
    cocotb.start_soon(Clock(d.clk, 10, unit="ns").start())
    d.rst.value = 1
    d.in_valid.value = 0
    d.in_first.value = 0
    d.in_last.value = 0
    d.in_data.value = 0
    d.in_en.value = 0
    d.in_n.value = 0
    d.out_ready.value = 0
    for _ in range(3):
        await RisingEdge(d.clk)
    d.rst.value = 0
    px = make_pixels(rng, npx)
    beats = [(p, i) for p in range(npx) for i in range(px[p]["B"])]
    out = []                     # (pixel, bin, data, first, last)
    state = dict(done=False)

    async def source():
        k = 0
        while k < len(beats):
            p, i = beats[k]
            if gap and rng.random() < gap:
                d.in_valid.value = 0
                d.in_en.value = rng.getrandbits(1)
                d.in_n.value = rng.getrandbits(16)
                await RisingEdge(d.clk)
                continue
            d.in_valid.value = 1
            d.in_data.value = px[p]["h"][i]
            d.in_first.value = int(i == 0)
            d.in_last.value = int(i == px[p]["B"] - 1)
            # side band valid with the first beat only (contract); garbage elsewhere
            d.in_en.value = int(px[p]["en"]) if i == 0 else rng.getrandbits(1)
            d.in_n.value = px[p]["N"] if i == 0 else rng.getrandbits(16)
            await RisingEdge(d.clk)
            if u(d.in_ready):
                k += 1
        d.in_valid.value = 0

    async def sink():
        total = sum(p["B"] for p in px)
        prev = None
        cyc = 0
        while len(out) < total:
            r = int(not (stall and rng.random() < stall))
            d.out_ready.value = r
            await RisingEdge(d.clk)
            cyc += 1
            assert cyc < 200 * total + 1000, "timeout"
            v = u(d.out_valid)
            cur = (u(d.out_data), u(d.out_first), u(d.out_last)) if v else None
            if prev is not None:
                assert v and cur == prev, "output changed / dropped while stalled"
            prev = cur if (v and not r) else None
            if v and r:
                out.append(cur)
        state["done"] = True

    cocotb.start_soon(source())
    await sink()
    k = 0
    for p, q in enumerate(px):
        for i in range(q["B"]):
            dat, f, l = out[k]
            assert f == int(i == 0) and l == int(i == q["B"] - 1), \
                f"pixel {p} bin {i}: first/last {f}/{l} (B={q['B']})"
            assert dat == q["exp"][i], \
                f"pixel {p} bin {i} (B={q['B']}, N={q['N']}, en={q['en']}, h={q['h'][i]}): got {dat}, expected {q['exp'][i]}"
            k += 1
    for _ in range(30):                                  # nothing extra afterwards
        d.out_ready.value = 1
        await RisingEdge(d.clk)
        assert not u(d.out_valid), "extra output beat"
    dut._log.info(f"seed {seed}: {npx} pixels, {len(out)} beats checked "
                  f"({sum(p['en'] for p in px)} with Coates)")


@cocotb.test()
async def test_full_speed(dut):
    """No gaps, no back-pressure: back-to-back scans."""
    await run(dut, 1, 150, 0.0, 0.0)


@cocotb.test()
async def test_gaps_and_backpressure(dut):
    """Random in_valid gaps and out_ready back-pressure inside scans (several rates)."""
    for s, (g, st) in enumerate([(0.3, 0.3), (0.05, 0.8), (0.7, 0.1), (0.5, 0.5)]):
        await run(dut, 10 + s, 100, g, st)
        dut.rst.value = 1
        await RisingEdge(dut.clk)
