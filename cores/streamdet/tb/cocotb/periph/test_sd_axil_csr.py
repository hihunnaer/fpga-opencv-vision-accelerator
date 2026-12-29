"""sd_axil_csr: reset values, read/write of all registers, WSTRB, W1C sticky ERR (incl. set
vs. clear collision), RO registers ignore writes, unmapped addresses, AW/W ordering
permutations (AW first, W first, simultaneous, with gaps) and random B/R ready delays.
IMG_W / IMG_H protection (review round 1, findings 1/3/9): writes while busy and out-of-range
values (not a multiple of 8, < 16, W > MAX_W, H > 512, also through partial WSTRB) are ignored
and answered with SLVERR; the registers read back exactly the value in use (= cfg_img_w/h).
Review round 2: THRESH follows the busy rule too (N4); every WSTRB pattern on IMG_W / IMG_H /
THRESH (N11); AWREADY / WREADY / ARREADY low during reset and in the first clock after it (N2)."""
import random

import cocotb
from cocotb.triggers import ClockCycles, ReadOnly, RisingEdge

from tb_common import report, start, u

import os

# v2.3: the generated-top parameter sets of the variants (run_periph.py: axil_csr_320 / _pcb / _nano)
FOLD_CFG = int(os.environ.get("CSR_FOLD", "0x04080802"), 0)
F = int(os.environ.get("CSR_F", "4"))
MAX_W = int(os.environ.get("CSR_MAX_W", "128"))
MAX_H = 512
VERSION = int(os.environ.get("CSR_VERSION", "0x00010000"), 0)
OKAY, SLVERR = 0, 2


def size_legal(v, vmax):
    return v % 8 == 0 and 16 <= v <= vmax


class AxiLite:
    def __init__(self, dut, rng):
        self.d = dut
        self.rng = rng
        for n in ("awvalid", "wvalid", "bready", "arvalid", "rready"):
            getattr(dut, f"s_axil_{n}").value = 0
        dut.s_axil_awaddr.value = 0
        dut.s_axil_araddr.value = 0
        dut.s_axil_wdata.value = 0
        dut.s_axil_wstrb.value = 0
        self.protocol_errors = 0

    async def write(self, addr, data, strb=0xF, order="aw_first", exp_resp=OKAY):
        d = self.d
        aw_done = w_done = False
        aw_delay = {"aw_first": 0, "w_first": self.rng.randrange(1, 4), "same": 0}[order]
        w_delay = {"aw_first": self.rng.randrange(1, 4), "w_first": 0, "same": 0}[order]
        cyc = 0
        while True:
            await RisingEdge(d.clk)
            d.s_axil_awvalid.value = int(not aw_done and cyc >= aw_delay)
            d.s_axil_awaddr.value = addr
            d.s_axil_wvalid.value = int(not w_done and cyc >= w_delay)
            d.s_axil_wdata.value = data
            d.s_axil_wstrb.value = strb
            if aw_done and w_done:
                break
            await ReadOnly()
            if d.s_axil_awvalid.value == 1 and d.s_axil_awready.value == 1:
                aw_done = True
            if d.s_axil_wvalid.value == 1 and d.s_axil_wready.value == 1:
                w_done = True
            cyc += 1
        # B channel with random bready delay
        for _ in range(self.rng.randrange(0, 4)):
            await RisingEdge(d.clk)
        d.s_axil_bready.value = 1
        for _ in range(50):
            await ReadOnly()
            ok = d.s_axil_bvalid.value == 1
            if ok:
                self.last_bresp = u(d.s_axil_bresp)
                if self.last_bresp != exp_resp:
                    self.protocol_errors += 1
                    d._log.error(f"write {addr:#x}={data:#x} strb={strb:#x}: bresp {self.last_bresp} "
                                 f"expected {exp_resp}")
            await RisingEdge(d.clk)
            if ok:
                break
        else:
            self.protocol_errors += 1
        d.s_axil_bready.value = 0

    async def read(self, addr):
        d = self.d
        while True:
            await RisingEdge(d.clk)
            d.s_axil_arvalid.value = 1
            d.s_axil_araddr.value = addr
            await ReadOnly()
            if d.s_axil_arready.value == 1:
                break
        await RisingEdge(d.clk)
        d.s_axil_arvalid.value = 0
        for _ in range(self.rng.randrange(0, 4)):
            await RisingEdge(d.clk)
        d.s_axil_rready.value = 1
        val = None
        for _ in range(50):
            await ReadOnly()
            if d.s_axil_rvalid.value == 1:
                val = u(d.s_axil_rdata)
                if u(d.s_axil_rresp) != 0:
                    self.protocol_errors += 1
                await RisingEdge(d.clk)
                break
            await RisingEdge(d.clk)
        d.s_axil_rready.value = 0
        if val is None:
            self.protocol_errors += 1
            val = -1
        return val


@cocotb.test()
async def csr_all(dut):
    rng = random.Random(5)
    counters = dict(frame_cnt=0x11, det_cnt=0x2222, err_cnt=0x33, drop_cnt=0x44,
                    stall_cnt=0xDEADBEEF, footer_cnt=0x10)
    for k, v in counters.items():
        getattr(dut, k).value = v
    dut.err_evt.value = 0
    dut.busy.value = 0
    await start(dut)
    bus = AxiLite(dut, rng)
    mism = 0

    def chk(name, got, want):
        nonlocal mism
        if got != want:
            mism += 1
            dut._log.error(f"{name}: got {got:#x} want {want:#x}")

    reset_vals = {0x00: 0x53444554, 0x04: VERSION, 0x08: 128, 0x0C: 128, 0x10: 0, 0x14: 0,
                  0x18: 0x11, 0x1C: 0x2222, 0x20: 0x33, 0x24: 0x44, 0x28: F, 0x2C: FOLD_CFG,
                  0x30: 0xDEADBEEF, 0x34: 0x10, 0x38: 0, 0x3C: 0, 0xFC: 0, 0x80: 0}
    for a, v in reset_vals.items():
        chk(f"reset[{a:#x}]", await bus.read(a), v)

    # RW registers, all orderings, cfg outputs follow. IMG_W/IMG_H: only legal values are taken
    # (SLVERR otherwise, value kept); mostly legal sizes so that the merge logic is exercised.
    orders = ["aw_first", "w_first", "same"]
    model = {0x08: 128, 0x0C: 128, 0x10: 0}
    n_rej = 0
    for i in range(60):
        a = rng.choice([0x08, 0x0C, 0x10])
        if a != 0x10 and rng.random() < 0.6:
            v = (rng.randrange(0x10000) & ~0xFFFF) | (8 * rng.randrange(0, 80))
        else:
            v = rng.randrange(1 << 32)
        strb = rng.choice([0xF, 0x1, 0x2, 0x3, 0xC, 0x0])
        old = model[a]
        new = 0
        for b in range(2):   # 16-bit registers
            byte = (v >> (8 * b)) & 0xFF if strb >> b & 1 else (old >> (8 * b)) & 0xFF
            new |= byte << (8 * b)
        resp = OKAY
        if a in (0x08, 0x0C) and not size_legal(new, MAX_W if a == 0x08 else MAX_H):
            new, resp = old, SLVERR
            n_rej += 1
        await bus.write(a, v, strb, orders[i % 3], exp_resp=resp)
        model[a] = new
        chk(f"rw[{a:#x}]", await bus.read(a), new)
        await ClockCycles(dut.clk, 1)
        chk("cfg_img_w", u(dut.cfg_img_w), model[0x08])
        chk("cfg_img_h", u(dut.cfg_img_h), model[0x0C])
        chk("cfg_thresh", u(dut.cfg_thresh), model[0x10])
    dut._log.info(f"random RW: {n_rej} size writes rejected (SLVERR)")

    # RO registers ignore writes
    for a in (0x00, 0x04, 0x18, 0x1C, 0x20, 0x24, 0x28, 0x2C, 0x30, 0x34, 0x40):
        await bus.write(a, 0xFFFFFFFF, 0xF, rng.choice(orders))
        chk(f"ro[{a:#x}]", await bus.read(a), reset_vals.get(a, 0))
    for a in (0x08, 0x0C):     # back to the reset size for the tests below
        await bus.write(a, 128)
        model[a] = 128

    # STATUS: sticky ERR, W1C, busy RO
    await RisingEdge(dut.clk)
    dut.err_evt.value = 1
    await RisingEdge(dut.clk)
    dut.err_evt.value = 0
    dut.busy.value = 1
    chk("status err+busy", await bus.read(0x14), 0x3)
    await bus.write(0x14, 0x0, 0xF)            # writing 0 does not clear
    chk("status w0", await bus.read(0x14), 0x3)
    await bus.write(0x14, 0x1, 0x0)            # strobe 0 does not clear
    chk("status strb0", await bus.read(0x14), 0x3)
    await bus.write(0x14, 0x1, 0x1, "w_first")  # W1C
    chk("status cleared", await bus.read(0x14), 0x2)
    dut.busy.value = 0
    chk("status idle", await bus.read(0x14), 0x0)

    # set/clear collision: err_evt held high during the whole W1C write -> stays set
    await RisingEdge(dut.clk)
    dut.err_evt.value = 1
    await bus.write(0x14, 0x1, 0xF, "same")
    dut.err_evt.value = 0
    chk("status set wins", await bus.read(0x14), 0x1)
    await bus.write(0x14, 0x1, 0xF)
    chk("status cleared2", await bus.read(0x14), 0x0)

    # live counter values are read through
    dut.frame_cnt.value = 0x12345678
    chk("frame_cnt live", await bus.read(0x18), 0x12345678)
    if bus.protocol_errors:
        dut._log.error(f"{bus.protocol_errors} AXI-Lite protocol errors")
    report(dut, "sd_axil_csr", mism + bus.protocol_errors)


@cocotb.test()
async def csr_back_to_back_writes_before_bready(dut):
    """Second AW/W pair arrives while the first B response is still pending."""
    for k in ("frame_cnt", "det_cnt", "err_cnt", "drop_cnt", "stall_cnt", "footer_cnt"):
        getattr(dut, k).value = 0
    dut.err_evt.value = 0
    dut.busy.value = 0
    await start(dut)
    bus = AxiLite(dut, random.Random(9))
    mism = 0
    d = dut
    # issue write 1 (do not take B), then write 2's AW+W
    seq = [(0x08, 40), (0x0C, 48)]
    for a, v in seq:
        await RisingEdge(d.clk)
        d.s_axil_awvalid.value = 1
        d.s_axil_awaddr.value = a
        d.s_axil_wvalid.value = 1
        d.s_axil_wdata.value = v
        d.s_axil_wstrb.value = 0xF
        aw_ok = w_ok = False
        while True:
            await ReadOnly()
            aw_ok |= d.s_axil_awready.value == 1 and d.s_axil_awvalid.value == 1
            w_ok |= d.s_axil_wready.value == 1 and d.s_axil_wvalid.value == 1
            await RisingEdge(d.clk)
            d.s_axil_awvalid.value = int(not aw_ok)
            d.s_axil_wvalid.value = int(not w_ok)
            if aw_ok and w_ok:
                break
    await ClockCycles(d.clk, 5)
    nb = 0
    d.s_axil_bready.value = 1
    for _ in range(10):
        await ReadOnly()
        if d.s_axil_bvalid.value == 1:
            nb += 1
        await RisingEdge(d.clk)
    d.s_axil_bready.value = 0
    if nb != 2:
        mism += 1
        dut._log.error(f"expected 2 B responses, got {nb}")
    for a, v in seq:
        got = await bus.read(a)
        if got != v:
            mism += 1
            dut._log.error(f"{a:#x}: {got} != {v}")
    report(dut, "sd_axil_csr back-to-back", mism + bus.protocol_errors)


@cocotb.test()
async def csr_size_protection(dut):
    """Directed IMG_W / IMG_H range and busy checks (contract §6)."""
    for k in ("frame_cnt", "det_cnt", "err_cnt", "drop_cnt", "stall_cnt", "footer_cnt"):
        getattr(dut, k).value = 0
    dut.err_evt.value = 0
    dut.busy.value = 0
    await start(dut)
    bus = AxiLite(dut, random.Random(3))
    mism = 0
    cur = {0x08: 128, 0x0C: 128}

    async def wr(a, v, resp, strb=0xF, busy=0):
        nonlocal mism
        dut.busy.value = busy
        await bus.write(a, v, strb, exp_resp=resp)
        dut.busy.value = 0
        if resp == OKAY:
            lo = v & 0xFF if strb & 1 else cur[a] & 0xFF
            hi = (v >> 8) & 0xFF if strb & 2 else (cur[a] >> 8) & 0xFF
            cur[a] = hi << 8 | lo
        got = await bus.read(a)
        await ClockCycles(dut.clk, 1)
        cfg = u(dut.cfg_img_w) if a == 0x08 else u(dut.cfg_img_h)
        if got != cur[a] or cfg != cur[a]:
            mism += 1
            dut._log.error(f"{a:#x} after write {v:#x} ({'busy' if busy else 'idle'}): read {got} cfg {cfg} "
                           f"expected {cur[a]}")

    # legal limits
    await wr(0x08, 16, OKAY); await wr(0x08, MAX_W, OKAY); await wr(0x08, 24, OKAY)
    await wr(0x0C, 16, OKAY); await wr(0x0C, MAX_H, OKAY); await wr(0x0C, 504, OKAY)
    # out of range W: not a multiple of 8, < 16, > MAX_W, 0, huge, bits above [15:0] ignored
    for v in (20, 17, 8, 0, MAX_W + 8, MAX_W + 16, 1024, 2064, 0xFFFF):
        await wr(0x08, v, SLVERR)
    await wr(0x08, 0xABCD0000 | 40, OKAY)          # [31:16] are not part of the register
    # out of range H (H > 512 would overflow the 6-bit cell_y: finding 1)
    for v in (520, 1016, 1023, 513, 12, 8, 0, 511, 2048):
        await wr(0x0C, v, SLVERR)
    # partial strobes: merged value is checked (40 = 0x0028; strb 2 with 0x01xx -> 0x0128 = 296 > 128)
    await wr(0x08, 0x0100 if MAX_W < 296 else 0x0300, SLVERR, strb=0x2)   # -> 0x0128 = 296 (0x0328 = 808)
    await wr(0x0C, 0x0000, OKAY, strb=0x2)          # H 504 = 0x01F8 -> 0x00F8 = 248 (legal)
    await wr(0x0C, 0x0004, SLVERR, strb=0x1)        # -> 0x0004: < 16, refused
    await wr(0x0C, 0x0300, SLVERR, strb=0x2)        # -> 0x03F8 = 1016 > 512, refused
    # busy: every write refused, even a legal value or the value already set
    for a, v in ((0x08, 64), (0x08, 40), (0x0C, 64), (0x0C, 16)):
        await wr(a, v, SLVERR, busy=1)
    # THRESH (review round 2, N4): any 16-bit value while idle, refused (SLVERR, kept) while busy
    await bus.write(0x10, 0x8001, exp_resp=OKAY)
    dut.busy.value = 1
    await bus.write(0x10, 0x1234, exp_resp=SLVERR)
    await bus.write(0x10, 0x8001, exp_resp=SLVERR)          # also the value already set
    dut.busy.value = 0
    if await bus.read(0x10) != 0x8001 or u(dut.cfg_thresh) != 0x8001:
        mism += 1
        dut._log.error("THRESH changed by a write while busy")
    # idle again: accepted
    await wr(0x08, 64, OKAY); await wr(0x0C, 32, OKAY)
    report(dut, "sd_axil_csr size protection", mism + bus.protocol_errors)


@cocotb.test()
async def csr_wstrb_partial(dut):
    """Review round 2, N11: every WSTRB pattern (0..15) on IMG_W, IMG_H and THRESH, idle and busy.
    Bytes 0/1 merge into the 16-bit register, bytes 2/3 are ignored; IMG_W/IMG_H check the merged
    value (legal -> OKAY + taken, illegal -> SLVERR + kept); every write while busy -> SLVERR + kept."""
    for k in ("frame_cnt", "det_cnt", "err_cnt", "drop_cnt", "stall_cnt", "footer_cnt"):
        getattr(dut, k).value = 0
    dut.err_evt.value = 0
    dut.busy.value = 0
    await start(dut)
    rng = random.Random(11)
    bus = AxiLite(dut, rng)
    mism = 0
    model = {0x08: 128, 0x0C: 128, 0x10: 0}
    vmax = {0x08: MAX_W, 0x0C: MAX_H}
    n_ok = n_err = 0
    for it in range(400):
        a = rng.choice([0x08, 0x0C, 0x10])
        strb = it % 16 if it < 48 else rng.randrange(16)
        busy = int(rng.random() < 0.2)
        if a != 0x10 and rng.random() < 0.7:     # mostly values whose merge can be legal
            v = rng.randrange(1 << 16) << 16 | 8 * rng.randrange(0, 80)
        else:
            v = rng.randrange(1 << 32)
        old = model[a]
        lo = v & 0xFF if strb & 1 else old & 0xFF
        hi = (v >> 8) & 0xFF if strb & 2 else (old >> 8) & 0xFF
        new = hi << 8 | lo
        ok = not busy and (a == 0x10 or size_legal(new, vmax[a]))
        dut.busy.value = busy
        await bus.write(a, v, strb, rng.choice(["aw_first", "w_first", "same"]), exp_resp=OKAY if ok else SLVERR)
        dut.busy.value = 0
        if ok:
            model[a] = new
            n_ok += 1
        else:
            n_err += 1
        got = await bus.read(a)
        await ClockCycles(dut.clk, 1)
        cfg = {0x08: u(dut.cfg_img_w), 0x0C: u(dut.cfg_img_h), 0x10: u(dut.cfg_thresh)}[a]
        if got != model[a] or cfg != model[a]:
            mism += 1
            dut._log.error(f"{a:#x} write {v:#010x} strb {strb:#x} busy {busy}: read {got:#x} cfg {cfg:#x} "
                           f"expected {model[a]:#x}")
    dut._log.info(f"WSTRB: {n_ok} writes taken, {n_err} refused")
    report(dut, "sd_axil_csr wstrb", mism + bus.protocol_errors + (0 if n_ok > 50 and n_err > 50 else 1))


@cocotb.test()
async def csr_ready_in_reset(dut):
    """Review round 2, N2: with AWVALID / WVALID / ARVALID held high through reset, no request is
    accepted while rst_n = 0 or in the first clock after it; afterwards the held write and read
    complete normally (write THRESH, read it back)."""
    for k in ("frame_cnt", "det_cnt", "err_cnt", "drop_cnt", "stall_cnt", "footer_cnt"):
        getattr(dut, k).value = 0
    dut.err_evt.value = 0
    dut.busy.value = 0
    await start(dut)
    bus = AxiLite(dut, random.Random(4))
    mism = 0
    await bus.write(0x10, 0x00AA)
    # hold a write and a read valid, then reset for 6 clocks
    await RisingEdge(dut.clk)
    dut.s_axil_awvalid.value = 1
    dut.s_axil_awaddr.value = 0x10
    dut.s_axil_wvalid.value = 1
    dut.s_axil_wdata.value = 0x0055
    dut.s_axil_wstrb.value = 0xF
    dut.s_axil_arvalid.value = 1
    dut.s_axil_araddr.value = 0x10
    dut.rst_n.value = 0
    hs_rst = 0
    for i in range(6 + 1):
        await ReadOnly()
        for v, r in (("awvalid", "awready"), ("wvalid", "wready"), ("arvalid", "arready")):
            if getattr(dut, f"s_axil_{v}").value == 1 and getattr(dut, f"s_axil_{r}").value == 1:
                hs_rst += 1
        await RisingEdge(dut.clk)
        if i == 5:
            dut.rst_n.value = 1          # the loop's last iteration samples the first clock after reset
    if hs_rst:
        mism += 1
        dut._log.error(f"{hs_rst} AXI-Lite handshakes during reset / first clock after it")
    # now the held requests must be accepted
    aw = w = ar = False
    for _ in range(10):
        await ReadOnly()
        aw |= dut.s_axil_awready.value == 1
        w |= dut.s_axil_wready.value == 1
        ar |= dut.s_axil_arready.value == 1
        await RisingEdge(dut.clk)
        dut.s_axil_awvalid.value = int(not aw)
        dut.s_axil_wvalid.value = int(not w)
        dut.s_axil_arvalid.value = int(not ar)
    if not (aw and w and ar):
        mism += 1
        dut._log.error("held requests not accepted after reset")
    dut.s_axil_bready.value = 1
    dut.s_axil_rready.value = 1
    await ClockCycles(dut.clk, 4)
    dut.s_axil_bready.value = 0
    dut.s_axil_rready.value = 0
    if await bus.read(0x10) != 0x0055:
        mism += 1
        dut._log.error("held THRESH write lost")
    report(dut, "sd_axil_csr ready in reset", mism + bus.protocol_errors)
