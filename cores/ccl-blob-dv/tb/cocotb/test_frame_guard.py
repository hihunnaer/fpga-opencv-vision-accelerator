"""Directed cocotb tests for rtl/frame_guard.sv (spec 2.1), MAX_W=64.

The DUT output stream is compared beat-by-beat with a transaction-level reference model of the guard
(`guard_model`) that uses golden/ccl_model.binarize and the configuration the DUT latched, which the
testbench records independently from the live register inputs in the cycle frame_start_pulse is high.
A small helper emulates the core's frame_done: it pulses frame_done a random number of cycles after
an eof or abort beat has been consumed at the guard output.
"""
from __future__ import annotations

import random

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge
from cocotb.utils import get_sim_time

from golden import ccl_model, stimgen

MAX_W = 64
ABORT = (0, 0, 0, 1)


def u(sig):
    """Unsigned value of a signal (LogicArray.to_unsigned(); 1-bit Logic via int())."""
    v = sig.value
    return v.to_unsigned() if hasattr(v, "to_unsigned") else int(v)


def clamp(v):
    return 1 if v == 0 else min(v, MAX_W)


def guard_model(beats, cfgs):
    """beats: list of (tdata, tuser, tlast); cfgs: latched configs in frame order.
    Returns (out_beats, n_framing_err_pulses, n_frames_started)."""
    out = []
    errs = 0
    starts = 0
    state = "IDLE"
    i = 0
    gx = gy = 0
    first = False
    cfg = None
    while i < len(beats):
        d, sof, last = beats[i]
        if state != "FRAME":
            if sof:
                if starts >= len(cfgs):
                    break  # DUT never started this frame
                cfg = cfgs[starts]
                starts += 1
                state, first, gx, gy = "FRAME", True, 0, 0
                continue  # SOF beat consumed in FRAME state
            if state == "IDLE":
                errs += 1
            i += 1
            continue
        W, H = clamp(cfg["w"]), clamp(cfg["h"])
        if sof and not first:
            out.append(ABORT)
            errs += 1
            state = "IDLE"
            continue  # not consumed
        if (gx == W - 1) != bool(last):
            out.append(ABORT)
            errs += 1
            state = "DROP"
            i += 1
            continue
        first = False
        bit = int(ccl_model.binarize(np.array([[d]], np.uint8), cfg["thresh"], cfg["pol"], cfg["mask"])[0, 0])
        eol = int(gx == W - 1)
        eof = int(eol and gy == H - 1)
        out.append((bit, eol, eof, 0))
        i += 1
        if eol:
            gx = 0
            if eof:
                gy = 0
                state = "IDLE"
            else:
                gy += 1
        else:
            gx += 1
    return out, errs, starts


def frame_beats(img):
    h, w = img.shape
    return [[int(img[y, x]), int(x == 0 and y == 0), int(x == w - 1)] for y in range(h) for x in range(w)]


class Harness:
    def __init__(self, dut, seed, p_valid=0.7, p_ready=0.7, cfg_chaos=0.0, wh_chaos=0.0, done_delay=(0, 12)):
        self.dut = dut
        self.rng = random.Random(seed)
        dut._log.info(f"harness seed={seed}")
        self.p_valid, self.p_ready = p_valid, p_ready
        self.cfg_chaos, self.wh_chaos = cfg_chaos, wh_chaos
        self.done_delay = done_delay
        self.out = []
        self.cfgs = []
        self.errs = 0
        self.starts = 0
        self.dones = 0
        self.outstanding = 0
        self.pending_done = []
        self.problems = []
        self.cur_cfg = None
        self.check_cfg = False

    async def start(self):
        d = self.dut
        cocotb.start_soon(Clock(d.clk, 10, unit="ns").start())
        d.rst.value = 1
        d.s_axis_tvalid.value = 0
        d.s_axis_tdata.value = 0
        d.s_axis_tuser.value = 0
        d.s_axis_tlast.value = 0
        d.o_ready.value = 0
        d.frame_done.value = 0
        d.reg_thresh.value = 127
        d.reg_polarity.value = 0
        d.reg_mask_mode.value = 0
        d.reg_morph_en.value = 0
        d.reg_min_area.value = 0
        d.reg_width.value = 64
        d.reg_height.value = 64
        for _ in range(3):
            await RisingEdge(d.clk)
        d.rst.value = 0
        cocotb.start_soon(self.monitor())

    def live_cfg(self):
        d = self.dut
        return dict(thresh=u(d.reg_thresh), pol=u(d.reg_polarity), mask=u(d.reg_mask_mode),
                    morph=u(d.reg_morph_en), min_area=u(d.reg_min_area),
                    w=u(d.reg_width), h=u(d.reg_height))

    async def monitor(self):
        """Output sink, event counters, frame_done emulation, config-register chaos."""
        d = self.dut
        rng = self.rng
        held = None
        cyc = 0
        while True:
            d.o_ready.value = 1 if rng.random() < self.p_ready else 0
            d.frame_done.value = 1 if (self.pending_done and self.pending_done[0] <= cyc) else 0
            if self.pending_done and self.pending_done[0] <= cyc:
                self.pending_done.pop(0)
            if rng.random() < self.cfg_chaos:
                d.reg_thresh.value = rng.randrange(256)
                d.reg_polarity.value = rng.randrange(2)
                d.reg_mask_mode.value = rng.randrange(2)
                d.reg_morph_en.value = rng.randrange(2)
                d.reg_min_area.value = rng.randrange(1 << 21)
            if rng.random() < self.wh_chaos:
                d.reg_width.value = rng.choice([0, 1, 2, 3, 5, 8, 100, 0xFFFF])
                d.reg_height.value = rng.choice([0, 1, 2, 3, 5, 8, 100])
            await RisingEdge(d.clk)
            cyc += 1
            # --- sample pre-edge values ---
            if u(d.frame_done):
                self.dones += 1
                self.outstanding -= 1
            if self.check_cfg:
                self.check_cfg = False
                c = self.cur_cfg
                got = (u(d.cfg_w), u(d.cfg_h), u(d.cfg_morph), u(d.cfg_min_area))
                exp = (clamp(c["w"]), clamp(c["h"]), c["morph"], c["min_area"])
                if got != exp:
                    self.problems.append(f"latched cfg {got} != {exp}")
            elif self.outstanding > 0 and self.cur_cfg is not None:
                c = self.cur_cfg
                if (u(d.cfg_w), u(d.cfg_h)) != (clamp(c["w"]), clamp(c["h"])):
                    self.problems.append("cfg_w/cfg_h changed while frame in flight")
            if u(d.frame_start_pulse):
                if self.outstanding != 0:
                    self.problems.append(f"frame started while {self.outstanding} frame(s) in flight")
                self.cur_cfg = self.live_cfg()
                self.cfgs.append(self.cur_cfg)
                self.starts += 1
                self.outstanding += 1
                self.check_cfg = True
            if u(d.framing_err_pulse):
                self.errs += 1
            if u(d.o_valid):
                beat = (u(d.o_bit), u(d.o_eol), u(d.o_eof), u(d.o_abort))
                if held is not None and beat != held:
                    self.problems.append(f"output beat changed under back-pressure {held}->{beat}")
                if u(d.o_ready):
                    held = None
                    self.out.append(beat)
                    if beat[2] or beat[3]:
                        lo, hi = self.done_delay
                        self.pending_done.append(cyc + rng.randint(lo, hi))
                else:
                    held = beat
            elif held is not None:
                self.problems.append("o_valid dropped under back-pressure")
                held = None

    async def send(self, items):
        """items: list of [tdata, tuser, tlast] or ('cfg', dict) to set W/H (and others) before the
        next beat is presented."""
        d = self.dut
        sent = []
        for it in items:
            if it[0] == "cfg":
                for k, v in it[1].items():
                    getattr(d, k).value = v
                continue
            while self.rng.random() > self.p_valid:
                d.s_axis_tvalid.value = 0
                await RisingEdge(d.clk)
            d.s_axis_tdata.value, d.s_axis_tuser.value, d.s_axis_tlast.value = it
            d.s_axis_tvalid.value = 1
            n = 0
            while True:
                await RisingEdge(d.clk)
                n += 1
                if u(d.s_axis_tready):
                    break
                if n > 5000:
                    raise AssertionError("source stuck (tready low for 5000 cycles)")
            sent.append(tuple(it))
        d.s_axis_tvalid.value = 0
        return sent

    async def run(self, items, tail=60):
        sent = await self.send(items)
        for _ in range(tail):
            await RisingEdge(self.dut.clk)
        exp, errs, starts = guard_model(sent, self.cfgs)
        tag = f"(frames started {self.starts})"
        if self.out != exp:
            n = next((i for i, (a, b) in enumerate(zip(self.out, exp)) if a != b), min(len(self.out), len(exp)))
            raise AssertionError(f"output mismatch at beat {n} {tag}: len got {len(self.out)} exp {len(exp)}; "
                                 f"got {self.out[n:n+4]} exp {exp[n:n+4]}")
        assert self.errs == errs, f"framing_err pulses {self.errs} != model {errs}"
        assert self.starts == starts, f"frame starts {self.starts} != model {starts}"
        assert not self.problems, self.problems[:5]
        npx = sum(1 for b in exp if not b[3])
        nab = sum(1 for b in exp if b[3])
        return dict(beats_in=len(sent), pixels=npx, aborts=nab, frames=starts, errs=errs)


def gray(rng, h, w, seed):
    if rng.random() < 0.3 and h >= 8 and w >= 8:
        m = stimgen.shape(rng.choice(list(stimgen.SHAPES)), h, w, seed)
        return (m * rng.randrange(128, 256)).astype(np.uint8)
    return np.random.default_rng(seed).integers(0, 256, (h, w)).astype(np.uint8)


def wh_item(h, w):
    return ("cfg", {"reg_width": w, "reg_height": h})


def log_summary(dut, name, r):
    dut._log.info(f"SUMMARY {name}: frames={r['frames']} beats_in={r['beats_in']} pixels_compared={r['pixels']} "
                  f"aborts={r['aborts']} framing_err_pulses={r['errs']} mismatches=0")


SIZES = [(1, 1), (1, 2), (2, 1), (2, 2), (1, 5), (5, 1), (1, 64), (64, 1), (3, 3), (7, 4), (64, 64)]


@cocotb.test()
async def test_clean_frames(dut):
    """Clean frames of edge and random sizes back-to-back, random valid gaps / ready, config registers
    changing randomly every few cycles (including mid-frame: latching must hide that)."""
    hn = Harness(dut, 11, p_valid=0.7, p_ready=0.7, cfg_chaos=0.15)
    await hn.start()
    rng = random.Random(11)
    items = []
    sizes = SIZES * 2 + [(rng.randrange(1, 65), rng.randrange(1, 65)) for _ in range(40)]
    for (h, w) in sizes:
        items.append(wh_item(h, w))
        items += frame_beats(gray(rng, h, w, rng.randrange(1 << 30)))
    r = await hn.run(items)
    assert r["aborts"] == 0 and r["errs"] == 0 and r["frames"] == len(sizes)
    log_summary(dut, "test_clean_frames", r)


@cocotb.test()
async def test_full_rate(dut):
    """valid/ready always high and frame_done immediate: checks no bubbles inside a frame."""
    hn = Harness(dut, 12, p_valid=1.0, p_ready=1.0, done_delay=(0, 0))
    await hn.start()
    rng = random.Random(12)
    items = []
    for (h, w) in [(64, 64), (2, 2), (1, 1), (64, 64)]:
        items.append(wh_item(h, w))
        items += frame_beats(gray(rng, h, w, rng.randrange(1 << 30)))
    t0 = get_sim_time("ns")
    r = await hn.run(items, tail=2)
    cycles = int(get_sim_time("ns") - t0) // 10 - 2
    assert r["aborts"] == 0 and r["frames"] == 4
    # one pixel per clock inside a frame; a few cycles per frame for frame_done + SOF arm
    assert cycles <= r["beats_in"] + 8 * r["frames"], f"bubbles: {cycles} cycles for {r['beats_in']} beats"
    dut._log.info(f"full rate: {r['beats_in']} beats in {cycles} cycles")
    log_summary(dut, "test_full_rate", r)


def corrupt(rng, beats, h, w, kind):
    """Return a corrupted copy of a frame's beat list."""
    b = [list(x) for x in beats]
    n = len(b)
    if kind == "early_eol" and w >= 2:
        cands = [i for i in range(n) if i % w != w - 1]
        b[rng.choice(cands)][2] = 1
    elif kind == "late_eol":
        cands = [i for i in range(n) if i % w == w - 1]
        b[rng.choice(cands)][2] = 0
    elif kind == "mid_sof" and n >= 2:
        k = rng.randrange(1, n)
        if rng.random() < 0.5:
            b = b[:k]                     # truncated frame: next frame's SOF arrives mid-frame
        else:
            b[k][1] = 1                   # SOF flag on a mid-frame pixel
    elif kind == "stray":
        b = [[rng.randrange(256), 0, rng.randrange(2)] for _ in range(rng.randrange(1, 6))]
    elif kind == "no_sof":
        b[0][1] = 0
    return b


@cocotb.test()
@cocotb.parametrize(mix=[(0.7, 0.7), (1.0, 1.0), (0.4, 1.0), (1.0, 0.3)])
async def test_framing_errors(dut, mix):
    """Mix of clean frames and every framing error kind: early EOL, late EOL, mid-frame SOF (truncated
    frame and SOF flag on a pixel), stray beats between frames, frame without SOF.
    mix = (p_valid, p_ready)."""
    kinds = ["early_eol", "late_eol", "mid_sof", "stray", "no_sof", None, None]
    pv, pr = mix
    seed = int(pv * 10) * 100 + int(pr * 10)
    hn = Harness(dut, seed, p_valid=pv, p_ready=pr, cfg_chaos=0.05)
    await hn.start()
    rng = random.Random(seed)
    items = []
    counts = {}
    for _ in range(100):
        h = rng.choice([1, 2, 3, rng.randrange(1, 17)])
        w = rng.choice([1, 2, 3, rng.randrange(1, 65)])
        items.append(wh_item(h, w))
        fb = frame_beats(gray(rng, h, w, rng.randrange(1 << 30)))
        kind = rng.choice(kinds)
        counts[kind] = counts.get(kind, 0) + 1
        items += corrupt(rng, fb, h, w, kind) if kind else fb
    # always end with a clean frame
    items.append(wh_item(4, 4))
    items += frame_beats(gray(rng, 4, 4, 1))
    r = await hn.run(items)
    assert r["aborts"] > 0 and r["errs"] > 0
    dut._log.info(f"injected: {counts}")
    log_summary(dut, f"test_framing_errors[{pv},{pr}]", r)


@cocotb.test()
async def test_width_chaos(dut):
    """WIDTH/HEIGHT registers changing at random times (including 0 and > MAX_W, which are clamped
    to 1..MAX_W), so frames are often mis-sized: the model decides the expected aborts."""
    hn = Harness(dut, 13, p_valid=0.8, p_ready=0.8, cfg_chaos=0.1, wh_chaos=0.02)
    await hn.start()
    rng = random.Random(13)
    items = []
    for _ in range(80):
        h = rng.choice([1, 2, 3, 5, 8])
        w = rng.choice([1, 2, 3, 5, 8, 64])
        items += frame_beats(gray(rng, h, w, rng.randrange(1 << 30)))
    r = await hn.run(items)
    log_summary(dut, "test_width_chaos", r)


@cocotb.test()
async def test_sof_waits_for_frame_done(dut):
    """Long frame_done delay: the next SOF must wait (tready=0) until frame_done; stray beats sent
    between frames while the previous frame is still in flight are consumed and flagged."""
    hn = Harness(dut, 14, p_valid=1.0, p_ready=1.0, done_delay=(50, 80))
    await hn.start()
    rng = random.Random(14)
    items = []
    for i in range(10):
        h, w = rng.choice([(1, 1), (2, 2), (3, 5)])
        items.append(wh_item(h, w))
        if i % 2:
            items += [[5, 0, 0], [6, 0, 1]]
        items += frame_beats(gray(rng, h, w, rng.randrange(1 << 30)))
    r = await hn.run(items, tail=200)
    assert r["frames"] == 10 and r["errs"] == 10
    log_summary(dut, "test_sof_waits_for_frame_done", r)
