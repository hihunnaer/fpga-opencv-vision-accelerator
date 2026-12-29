"""cocotb tests of rtl/peak_unit4.sv standalone (LOG2B_P = 6, TOP2_P = 1, Icarus, SIM_ASSERT) against
golden/dtof_ref.py (matched_filter, peak, top2: spec §4 steps 3-10 and §4.T).

Stimulus: scans of B/4 groups (L = 4, 5, 6) with random histograms (sparse peaks, equal peaks across
lanes, plateaus, zeros, saturated counts), random per-pixel side band (taps, T_DET, MM, OFF, CS, SOF, EOL,
DBG, TOP2_EN), held for the whole scan as hist_unit does. Random sc_valid gaps, m_axis_depth and
m_axis_hist back-pressure. Checked: every depth word (primary and second), TUSER / TLAST / second flag,
the debug histogram beats, AXI-style hold of both outputs while stalled, no extra output; the full-speed
test also checks the scan acceptance period (B/4 + 2 clk per pixel).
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

LOG2B_P = 6


def u(sig):
    v = sig.value
    return v.to_unsigned() if hasattr(v, "to_unsigned") else int(v)


def make_pixel(rng: random.Random, nrng):
    L = rng.choice([4, 4, 5, 6])
    B = 1 << L
    h = np.zeros(B, np.int64)
    kind = rng.random()
    if kind < 0.1:
        pass
    elif kind < 0.25:                                   # equal peaks, ties across lanes / groups
        v = rng.randrange(1, 60)
        for b in rng.sample(range(B), rng.randrange(2, 4)):
            h[b] = v
    elif kind < 0.35:                                   # plateau
        a = rng.randrange(B - 4)
        h[a:a + rng.randrange(2, 5)] = rng.randrange(1, 30)
    elif kind < 0.4:                                    # saturated counts
        h = nrng.integers(0, 65536, B).astype(np.int64)
    else:                                               # 1-4 peaks + background
        for _ in range(rng.randrange(1, 5)):
            c = rng.randrange(B)
            for d in range(-2, 3):
                if 0 <= c + d < B:
                    h[c + d] += max(0, int(rng.randrange(1, 50) / (1 + d * d)))
        h += nrng.poisson(rng.choice([0.0, 0.3, 2.0]), B)
    h = np.minimum(h, 65535)
    taps = rng.choice([0x03239BFF, 0x000000FF, 0, 0xC8643CFF, rng.getrandbits(32)])
    pc = rng.choice([min(int(h.sum()), (1 << 20) - 1), rng.getrandbits(20)])
    cfg = dict(taps=taps, tdet=rng.choice([0, rng.getrandbits(12), rng.getrandbits(32)]), mm=rng.getrandbits(16),
               off=rng.getrandbits(16), cs=rng.getrandbits(5), sof=rng.getrandbits(1), eol=rng.getrandbits(1),
               dbg=int(rng.random() < 0.12), t2=int(rng.random() < 0.7))
    return dict(L=L, B=B, h=h, pc=pc, cfg=cfg)


def expected(p):
    c = p["cfg"]
    t = c["taps"]
    off = c["off"] - 0x10000 if c["off"] >= 0x8000 else c["off"]
    e = dtof_ref.Eff(1, 1, p["L"], (t & 0xFF, (t >> 8) & 0xFF, (t >> 16) & 0xFF, (t >> 24) & 0xFF), c["tdet"],
                     c["mm"], off, c["cs"], 0)
    y = dtof_ref.matched_filter(p["h"][None, :], e.h)
    pk = dtof_ref.peak(y, np.array([p["pc"]], np.int64), e)
    w = [(int(pk["word"][0]), c["sof"], c["eol"] and not c["t2"], 0)]
    if c["t2"]:
        t2 = dtof_ref.top2(y, pk, e)
        w.append((int(t2["word2"][0]), 0, c["eol"], 1))
    return w


def cfg_word(c):
    return (c["taps"] | (c["tdet"] << 32) | (c["mm"] << 64) | (c["off"] << 80) | (c["cs"] << 96) | (c["sof"] << 101)
            | (c["eol"] << 102) | (c["dbg"] << 103) | (c["t2"] << 104))


async def reset(d):
    d.rst.value = 1
    d.sc_valid.value = 0
    d.m_depth_tready.value = 0
    d.m_hist_tready.value = 0
    for _ in range(3):
        await RisingEdge(d.clk)
    d.rst.value = 0


async def run(dut, seed, npx, gap, dstall, hstall, check_period=False):
    rng = random.Random(seed)
    nrng = np.random.default_rng(seed)
    d = dut
    await reset(d)
    px = [make_pixel(rng, nrng) for _ in range(npx)]
    exp_w = [w for p in px for w in expected(p)]
    exp_h = [(int(p["h"][i]), int(i == p["B"] - 1)) for p in px if p["cfg"]["dbg"] for i in range(p["B"])]
    got_w, got_h, first_cyc = [], [], []
    cyc = [0]

    async def source():
        for p in px:
            d.sc_pc.value = p["pc"]
            d.sc_cfg.value = cfg_word(p["cfg"])
            d.sc_l.value = p["L"]
            G = p["B"] // 4
            g = 0
            while g < G:
                if gap and rng.random() < gap:
                    d.sc_valid.value = 0
                    await RisingEdge(d.clk)
                    continue
                d.sc_valid.value = 1
                d.sc_data.value = sum(int(p["h"][4 * g + l]) << (16 * l) for l in range(4))
                d.sc_first.value = int(g == 0)
                d.sc_last.value = int(g == G - 1)
                await RisingEdge(d.clk)
                if u(d.sc_ready):
                    if g == 0:
                        first_cyc.append(cyc[0])
                    g += 1
            d.sc_valid.value = 0

    async def sinks():
        pd = ph = None
        while len(got_w) < len(exp_w) or len(got_h) < len(exp_h):
            rd = int(not (dstall and rng.random() < dstall))
            rh = int(not (hstall and rng.random() < hstall))
            d.m_depth_tready.value = rd
            d.m_hist_tready.value = rh
            await RisingEdge(d.clk)
            cyc[0] += 1
            assert cyc[0] < 400 * (len(exp_w) + len(exp_h)) + 5000, "timeout"
            v = u(d.m_depth_tvalid)
            cur = (u(d.m_depth_tdata), u(d.m_depth_tuser), u(d.m_depth_tlast), u(d.m_depth_tsecond)) if v else None
            if pd is not None:
                assert v and cur == pd, "m_depth changed / dropped while stalled"
            pd = cur if (v and not rd) else None
            if v and rd:
                got_w.append(cur)
            vh = u(d.m_hist_tvalid)
            curh = (u(d.m_hist_tdata), u(d.m_hist_tlast)) if vh else None
            if ph is not None:
                assert vh and curh == ph, "m_hist changed / dropped while stalled"
            ph = curh if (vh and not rh) else None
            if vh and rh:
                got_h.append(curh)

    cocotb.start_soon(source())
    await sinks()
    for i, (g, e) in enumerate(zip(got_w, exp_w)):
        assert g == e, f"depth word {i}: got {[hex(x) for x in g]}, expected {[hex(x) for x in e]}"
    assert len(got_w) == len(exp_w)
    assert got_h == exp_h, "debug histogram mismatch"
    for _ in range(40):
        d.m_depth_tready.value = 1
        d.m_hist_tready.value = 1
        await RisingEdge(d.clk)
        assert not u(d.m_depth_tvalid) and not u(d.m_hist_tvalid), "extra output beat"
    if check_period:
        per = [first_cyc[i + 1] - first_cyc[i] - px[i]["B"] // 4 for i in range(len(px) - 1) if not px[i]["cfg"]["dbg"]]
        assert per and max(per) == 2 and min(per) == 2, f"scan overhead per pixel {min(per)}..{max(per)} (expected 2)"
    dut._log.info(f"seed {seed}: {npx} pixels, {len(got_w)} depth words ({sum(p['cfg']['t2'] for p in px)} top-2), "
                  f"{len(got_h)} hist beats checked")


@cocotb.test()
async def test_full_speed(dut):
    """No gaps, no back-pressure: back-to-back scans, acceptance period B/4 + 2 clk per pixel."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await run(dut, 1, 200, 0.0, 0.0, 0.0, check_period=True)


@cocotb.test()
async def test_gaps_and_backpressure(dut):
    """Random sc_valid gaps, m_axis_depth / m_axis_hist back-pressure at several rates."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    for s, (g, ds, hs) in enumerate([(0.3, 0.3, 0.3), (0.05, 0.8, 0.1), (0.7, 0.1, 0.9), (0.0, 0.95, 0.5)]):
        await run(dut, 10 + s, 120, g, ds, hs)


@cocotb.test()
async def test_credit_limit(dut):
    """Output FIFO full: depth TREADY almost always low with two-word pixels at L = 4 (credit for 2 words)."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await run(dut, 20, 80, 0.0, 0.98, 0.0)
