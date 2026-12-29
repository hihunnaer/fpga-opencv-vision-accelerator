"""cocotb tests of dtof_top (Icarus, LOG2B_P = 6, small frames) against golden/dtof_ref.py.

Each stream test drives s_axis_evt (optional random TVALID gaps), performs the per-frame register
writes with the §8 timing (after SOF f-1 accepted, before SOF f offered) using a selectable AW/W
ordering, collects m_axis_depth / m_axis_hist with optional random TREADY stalls, and compares the
collected words bit-exactly with the golden model. Register-level tests check the AXI4-Lite slave,
shadow timing, counters and sticky error flags.
"""
from __future__ import annotations

import os
import random
import sys

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import Event, RisingEdge, Timer

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "golden"))
import dtof_ref  # noqa: E402

LOG2B_P = int(os.environ.get("TOP_LOG2B_P", "6"))
HP, TL, SF = 1 << 15, 1 << 14, 1 << 13
A = dtof_ref.ADDR
R_ID, R_VER, R_PARAMS = 0x00, 0x04, 0x2C
R_FRAMES, R_PHOT, R_SAT, R_STALL, R_ERR, R_CLR, R_PIX = 0x40, 0x44, 0x48, 0x4C, 0x50, 0x54, 0x58


# ------------------------------------------------------------------------------ helpers
def u(sig):
    v = sig.value
    return v.to_unsigned() if hasattr(v, "to_unsigned") else int(v)


class Tb:
    def __init__(self, dut, seed=1):
        self.dut = dut
        self.rng = random.Random(seed)
        self.awmode = "sim"         # sim | aw_first | w_first | random
        self.axil_lock = None

    async def start(self):
        d = self.dut
        cocotb.start_soon(Clock(d.clk, 10, unit="ns").start())
        d.rst.value = 1
        for s in (d.s_axil_awvalid, d.s_axil_wvalid, d.s_axil_bready, d.s_axil_arvalid, d.s_axil_rready,
                  d.s_axis_evt_tvalid, d.s_axis_evt_tuser, d.s_axis_evt_tlast, d.m_axis_depth_tready,
                  d.m_axis_hist_tready):
            s.value = 0
        d.s_axil_awaddr.value = 0
        d.s_axil_araddr.value = 0
        d.s_axil_wdata.value = 0
        d.s_axil_wstrb.value = 0xF
        d.s_axis_evt_tdata.value = 0
        for _ in range(4):
            await RisingEdge(d.clk)
        d.rst.value = 0
        await RisingEdge(d.clk)

    # ---------------------------------------------------------------- AXI4-Lite master
    async def write(self, addr, data, mode=None, strb=0xF):
        d = self.dut
        mode = mode or self.awmode
        if mode == "random":
            mode = self.rng.choice(["sim", "aw_first", "w_first"])
        dly = self.rng.randint(1, 3)
        aw_at = dly if mode == "w_first" else 0
        w_at = dly if mode == "aw_first" else 0
        aw_done = w_done = False
        t = 0
        while not (aw_done and w_done):
            d.s_axil_awvalid.value = int(not aw_done and t >= aw_at)
            d.s_axil_awaddr.value = addr
            d.s_axil_wvalid.value = int(not w_done and t >= w_at)
            d.s_axil_wdata.value = data
            d.s_axil_wstrb.value = strb
            await RisingEdge(d.clk)
            if u(d.s_axil_awvalid) and u(d.s_axil_awready):
                aw_done = True
            if u(d.s_axil_wvalid) and u(d.s_axil_wready):
                w_done = True
            t += 1
        d.s_axil_awvalid.value = 0
        d.s_axil_wvalid.value = 0
        d.s_axil_bready.value = 1
        n = 0
        while True:
            await RisingEdge(d.clk)
            n += 1
            assert n < 50, "no B response"
            if u(d.s_axil_bvalid) and u(d.s_axil_bready):
                assert u(d.s_axil_bresp) == 0
                break
        d.s_axil_bready.value = 0

    async def read(self, addr):
        d = self.dut
        d.s_axil_arvalid.value = 1
        d.s_axil_araddr.value = addr
        while True:
            await RisingEdge(d.clk)
            if u(d.s_axil_arready):
                break
        d.s_axil_arvalid.value = 0
        d.s_axil_rready.value = 1
        n = 0
        while True:
            await RisingEdge(d.clk)
            n += 1
            assert n < 50, "no R response"
            if u(d.s_axil_rvalid):
                v = u(d.s_axil_rdata)
                assert u(d.s_axil_rresp) == 0
                break
        d.s_axil_rready.value = 0
        return v


class Stream:
    def __init__(self):
        self.w = []
        self.regs = {}
        self.frame = -1

    def set(self, name, v):
        addr = A[name] if isinstance(name, str) else name
        self.regs.setdefault(self.frame + 1, []).append((addr, v & 0xFFFFFFFF))

    def pixel(self, tdcs=(), sof=False, tail_empty=False, sof_beat=None):
        beats = [HP | (int(t) & 0x3FF) for t in tdcs]
        if tail_empty or not beats:
            beats.append(0)
        beats[-1] |= TL
        if sof:
            beats[0] |= SF
            self.frame += 1
        if sof_beat is not None:
            beats[sof_beat] |= SF
        self.w.extend(beats)

    def frame_px(self, pixels):
        for i, t in enumerate(pixels):
            self.pixel(t, sof=(i == 0))


def rand_pixel(rng, L, n_sig=None, n_bg=None):
    B = 1 << L
    c = rng.randrange(B)
    n_sig = rng.randrange(0, 60) if n_sig is None else n_sig
    n_bg = rng.randrange(0, 30) if n_bg is None else n_bg
    bins = [min(max(int(round(rng.gauss(c, 1.0))), 0), B - 1) for _ in range(n_sig)]
    bins += [rng.randrange(B) for _ in range(n_bg)]
    rng.shuffle(bins)
    sh = 10 - L
    return [(b << sh) | rng.randrange(1 << sh) for b in bins]


def rand_frames(rng, nframes, W=4, H=2, Ls=None, regs_random=True, coates=False):
    s = Stream()
    Ls = Ls or list(range(4, LOG2B_P + 1))
    for _ in range(nframes):
        L = rng.choice(Ls)
        s.set("LOG2B", L); s.set("W", W); s.set("H", H)
        s.set("DBG_PIXEL", rng.randrange(W * H + 1))
        if regs_random:
            s.set("TAPS", rng.getrandbits(32)); s.set("T_DET", rng.randrange(0, 3000))
            s.set("MM_PER_BIN", rng.getrandbits(16)); s.set("OFFSET_MM", rng.getrandbits(16))
            s.set("CONF_SHIFT", rng.randrange(32))
        if coates:                       # spec §4.2a: Coates on/off per frame, small and large N
            s.set("CTRL", int(rng.random() < 0.75)); s.set("SHOTS", rng.choice([rng.randrange(0, 40), rng.randrange(40, 3000), 65535]))
        s.frame_px([rand_pixel(rng, L) if rng.random() > 0.1 else [] for _ in range(W * H)])
    return s


async def run_stream(tb: Tb, s: Stream, gap=0.0, dstall=0.0, hstall=0.0, hold_depth=0, check=True):
    """Drive the stream with the §8 register-write timing; returns (depth words, hist words, stats)."""
    d = tb.dut
    rng = tb.rng
    evt = s.w
    n = len(evt)
    first = [True] + [(w >> 14) & 1 == 1 for w in evt[:-1]]
    sof_frame = [-1] * n
    f = 0
    for i, w in enumerate(evt):
        if first[i] and (w >> 13) & 1:
            sof_frame[i] = f
            f += 1
    n_frames = f
    npix = sum((w >> 14) & 1 for w in evt)
    st = dict(sof_accepted=0, writes_done=-1, stall=0, cycles=0)
    ev_sof = Event()
    out, hout = [], []
    done = Event()

    async def writer():
        for fr in range(n_frames + 1):
            while st["sof_accepted"] < fr:       # frame fr writes: after SOF fr-1 was accepted
                ev_sof.clear()
                await ev_sof.wait()
            for _ in range(rng.randrange(0, 20) if gap else 0):
                await RisingEdge(d.clk)
            for (a, v) in s.regs.get(fr, []):
                await tb.write(a, v)
            st["writes_done"] = fr

    async def source():
        i = 0
        while i < n:
            if sof_frame[i] >= 0:
                while st["writes_done"] < sof_frame[i]:
                    d.s_axis_evt_tvalid.value = 0
                    await RisingEdge(d.clk)
            if gap and rng.random() < gap:
                d.s_axis_evt_tvalid.value = 0
                await RisingEdge(d.clk)
                continue
            w = evt[i]
            d.s_axis_evt_tvalid.value = 1
            d.s_axis_evt_tdata.value = w & 0x83FF
            d.s_axis_evt_tuser.value = (w >> 13) & 1
            d.s_axis_evt_tlast.value = (w >> 14) & 1
            while True:
                await RisingEdge(d.clk)
                if u(d.s_axis_evt_tready):
                    break
                st["stall"] += 1
            if sof_frame[i] >= 0:
                st["sof_accepted"] += 1
                ev_sof.set()
            i += 1
        d.s_axis_evt_tvalid.value = 0

    async def sink():
        cyc = 0
        prev = None
        while len(out) < npix:
            cyc += 1
            r = 0 if cyc < hold_depth else int(not (dstall and rng.random() < dstall))
            d.m_axis_depth_tready.value = r
            d.m_axis_hist_tready.value = int(not (hstall and rng.random() < hstall))
            await RisingEdge(d.clk)
            v = u(d.m_axis_depth_tvalid)
            word = 0
            if v:
                word = u(d.m_axis_depth_tdata) | (u(d.m_axis_depth_tuser) << 32) | (u(d.m_axis_depth_tlast) << 33)
            if prev is not None:
                assert v and word == prev, "m_axis_depth changed while stalled"
            prev = word if (v and not r) else None
            if v and r:
                out.append(word)
            if u(d.m_axis_hist_tvalid) and u(d.m_axis_hist_tready):
                hout.append(u(d.m_axis_hist_tdata) | (u(d.m_axis_hist_tlast) << 16))
            assert cyc < 400000, "timeout waiting for depth words"
        for _ in range(20):
            d.m_axis_hist_tready.value = 1
            await RisingEdge(d.clk)
            if u(d.m_axis_hist_tvalid):
                hout.append(u(d.m_axis_hist_tdata) | (u(d.m_axis_hist_tlast) << 16))
        done.set()

    cocotb.start_soon(writer())
    cocotb.start_soon(source())
    cocotb.start_soon(sink())
    await done.wait()
    if check:
        res = dtof_ref.run(np.array(evt, dtype=np.uint16), s.regs, LOG2B_P)
        exp = [int(x) for x in res.exp]
        hexp = [int(x) for x in res.hexp]
        assert len(out) == len(exp), f"{len(out)} depth words, expected {len(exp)}"
        for i, (a, b) in enumerate(zip(out, exp)):
            assert a == b, f"pixel {i}: got 0x{a:09x} expected 0x{b:09x}"
        assert hout == hexp, f"hist stream mismatch ({len(hout)} vs {len(hexp)} beats)"
    return out, hout, st


# ------------------------------------------------------------------------------ tests
@cocotb.test()
async def test_reset_and_ids(dut):
    """ID/VERSION/PARAMS, reset values, unmapped reads, TREADY low during the post-reset clear."""
    tb = Tb(dut)
    await tb.start()
    dut.s_axis_evt_tvalid.value = 1
    dut.s_axis_evt_tlast.value = 1
    await RisingEdge(dut.clk)
    assert u(dut.s_axis_evt_tready) == 0, "TREADY must be 0 during the post-reset clear"
    dut.s_axis_evt_tvalid.value = 0
    assert await tb.read(R_ID) == 0x64544F46
    assert await tb.read(R_VER) == 0x00010000
    assert await tb.read(R_PARAMS) == (1 << 16) | (10 << 8) | LOG2B_P      # bit16: Coates unit present
    exp = {0x08: 32, 0x0C: 24, 0x10: LOG2B_P, 0x14: 0x03239BFF, 0x18: 2000, 0x1C: 9600, 0x20: 19, 0x24: 8, 0x28: 0,
           0x30: 0, 0x34: 1000}
    for a, v in exp.items():
        assert await tb.read(a) == v, f"reset value of 0x{a:02x}"
    for a in (0x38, 0x3C, 0x54, 0x5C, 0x80, 0xFC):
        assert await tb.read(a) == 0, f"unmapped 0x{a:02x}"
    for a in (R_FRAMES, R_PHOT, R_SAT, R_ERR, R_PIX):
        assert await tb.read(a) == 0
    # the stall counter counted the cycle with TVALID=1 during the clear
    assert await tb.read(R_STALL) >= 1


@cocotb.test()
async def test_axil_write_orders(dut):
    """AW before W, W before AW, simultaneous; byte strobes; masks of used bits; read-only/unmapped writes."""
    tb = Tb(dut, 3)
    await tb.start()
    for i, mode in enumerate(["aw_first", "w_first", "sim"] * 3):
        v = tb.rng.getrandbits(32)
        await tb.write(0x14, v, mode=mode)
        assert await tb.read(0x14) == v
        await tb.write(0x08, v, mode=mode)
        assert await tb.read(0x08) == v & 0xFFF
        await tb.write(0x24, v, mode=mode)
        assert await tb.read(0x24) == v & 0x1F
        await tb.write(0x30, v, mode=mode)
        assert await tb.read(0x30) == v & 0x1
        await tb.write(0x34, v, mode=mode)
        assert await tb.read(0x34) == v & 0xFFFF
    await tb.write(0x18, 0x11223344)
    await tb.write(0x18, 0xAABBCCDD, strb=0b0101)
    assert await tb.read(0x18) == 0x11BB33DD
    await tb.write(0x28, 0xFFFFFFFF, strb=0b1000)
    await tb.write(0x28, 0x00ABCDEF, strb=0b0010)
    assert await tb.read(0x28) == 0x0000CD00
    for a in (0x00, 0x04, 0x2C, 0x40, 0x3C):
        await tb.write(a, 0xDEADBEEF)
    assert await tb.read(0x00) == 0x64544F46
    assert await tb.read(0x2C) == (1 << 16) | (10 << 8) | LOG2B_P
    assert await tb.read(R_FRAMES) == 0


@cocotb.test()
async def test_random_full_speed(dut):
    """4x2 frames, random registers and LOG2B, no gaps/stalls: bit-exact vs golden."""
    tb = Tb(dut, 11)
    await tb.start()
    s = rand_frames(tb.rng, 12)
    await run_stream(tb, s)


@cocotb.test()
async def test_random_gaps_stalls(dut):
    """Random TVALID gaps, TREADY stalls on both outputs, random AW/W order: bit-exact vs golden."""
    for seed, (g, ds, hs) in enumerate([(0.2, 0.3, 0.3), (0.5, 0.8, 0.9), (0.05, 0.95, 0.5)]):
        tb = Tb(dut, 100 + seed)
        tb.awmode = "random"
        await tb.start()
        s = rand_frames(tb.rng, 6)
        await run_stream(tb, s, gap=g, dstall=ds, hstall=hs)


@cocotb.test()
async def test_coates_random(dut):
    """Coates correction toggled per frame (CTRL / SHOTS shadowed), random registers, gaps and
    stalls on both outputs: bit-exact vs golden (depth words and corrected debug histograms)."""
    for seed, (g, ds, hs) in enumerate([(0.0, 0.0, 0.0), (0.3, 0.6, 0.7)]):
        tb = Tb(dut, 200 + seed)
        tb.awmode = "random"
        await tb.start()
        s = rand_frames(tb.rng, 8, W=3, H=2, coates=True)
        await run_stream(tb, s, gap=g, dstall=ds, hstall=hs)


@cocotb.test()
async def test_shadow_timing(dut):
    """A register write performed mid-frame lands in staging (read back at once) but only takes effect
    at the next SOF: the rest of the current frame uses the old values (checked against golden and
    against a run where the write is not made)."""
    tb = Tb(dut, 5)
    await tb.start()
    rng = random.Random(5)
    L = 5
    pix = [rand_pixel(rng, L, 50, 10) for _ in range(8)]
    s = Stream()
    s.set("LOG2B", L); s.set("W", 4); s.set("H", 2); s.set("MM_PER_BIN", 1000); s.set("OFFSET_MM", 0)
    s.frame_px(pix)
    s.frame_px(pix)
    d = tb.dut
    # drive frame 0 manually, write MM / LOG2B / W after its 3rd pixel, then frame 1
    for (a, v) in s.regs[0]:
        await tb.write(a, v)
    out = []

    async def sink():
        d.m_axis_depth_tready.value = 1
        d.m_axis_hist_tready.value = 1
        while len(out) < 16:
            await RisingEdge(d.clk)
            if u(d.m_axis_depth_tvalid):
                out.append(u(d.m_axis_depth_tdata) | (u(d.m_axis_depth_tuser) << 32)
                           | (u(d.m_axis_depth_tlast) << 33))
    cocotb.start_soon(sink())
    npix = 0
    for i, w in enumerate(s.w):
        d.s_axis_evt_tvalid.value = 1
        d.s_axis_evt_tdata.value = w & 0x83FF
        d.s_axis_evt_tuser.value = (w >> 13) & 1
        d.s_axis_evt_tlast.value = (w >> 14) & 1
        while True:
            await RisingEdge(d.clk)
            if u(d.s_axis_evt_tready):
                break
        if (w >> 14) & 1:
            npix += 1
            if npix == 3:
                d.s_axis_evt_tvalid.value = 0
                await tb.write(A["MM_PER_BIN"], 3000, mode="w_first")
                await tb.write(A["LOG2B"], 4, mode="aw_first")
                await tb.write(A["W"], 2)
                assert await tb.read(A["MM_PER_BIN"]) == 3000      # staging updated immediately
                assert await tb.read(A["LOG2B"]) == 4
    d.s_axis_evt_tvalid.value = 0
    while len(out) < 16:
        await RisingEdge(d.clk)
    writes = {0: s.regs[0], 1: [(A["MM_PER_BIN"], 3000), (A["LOG2B"], 4), (A["W"], 2)]}
    exp = [int(x) for x in dtof_ref.run(np.array(s.w, dtype=np.uint16), writes, LOG2B_P).exp]
    assert out == exp
    # frame 0 is entirely old values (MM=1000, W=4: TLAST on pixels 3 and 7), frame 1 new (W=2)
    tl = [(w >> 33) & 1 for w in out]
    assert tl == [0, 0, 0, 1, 0, 0, 0, 1] + [0, 1] * 4
    same = dtof_ref.run(np.array(s.w[:len(s.w) // 2], dtype=np.uint16), {0: s.regs[0]}, LOG2B_P).exp
    assert out[:8] == [int(x) for x in same], "mid-frame write leaked into the current frame"


@cocotb.test()
async def test_counters_and_backpressure(dut):
    """CNT_FRAMES/PHOTONS/PIXELS/SAT, CNT_STALL > 0 while scans are unfinished, m_axis_depth held off
    for a long time (scan + input back-pressure, no loss), CNT_CLR."""
    tb = Tb(dut, 21)
    await tb.start()
    rng = random.Random(21)
    s = Stream()
    s.set("LOG2B", 6); s.set("W", 4); s.set("H", 2)
    for _ in range(3):
        s.frame_px([[] if k % 3 == 0 else rand_pixel(rng, 6, 5, 2) for k in range(8)])
    out, hout, st = await run_stream(tb, s, hold_depth=3000)
    assert st["stall"] > 0
    assert await tb.read(R_FRAMES) == 3
    assert await tb.read(R_PHOT) == sum(1 for w in s.w if w & HP)
    assert await tb.read(R_PIX) == 24
    assert await tb.read(R_SAT) == 0
    stall = await tb.read(R_STALL)
    assert stall >= st["stall"] > 0, (stall, st["stall"])
    await tb.write(R_CLR, 0)
    assert await tb.read(R_FRAMES) == 3, "CNT_CLR bit0=0 must not clear"
    await tb.write(R_CLR, 1)
    for a in (R_FRAMES, R_PHOT, R_SAT, R_STALL, R_ERR, R_PIX):
        assert await tb.read(a) == 0, f"0x{a:02x} not cleared"


@cocotb.test()
async def test_error_flags(dut):
    """ERR_FLAGS: bit2 SOF on a non-first beat, bit0 short frame, bit1 overrun; sticky until CNT_CLR."""
    tb = Tb(dut, 31)
    await tb.start()
    rng = random.Random(31)
    s = Stream()
    s.set("LOG2B", 4); s.set("W", 2); s.set("H", 2)
    s.frame_px([rand_pixel(rng, 4, 10, 2) for _ in range(4)])        # exact frame
    await run_stream(tb, s)
    assert await tb.read(R_ERR) == 0
    s2 = Stream(); s2.frame = 0
    s2.pixel(rand_pixel(rng, 4, 10, 2), sof_beat=3)                   # SOF on beat 3: ignored
    await run_stream(tb, s2, check=False)
    # bit2 (ignored SOF) and bit1 (this 5th pixel completed with pixels_in_frame already == W*H = 4)
    assert await tb.read(R_ERR) == 0b110
    await tb.write(R_CLR, 1)
    assert await tb.read(R_ERR) == 0
    s3 = Stream(); s3.frame = 0
    s3.frame_px([[], [], []])                                       # short (3 < 4) once the next SOF arrives
    s3.frame_px([[]] * 5)                                           # overrun (5 > 4)
    s3.frame_px([[]])
    await run_stream(tb, s3, check=False)
    assert await tb.read(R_ERR) == 0b011
    await tb.write(R_CLR, 1)
    assert await tb.read(R_ERR) == 0


@cocotb.test()
async def test_debug_hist_and_edges(dut):
    """Debug histogram for several DBG_PIXEL values incl. out-of-frame, peaks at the edge bins,
    ties, empty pixels, TLAST on a has_photon=0 beat, saturating debug stall."""
    tb = Tb(dut, 41)
    await tb.start()
    s = Stream()
    L = LOG2B_P
    B = 1 << L
    sh = 10 - L
    for dbg in (0, 3, 7, 8, 100):
        s.set("LOG2B", L); s.set("W", 4); s.set("H", 2); s.set("DBG_PIXEL", dbg); s.set("T_DET", 5)
        px = [[0] * 20, [1 << sh] * 20, [(B - 2) << sh] * 20, [(B - 1) << sh] * 20,
              [5 << sh] * 10 + [9 << sh] * 10, [], [7 << sh] * 6 + [8 << sh] * 6, [3 << sh]]
        for i, p in enumerate(px):
            s.pixel(p, sof=(i == 0), tail_empty=(i == 7))
    await run_stream(tb, s, dstall=0.3, hstall=0.9)
