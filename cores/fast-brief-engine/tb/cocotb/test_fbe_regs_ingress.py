"""cocotb (2.1, Icarus) DV test: AXI4-Lite register file + ingress error handling.

Complementary to the Verilator system regression (tb/sys/regress.py): small build
(MAX_W=64, MAX_H=64, KP_FIFO_DEPTH=16), directed register-protocol checks (byte
strobes, AW/W ordering, RO/unmapped writes, KP_FIFO_LIMIT clamping, W1C) and the
ingress error / abort / resync behaviour checked against model/fbe_golden.py.
Run with tb/cocotb/run.py.
"""
import os
import random
import sys

import numpy as np

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ReadOnly, RisingEdge

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "model"))
import fbe_golden as fg  # noqa: E402

A = dict(ID=0x00, CTRL=0x04, THRESH=0x08, WIDTH=0x0C, HEIGHT=0x10, MAX_KP=0x14, LIMIT=0x18,
         ERR=0x1C, FRAME_CNT=0x20, KP_DETECTED=0x24, KP_EMITTED=0x28, DROP_MAXKP=0x2C,
         DROP_FIFO=0x30, DROP_TOTAL=0x34, INFO=0x38, LAT=0x3C)
MAX_W, DEPTH, PATCH = 64, 16, 25


def u(sig):
    v = sig.value
    return v.to_unsigned() if hasattr(v, "to_unsigned") else int(v)   # Logic (1 bit) vs LogicArray


class Env:
    def __init__(self, dut):
        self.dut = dut
        self.out = []          # (tdata, tlast)
        self.irqs = 0

    async def start(self):
        d = self.dut
        cocotb.start_soon(Clock(d.clk, 10, unit="ns").start())
        for s in ("s_axis_tvalid", "s_axis_tuser", "s_axis_tlast", "s_axis_tdata",
                  "s_axil_awvalid", "s_axil_wvalid", "s_axil_arvalid", "s_axil_awaddr",
                  "s_axil_wdata", "s_axil_araddr"):
            getattr(d, s).value = 0
        d.s_axil_wstrb.value = 0xF
        d.s_axil_bready.value = 1
        d.s_axil_rready.value = 1
        d.m_axis_tready.value = 1
        d.rst_n.value = 0
        for _ in range(5):
            await RisingEdge(d.clk)
        d.rst_n.value = 1
        cocotb.start_soon(self._monitor())

    async def _monitor(self):
        d = self.dut
        rng = random.Random(7)
        while True:
            d.m_axis_tready.value = 1 if rng.random() < 0.7 else 0
            await ReadOnly()
            hs = u(d.m_axis_tvalid) and u(d.m_axis_tready)
            beat = (u(d.m_axis_tdata), u(d.m_axis_tlast)) if hs else None
            irq = u(d.irq_frame_done)
            await RisingEdge(d.clk)
            if beat:
                self.out.append(beat)
            self.irqs += irq

    async def write(self, addr, data, strb=0xF, order="both"):
        d = self.dut
        aw_done = w_done = False
        d.s_axil_awaddr.value = addr
        d.s_axil_wdata.value = data
        d.s_axil_wstrb.value = strb
        d.s_axil_awvalid.value = 1 if order in ("both", "aw_first") else 0
        d.s_axil_wvalid.value = 1 if order in ("both", "w_first") else 0
        cyc = 0
        while not (aw_done and w_done):
            await ReadOnly()
            aw_hs = u(d.s_axil_awvalid) and u(d.s_axil_awready)
            w_hs = u(d.s_axil_wvalid) and u(d.s_axil_wready)
            await RisingEdge(d.clk)
            cyc += 1
            if aw_hs:
                aw_done = True
                d.s_axil_awvalid.value = 0
            if w_hs:
                w_done = True
                d.s_axil_wvalid.value = 0
            if cyc == 2:                       # second channel arrives late
                if not aw_done:
                    d.s_axil_awvalid.value = 1
                if not w_done:
                    d.s_axil_wvalid.value = 1
        while True:
            await ReadOnly()
            ok = u(d.s_axil_bvalid)
            resp = u(d.s_axil_bresp)
            await RisingEdge(d.clk)
            if ok:
                assert resp == 0
                return

    async def read(self, addr):
        d = self.dut
        d.s_axil_araddr.value = addr
        d.s_axil_arvalid.value = 1
        while True:
            await ReadOnly()
            hs = u(d.s_axil_arready)
            await RisingEdge(d.clk)
            if hs:
                d.s_axil_arvalid.value = 0
                break
        while True:
            await ReadOnly()
            if u(d.s_axil_rvalid):
                v, resp = u(d.s_axil_rdata), u(d.s_axil_rresp)
                await RisingEdge(d.clk)
                assert resp == 0
                return v
            await RisingEdge(d.clk)

    async def send(self, data, ctl, gap=0.2, seed=1):
        """Drive beats (ctl bit0 = tuser, bit1 = tlast)."""
        d = self.dut
        rng = random.Random(seed)
        i = 0
        while i < len(data):
            if rng.random() < gap:
                d.s_axis_tvalid.value = 0
                await RisingEdge(d.clk)
                continue
            d.s_axis_tvalid.value = 1
            d.s_axis_tdata.value = int(data[i])
            d.s_axis_tuser.value = int(ctl[i]) & 1
            d.s_axis_tlast.value = (int(ctl[i]) >> 1) & 1
            await ReadOnly()
            hs = u(d.s_axis_tready)
            await RisingEdge(d.clk)
            if hs:
                i += 1
        d.s_axis_tvalid.value = 0

    async def config(self, w, h, t=20, nms=1, desc=1, max_kp=0x1FFFFF, limit=DEPTH):
        await self.write(A["CTRL"], nms | (desc << 1))
        await self.write(A["THRESH"], t)
        await self.write(A["WIDTH"], w)
        await self.write(A["HEIGHT"], h)
        await self.write(A["MAX_KP"], max_kp)
        await self.write(A["LIMIT"], limit)

    async def wait_footers(self, n, timeout=200000):
        for _ in range(timeout):
            if sum(t for _, t in self.out) >= n:
                return
            await RisingEdge(self.dut.clk)
        raise AssertionError(f"timeout waiting for {n} footers, got {self.out[-3:]}")

    def frames(self):
        fr, cur = [], []
        for b, t in self.out:
            cur.append(b)
            if t:
                fr.append(cur)
                cur = []
        return fr


def beats_of(img):
    H, W = img.shape
    data = img.ravel()
    ctl = np.zeros(H * W, np.uint8)
    ctl[0] |= 1
    ctl[W - 1::W] |= 2
    return data, ctl


def corner_img(h, w, seed):
    rng = np.random.default_rng(seed)
    img = np.full((h, w), 60, np.uint8)
    for _ in range(4):
        y, x = rng.integers(0, h - 4), rng.integers(0, w - 4)
        img[y:y + 4, x:x + 4] = rng.integers(150, 256)
    return img


@cocotb.test()
async def test_registers(dut):
    env = Env(dut)
    await env.start()
    exp_reset = dict(ID=0x46424531, CTRL=3, THRESH=20, WIDTH=640, HEIGHT=480, MAX_KP=0x1FFFFF,
                     LIMIT=DEPTH, ERR=0, FRAME_CNT=0, KP_DETECTED=0, KP_EMITTED=0,
                     DROP_MAXKP=0, DROP_FIFO=0, DROP_TOTAL=0,
                     INFO=(1 << 24) | (MAX_W << 8) | PATCH)
    for k, v in exp_reset.items():
        got = await env.read(A[k])
        assert got == v, f"reset {k}: {got:#x} != {v:#x}"
    lat = await env.read(A["LAT"])
    dut._log.info(f"LAT register: FAST {lat & 0xFF}, BRIEF {(lat >> 8) & 0xFF}")
    # RO / unmapped writes ignored, unmapped reads 0
    await env.write(A["ID"], 0)
    await env.write(A["FRAME_CNT"], 77)
    await env.write(0xF0, 0xFFFFFFFF)
    assert await env.read(A["ID"]) == 0x46424531
    assert await env.read(A["FRAME_CNT"]) == 0
    assert await env.read(0xF0) == 0
    # field widths
    await env.write(A["THRESH"], 0xFFFFFF33)
    assert await env.read(A["THRESH"]) == 0x33
    await env.write(A["WIDTH"], 0xFFFF)
    assert await env.read(A["WIDTH"]) == 0x7FF
    await env.write(A["CTRL"], 0xFFFFFFFC)
    assert await env.read(A["CTRL"]) == 0
    # byte strobes
    await env.write(A["MAX_KP"], 0x00000000)
    await env.write(A["MAX_KP"], 0xAABBCCDD, strb=0b0100)
    assert await env.read(A["MAX_KP"]) == 0x1B0000
    await env.write(A["MAX_KP"], 0x11223344, strb=0b0001)
    assert await env.read(A["MAX_KP"]) == 0x1B0044
    await env.write(A["THRESH"], 0x55, strb=0)
    assert await env.read(A["THRESH"]) == 0x33
    # AW/W ordering
    await env.write(A["HEIGHT"], 123, order="aw_first")
    assert await env.read(A["HEIGHT"]) == 123
    await env.write(A["HEIGHT"], 45, order="w_first")
    assert await env.read(A["HEIGHT"]) == 45
    # KP_FIFO_LIMIT clamp to 1..DEPTH
    # clamp of the full 32-bit written value to 1..DEPTH
    for wv, ev in ((0, 1), (1, 1), (7, 7), (DEPTH, DEPTH), (DEPTH + 1, DEPTH), (0x7FF, DEPTH),
                   (0x800, DEPTH), (0x10000, DEPTH), (0xFFFFFFFF, DEPTH)):
        await env.write(A["LIMIT"], wv)
        got = await env.read(A["LIMIT"])
        assert got == ev, f"LIMIT write {wv} read {got} expected {ev}"
    # ERR is not writable to 1 (W1C only)
    await env.write(A["ERR"], 0x1F)
    assert await env.read(A["ERR"]) == 0


@cocotb.test()
async def test_ingress_errors(dut):
    env = Env(dut)
    await env.start()
    nfoot = 0
    exp = []      # list of (kind, payload)

    async def frame(img, inject=None, t=20, desc=1, **kw):
        nonlocal nfoot
        H, W = img.shape
        await env.config(W if inject != "bad_w" else MAX_W + 1, H, t=t, desc=desc)
        data, ctl = beats_of(img)
        if inject == "garbage":
            data = np.concatenate([np.array([1, 2, 3], np.uint8), data])
            ctl = np.concatenate([np.array([0, 2, 0], np.uint8), ctl])
        if inject == "eol_early":
            r, c = kw["r"], kw["c"]
            cut = r * W + c
            data = np.concatenate([data[:cut + 1], data[(r + 1) * W:]])
            ctl = np.concatenate([ctl[:cut + 1], ctl[(r + 1) * W:]])
            ctl[cut] |= 2
        if inject == "eol_late":
            ctl = ctl.copy()
            ctl[kw["r"] * W + W - 1] &= 0xFD
        if inject == "sof_early":
            cut = kw["r"] * W + kw["c"]
            data, ctl = data[:cut], ctl[:cut]
        await env.send(data, ctl, seed=nfoot)
        nfoot += 1

    async def check_err(expect):
        await env.wait_footers(nfoot)
        for _ in range(3):
            await RisingEdge(dut.clk)
        e = await env.read(A["ERR"])
        assert e == expect, f"ERR {e:#x} != {expect:#x}"
        if e:
            await env.write(A["ERR"], e & -e)            # W1C lowest bit only
            assert await env.read(A["ERR"]) == e & (e - 1)
            await env.write(A["ERR"], 0)                 # writing 0 clears nothing
            assert await env.read(A["ERR"]) == e & (e - 1)
            await env.write(A["ERR"], 0x1F)
            assert await env.read(A["ERR"]) == 0

    imgs = [corner_img(h, w, s) for s, (h, w) in enumerate([(20, 30), (12, 64), (9, 7), (30, 31),
                                                            (16, 16)])]
    g = [fg.golden_frame(im, 20, True, True, limit=DEPTH, patch=PATCH) for im in imgs]

    await frame(imgs[0])
    await check_err(0)
    exp.append(("good", 0))
    await frame(imgs[1], "garbage")
    await check_err(8)
    exp.append(("good", 1))
    await frame(imgs[2], "bad_w")
    await check_err(16)
    exp.append(("cfgerr", None))
    await frame(imgs[3], "eol_early", r=11, c=5)
    await check_err(1)
    exp.append(("abort", 3))
    await frame(imgs[0])
    await check_err(0)
    exp.append(("good", 0))
    await frame(imgs[4], "eol_late", r=15)                # missing EOL on the last row
    await check_err(2)
    exp.append(("abort", 4))
    # early SOF: next frame starts from the SOF beat that interrupted this one
    await frame(imgs[3], "sof_early", r=20, c=9)
    await frame(imgs[1])
    await check_err(4)
    exp.append(("abort", 3))
    exp.append(("good", 1))
    # back-to-back with a garbage + bad config double error -> two sticky bits
    await env.config(5, 12)
    await env.send(np.array([9, 9], np.uint8), np.array([0, 0], np.uint8))
    data, ctl = beats_of(imgs[1])
    await env.send(data, ctl)
    nfoot += 1
    await check_err(8 | 16)
    exp.append(("cfgerr", None))
    await frame(imgs[2], desc=0)
    await check_err(0)
    exp.append(("good_nodesc", 2))

    fr = env.frames()
    assert len(fr) == len(exp), f"{len(fr)} frames vs {len(exp)} expected"
    assert env.irqs == len(exp)
    for i, (f, (kind, gi)) in enumerate(zip(fr, exp)):
        if kind == "good":
            assert f == g[gi]["beats"], f"frame {i}: mismatch vs golden"
        elif kind == "good_nodesc":
            gg = fg.golden_frame(imgs[gi], 20, True, False, patch=PATCH)
            assert f == gg["beats"], f"frame {i}: mismatch vs golden (DESC_EN=0)"
        elif kind == "cfgerr":
            assert f == [0xE << 60], f"frame {i}: {f}"
        else:
            assert f[-1] >> 60 == 0xE, f"frame {i}: footer {f[-1]:#x}"
            body = f[:-1]
            assert body == g[gi]["beats"][:len(body)], f"frame {i}: not a golden prefix"
            assert (f[-1] & 0xFFFFF) == len(body) // 5
    assert await env.read(A["FRAME_CNT"]) == len(exp)
    dut._log.info(f"{len(exp)} frames checked: " + ", ".join(k for k, _ in exp))


@cocotb.test()
async def test_err_set_beats_w1c(dut):
    """ERR: a set in the same cycle as a W1C clear of that bit must win.

    A garbage beat in WAIT_SOF sets ERR_NO_SOF; a W1C write of bit 3 is launched at a
    swept offset.  The cycle in which u_regs sees both err_set[3] and the register write
    is detected from internal signals; for that offset ERR[3] must still be 1 afterwards,
    for offsets where the write lands later it must be 0."""
    env = Env(dut)
    await env.start()
    d = dut
    outcomes = {}
    for off in range(0, 5):
        await env.write(A["ERR"], 0x1F)
        assert await env.read(A["ERR"]) == 0
        state = dict(coinc=False, set_cyc=None, wr_cyc=None, cyc=0)

        async def mon():
            while True:
                await ReadOnly()
                es = (u(d.u_regs.err_set) >> 3) & 1
                wr = u(d.u_regs.do_wr) and ((u(d.u_regs.wa) >> 2) == 7)
                if es and state["set_cyc"] is None:
                    state["set_cyc"] = state["cyc"]
                if wr and state["wr_cyc"] is None:
                    state["wr_cyc"] = state["cyc"]
                if es and wr:
                    state["coinc"] = True
                await RisingEdge(d.clk)
                state["cyc"] += 1

        async def garbage():
            await env.send(np.array([0x55], np.uint8), np.array([0], np.uint8), gap=0.0)

        async def w1c():
            for _ in range(off):
                await RisingEdge(d.clk)
            await env.write(A["ERR"], 0x08)

        m = cocotb.start_soon(mon())
        tg = cocotb.start_soon(garbage())
        tw = cocotb.start_soon(w1c())
        await tg
        await tw
        for _ in range(4):
            await RisingEdge(d.clk)
        m.cancel()
        e = await env.read(A["ERR"])
        outcomes[off] = (state["set_cyc"], state["wr_cyc"], state["coinc"], e)
        if state["coinc"]:
            assert e & 8, f"offset {off}: clear won over a same-cycle set (ERR={e:#x})"
        elif state["wr_cyc"] > state["set_cyc"]:
            assert not (e & 8), f"offset {off}: W1C after the set did not clear (ERR={e:#x})"
        else:
            assert e & 8, f"offset {off}: set after the W1C must stay (ERR={e:#x})"
    dut._log.info(f"offset -> (set cycle, write cycle, same cycle, ERR): {outcomes}")
    assert any(v[2] for v in outcomes.values()), "no offset produced a same-cycle set+clear"
    assert any(v[1] > v[0] and not v[2] for v in outcomes.values())
