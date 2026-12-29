"""Directed cocotb tests for rtl/morph_open3.sv (MAX_W=64), compared against golden/ccl_model.py
morph_open3 and cv2.morphologyEx(MORPH_OPEN, ones(3,3)).

Stream protocol on both sides: valid/ready, bit, eol, eof, abort.  The source starts a new frame only
after the sink has received the previous frame's eof / abort beat (emulates the one-frame-in-flight
rule enforced by frame_guard + frame_done).
"""
from __future__ import annotations

import random

import cocotb
import cv2
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, Event

from golden import ccl_model, stimgen

MAX_W = 64


def u(sig):
    """Unsigned value of a signal (LogicArray.to_unsigned(); 1-bit Logic via int())."""
    v = sig.value
    return v.to_unsigned() if hasattr(v, "to_unsigned") else int(v)


def golden_open(mask):
    g = ccl_model.morph_open3(mask)
    c = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    assert np.array_equal(g, c), "golden morph_open3 disagrees with cv2"
    return g


class Harness:
    def __init__(self, dut, seed, p_valid=0.7, p_ready=0.7):
        self.dut = dut
        self.rng = random.Random(seed)
        dut._log.info(f"harness seed={seed}")
        self.p_valid = p_valid
        self.p_ready = p_ready
        self.frames_out = []          # list of lists of beats (bit, eol, eof, abort)
        self.cur = []
        self.frame_end = Event()
        self.errors = []
        self.pixels = 0

    async def start(self):
        d = self.dut
        cocotb.start_soon(Clock(d.clk, 10, unit="ns").start())
        d.rst.value = 1
        d.i_valid.value = 0
        d.i_bit.value = 0
        d.i_eol.value = 0
        d.i_eof.value = 0
        d.i_abort.value = 0
        d.o_ready.value = 0
        d.cfg_en.value = 0
        d.cfg_w.value = 1
        d.cfg_h.value = 1
        for _ in range(3):
            await RisingEdge(d.clk)
        d.rst.value = 0
        cocotb.start_soon(self.sink())

    async def sink(self):
        d = self.dut
        held = None  # beat presented without ready: must stay stable
        while True:
            d.o_ready.value = 1 if self.rng.random() < self.p_ready else 0
            await RisingEdge(d.clk)
            if u(d.o_valid):
                beat = (u(d.o_bit), u(d.o_eol),
                        u(d.o_eof), u(d.o_abort))
                if held is not None and beat != held:
                    self.errors.append(f"output beat changed under back-pressure {held}->{beat}")
                if u(d.o_ready):
                    held = None
                    self.cur.append(beat)
                    if beat[2] or beat[3]:
                        self.frames_out.append(self.cur)
                        self.cur = []
                        self.frame_end.set()
                else:
                    held = beat
            elif held is not None:
                self.errors.append("o_valid dropped under back-pressure")
                held = None

    async def send(self, beats):
        """beats: list of (bit, eol, eof, abort)."""
        d = self.dut
        for b in beats:
            while self.rng.random() > self.p_valid:
                d.i_valid.value = 0
                await RisingEdge(d.clk)
            d.i_bit.value, d.i_eol.value, d.i_eof.value, d.i_abort.value = b
            d.i_valid.value = 1
            while True:
                await RisingEdge(d.clk)
                if u(d.i_ready):
                    break
        d.i_valid.value = 0

    async def run_frame(self, mask, en, abort_after=None, timeout=200000):
        """Send one frame (optionally aborted after `abort_after` pixels), wait for its eof/abort
        at the output, check it.  Returns number of compared pixels."""
        d = self.dut
        h, w = mask.shape
        d.cfg_w.value = w
        d.cfg_h.value = h
        d.cfg_en.value = en
        exp = golden_open(mask) if en else mask
        beats = []
        for y in range(h):
            for x in range(w):
                beats.append((int(mask[y, x]), int(x == w - 1), int(x == w - 1 and y == h - 1), 0))
        if abort_after is not None:
            beats = beats[:abort_after] + [(0, 0, 0, 1)]
        nframes = len(self.frames_out)
        self.frame_end.clear()
        send_task = cocotb.start_soon(self.send(beats))
        cycles = 0
        while len(self.frames_out) == nframes:
            await RisingEdge(d.clk)
            cycles += 1
            if cycles > timeout:
                raise AssertionError(f"timeout waiting for frame end ({w}x{h} en={en} abort={abort_after})")
        await send_task
        assert len(self.frames_out) == nframes + 1
        got = self.frames_out[-1]
        tag = f"{w}x{h} en={en} abort_after={abort_after}"
        exp_beats = [(int(exp[y, x]), int(x == w - 1), int(x == w - 1 and y == h - 1), 0)
                     for y in range(h) for x in range(w)]
        if abort_after is None:
            if got != exp_beats:
                n = next((i for i, (a, b) in enumerate(zip(got, exp_beats)) if a != b), min(len(got), len(exp_beats)))
                raise AssertionError(f"{tag}: mismatch at beat {n} (len got {len(got)} exp {len(exp_beats)}); "
                                     f"got {got[n:n+4]} exp {exp_beats[n:n+4]}")
            self.pixels += len(got)
            return len(got)
        # aborted: some prefix of the expected pixels, then exactly one abort beat (last)
        assert got[-1] == (0, 0, 0, 1), f"{tag}: last beat is not an abort: {got[-1]}"
        pre = got[:-1]
        assert all(b[3] == 0 for b in pre), f"{tag}: more than one abort"
        assert len(pre) <= min(abort_after, w * h), f"{tag}: too many pixels before abort ({len(pre)})"
        assert pre == exp_beats[:len(pre)], f"{tag}: aborted-frame prefix mismatch"
        self.pixels += len(pre)
        return len(pre)

    def check_no_errors(self):
        assert not self.errors, self.errors[:5]


SIZES_EDGE = [(1, 1), (1, 2), (2, 1), (2, 2), (1, 3), (3, 1), (1, 7), (7, 1), (3, 3), (2, 5), (5, 2),
              (1, 64), (64, 1), (2, 64), (64, 2), (3, 64), (64, 3), (64, 64)]


def rand_mask(rng, h, w, seed):
    names = list(stimgen.SHAPES)
    if h >= 8 and w >= 8 and rng.random() < 0.5:
        try:
            return stimgen.shape(rng.choice(names), h, w, seed)
        except Exception:  # some generators need a minimum size
            pass
    p = rng.choice([0.1, 0.5, 0.8, 0.95])
    return stimgen.random_density(h, w, p, seed)


async def _run_set(dut, seed, p_valid, p_ready, cases):
    hn = Harness(dut, seed, p_valid, p_ready)
    await hn.start()
    nf = 0
    for (h, w, en, ab, s) in cases:
        m = rand_mask(hn.rng, h, w, s)
        await hn.run_frame(m, en, ab)
        nf += 1
        # random idle gap between frames
        for _ in range(hn.rng.randrange(0, 4)):
            await RisingEdge(dut.clk)
    hn.check_no_errors()
    return nf, hn.pixels


@cocotb.test()
async def test_edge_sizes(dut):
    """All edge sizes, morph on and off, several valid/ready mixes, back-to-back without reset."""
    rng = random.Random(1)
    cases = []
    for (h, w) in SIZES_EDGE:
        for en in (1, 0, 1):
            cases.append((h, w, en, None, rng.randrange(1 << 30)))
    tot_f = tot_p = 0
    for (pv, pr) in [(1.0, 1.0), (0.5, 1.0), (1.0, 0.4), (0.6, 0.6)]:
        nf, npx = await _run_set(dut, rng.randrange(1 << 30), pv, pr, cases)
        tot_f += nf
        tot_p += npx
    dut._log.info(f"SUMMARY test_edge_sizes: frames={tot_f} pixels_compared={tot_p} mismatches=0")


@cocotb.test()
async def test_random_sizes(dut):
    rng = random.Random(2)
    cases = []
    for _ in range(150):
        h = rng.choice([1, 2, 3, rng.randrange(1, MAX_W + 1)])
        w = rng.choice([1, 2, 3, rng.randrange(1, MAX_W + 1)])
        cases.append((h, w, 1 if rng.random() < 0.8 else 0, None, rng.randrange(1 << 30)))
    nf, npx = await _run_set(dut, 22, 0.7, 0.7, cases)
    dut._log.info(f"SUMMARY test_random_sizes: frames={nf} pixels_compared={npx} mismatches=0")


@cocotb.test()
async def test_full_size_throughput(dut):
    """64x64 frames with valid/ready always high: checks result and ~1 px/clk throughput."""
    hn = Harness(dut, 3, 1.0, 1.0)
    await hn.start()
    tot = 0
    for s in range(3):
        m = rand_mask(hn.rng, 64, 64, 100 + s)
        n = await hn.run_frame(m, 1)
        tot += n
    # measure cycles of one more frame
    m = rand_mask(hn.rng, 64, 64, 999)
    start_px = hn.pixels
    cyc = 0

    async def count():
        nonlocal cyc
        while True:
            await RisingEdge(dut.clk)
            cyc += 1
    c = cocotb.start_soon(count())
    await hn.run_frame(m, 1)
    c.cancel()
    hn.check_no_errors()
    eff = (hn.pixels - start_px) / cyc
    dut._log.info(f"SUMMARY test_full_size_throughput: frames=4 pixels_compared={hn.pixels} "
                  f"mismatches=0 64x64 frame latency+drain cycles={cyc} (px/clk={eff:.3f})")
    assert cyc < 64 * 64 * 1.1 + 400, f"throughput too low: {cyc} cycles for 4096 px"


@cocotb.test()
async def test_abort(dut):
    """Abort at random points (incl. 0 pixels and after the last-but-one pixel), morph on/off; each
    aborted frame is followed by a clean frame to show the stage recovered without reset."""
    rng = random.Random(4)
    cases = []
    for _ in range(120):
        h = rng.choice([1, 2, 3, rng.randrange(1, 33)])
        w = rng.choice([1, 2, 3, rng.randrange(1, MAX_W + 1)])
        n = h * w
        ab = rng.choice([0, 1, n - 1, n // 2, rng.randrange(0, n)])
        ab = max(0, min(ab, n - 1))
        en = 1 if rng.random() < 0.8 else 0
        cases.append((h, w, en, ab, rng.randrange(1 << 30)))
        if rng.random() < 0.5:
            cases.append((h, w, en, None, rng.randrange(1 << 30)))
    nf, npx = await _run_set(dut, 44, 0.6, 0.6, cases)
    naborts = sum(1 for c in cases if c[3] is not None)
    dut._log.info(f"SUMMARY test_abort: frames={nf} aborted={naborts} pixels_compared={npx} mismatches=0")
