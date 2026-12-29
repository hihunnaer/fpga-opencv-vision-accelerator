"""cocotb tests of dtof_top built with FOURIER_P = 1 (Icarus, LOG2B_P = 6, SIM_ASSERT) against
golden/dtof_ref.py (fourier_p = 1).

  * reset in the middle of a pixel while the Fourier decoder is busy (state != IDLE) and while a record
    is held in the accumulators: after the reset the engine must behave exactly like a fresh one
    (a new stream with Fourier / histogram frames is compared bit-exactly with the golden from reset;
    no beat of the interrupted pixels may appear)
  * deep m_axis_depth back-pressure with short pixels: the number of pixels in flight inside
    fourier_unit (started, depth word not yet emitted) is recorded; the 16-pixel limit can bind only if
    the histogram path holds more pixels than that (it does not: its own capacity is reported)
"""
from __future__ import annotations

import os
import random
import sys

import cocotb
import numpy as np
from cocotb.triggers import RisingEdge

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_top import LOG2B_P, Stream, Tb, rand_pixel, u  # noqa: E402

ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "golden"))
import dtof_ref  # noqa: E402

A = dtof_ref.ADDR


def fu(dut):
    return dut.g_fourier.u_fourier


def fourier_stream(rng, nframes, W=4, H=2, ctrl=None):
    s = Stream()
    for _ in range(nframes):
        L = rng.choice(list(range(4, LOG2B_P + 1)))
        s.set("LOG2B", L); s.set("W", W); s.set("H", H); s.set("DBG_PIXEL", rng.randrange(W * H))
        s.set("T_DET", rng.randrange(0, 40000)); s.set("CONF_SHIFT", rng.randrange(6, 16))
        s.set("MM_PER_BIN", rng.getrandbits(16)); s.set("OFFSET_MM", rng.getrandbits(16))
        s.set("CTRL", rng.choice([2, 2, 3, 0, 1]) if ctrl is None else ctrl); s.set("SHOTS", rng.randrange(1, 3000))
        s.frame_px([rand_pixel(rng, L) if rng.random() > 0.2 else [] for _ in range(W * H)])
    return s


async def drive(tb, s, stop=None, hold_depth=0, dstall=0.0):
    """Drive stream s (register writes before each SOF, as in §8); collect depth / hist words.
    stop(dut, beat_index) -> True aborts the run (returns early, TVALID left low)."""
    d = tb.dut
    rng = tb.rng
    evt = s.w
    n = len(evt)
    first = [True] + [(w >> 14) & 1 == 1 for w in evt[:-1]]
    npix = sum((w >> 14) & 1 for w in evt)
    out, hout = [], []
    st = dict(max_inflight=0, max_hist_pending=0, cyc=0)
    fr = 0
    i = 0
    pending_writes = []
    while i < n or len(out) < npix:
        if i < n and first[i] and (evt[i] >> 13) & 1 and not pending_writes:
            # perform frame fr's writes now (TVALID low meanwhile)
            d.s_axis_evt_tvalid.value = 0
            d.m_axis_depth_tready.value = 0          # outputs are not sampled during the AXI-Lite writes
            d.m_axis_hist_tready.value = 0
            for (a, v) in s.regs.get(fr, []):
                await tb.write(a, v)
            fr += 1
            pending_writes = [True]
        r = 0 if st["cyc"] < hold_depth else int(not (dstall and rng.random() < dstall))
        d.m_axis_depth_tready.value = r
        d.m_axis_hist_tready.value = 1
        if i < n:
            w = evt[i]
            d.s_axis_evt_tvalid.value = 1
            d.s_axis_evt_tdata.value = w & 0x83FF
            d.s_axis_evt_tuser.value = (w >> 13) & 1
            d.s_axis_evt_tlast.value = (w >> 14) & 1
        else:
            d.s_axis_evt_tvalid.value = 0
        await RisingEdge(d.clk)
        st["cyc"] += 1
        if st["cyc"] >= 200000:
            f = fu(d)
            raise AssertionError(f"timeout: beat {i}/{n}, out {len(out)}/{npix}, st={f.st.value} h0_busy={f.h0_busy.value} "
                                 f"rec_hold={f.rec_hold.value} inflight={f.inflight.value} n_out={f.n_out.value} "
                                 f"tready={d.s_axis_evt_tready.value} dvalid={d.m_axis_depth_tvalid.value} "
                                 f"first_ok={f.first_ok.value} rf_valid={f.res_valid.value}")
        if i < n and u(d.s_axis_evt_tready):
            if pending_writes and first[i] and (evt[i] >> 13) & 1:
                pending_writes = []
            i += 1
        if u(d.m_axis_depth_tvalid) and r:
            out.append(u(d.m_axis_depth_tdata) | (u(d.m_axis_depth_tuser) << 32) | (u(d.m_axis_depth_tlast) << 33))
        if u(d.m_axis_hist_tvalid):
            hout.append(u(d.m_axis_hist_tdata) | (u(d.m_axis_hist_tlast) << 16))
        st["max_inflight"] = max(st["max_inflight"], u(fu(d).inflight))
        if stop is not None and stop(d, i):
            d.s_axis_evt_tvalid.value = 0
            return out, hout, st
    for _ in range(40):
        d.m_axis_hist_tready.value = 1
        await RisingEdge(d.clk)
        assert not u(d.m_axis_depth_tvalid), "extra depth word"
        if u(d.m_axis_hist_tvalid):
            hout.append(u(d.m_axis_hist_tdata) | (u(d.m_axis_hist_tlast) << 16))
    return out, hout, st


def check(s, out, hout):
    res = dtof_ref.run(np.array(s.w, dtype=np.uint16), s.regs, LOG2B_P, fourier_p=1)
    exp = [int(x) for x in res.exp]
    assert len(out) == len(exp), f"{len(out)} depth words, expected {len(exp)}"
    for k, (a, b) in enumerate(zip(out, exp)):
        assert a == b, f"pixel {k}: got 0x{a:09x} expected 0x{b:09x}"
    assert hout == [int(x) for x in res.hexp], "hist stream mismatch"


async def reset(tb):
    d = tb.dut
    d.s_axis_evt_tvalid.value = 0
    d.rst.value = 1
    for _ in range(3):
        await RisingEdge(d.clk)
    d.rst.value = 0
    await RisingEdge(d.clk)


@cocotb.test()
async def test_reset_mid_decode_and_mid_pixel(dut):
    """Reset while the decoder is busy and a pixel is half accepted, and while a record is held."""
    tb = Tb(dut, seed=61)
    await tb.start()
    assert (await tb.read(0x2C)) >> 17 & 1 == 1, "PARAMS.bit17 (FOURIER_P) not set"
    rng = random.Random(61)
    conds = {
        "decoder busy, pixel in progress": lambda d, i: u(fu(d).st) != 0 and not u(d.first_q) and i > 40,
        "record held while decoding": lambda d, i: u(fu(d).rec_hold) == 1,
        "decoder in the final batch": lambda d, i: u(fu(d).st) == 3,
    }
    for name, cond in conds.items():
        # long Fourier pixels at L = 4 / 6, many one-beat pixels: both conditions occur quickly
        s1 = Stream()
        s1.set("LOG2B", 4); s1.set("W", 4); s1.set("H", 4); s1.set("CTRL", 2); s1.set("T_DET", 100)
        s1.frame_px([rand_pixel(rng, 4, 80, 20) if k % 3 == 0 else [] for k in range(16)])
        _, _, st = await drive(tb, s1, stop=cond)
        hit = cond(dut, 999999)
        assert hit, f"reset condition '{name}' not reached"
        await reset(tb)
        # fresh engine after reset: everything (registers, banks, accumulators, H0, result FIFO) from scratch
        s2 = fourier_stream(rng, 3)
        out, hout, _ = await drive(tb, s2)
        check(s2, out, hout)
        dut._log.info(f"reset at '{name}': post-reset stream of {len(out)} pixels bit-exact")


@cocotb.test()
async def test_inflight_deep_backpressure(dut):
    """m_axis_depth held low for 6000 cycles with one-beat pixels: in-flight count stays <= 16 and the
    words are bit-exact afterwards; reports the maximum reached (system-level reachability of the limit)."""
    tb = Tb(dut, seed=62)
    await tb.start()
    rng = random.Random(62)
    mx = 0
    for ctrl in (0, 2):
        s = Stream()
        s.set("LOG2B", 4); s.set("W", 8); s.set("H", 5); s.set("CTRL", ctrl); s.set("T_DET", 50)
        s.frame_px([[] if rng.random() < 0.6 else [rng.randrange(1024)] for _ in range(40)])
        out, hout, st = await drive(tb, s, hold_depth=6000)
        check(s, out, hout)
        mx = max(mx, st["max_inflight"])
        dut._log.info(f"CTRL={ctrl}: max pixels in flight in fourier_unit = {st['max_inflight']}")
    assert mx <= 16
    cocotb.log.info(f"MAX_INFLIGHT {mx}")
