"""cocotb 2.x tests for h264_frontend + h264_axil_csr (toplevel tb_fe_top).

The test plays the role of the encoder core: it waits for row_valid, reads the
whole bank through the luma/chroma read ports, rebuilds frames and compares
them with golden/frontend_model.py, then pulses row_release after a random
delay.  Error pulses, sticky flags and the CSR registers are compared with the
model's counters.
"""
import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ReadOnly, RisingEdge

import frontend_model as fm

ERR_BITS = (fm.ERR_EARLY, fm.ERR_MISS, fm.ERR_SOF, fm.ERR_DATA, fm.ERR_CFG)
R_CTRL, R_QP, R_WIDTH, R_HEIGHT = 0x00, 0x04, 0x08, 0x0C
R_FRAME_CNT, R_BYTE_CNT, R_ERR, R_ERR_FRAMES, R_STATUS, R_ID = 0x10, 0x14, 0x18, 0x1C, 0x20, 0x24

TOTALS = {'frames': 0, 'rows': 0, 'beats': 0, 'words': 0, 'scenarios': 0}


def U(sig):
    v = sig.value
    return v.to_unsigned() if hasattr(v, 'to_unsigned') else int(v)   # 1-bit: Logic


# ----------------------------------------------------------------------------
# stimulus helpers
# ----------------------------------------------------------------------------
def rand_frame(rng, W, H, style='random'):
    if style == 'random':
        Y = [[rng.randrange(256) for _ in range(W)] for _ in range(H)]
        Cb = [[rng.randrange(256) for _ in range((W + 1) // 2)] for _ in range(H)]
        Cr = [[rng.randrange(256) for _ in range((W + 1) // 2)] for _ in range(H)]
    else:  # coordinate pattern: easy to debug
        Y = [[(x * 7 + y * 13) & 255 for x in range(W)] for y in range(H)]
        Cb = [[(x * 3 + y * 5 + 17) & 255 for x in range((W + 1) // 2)] for y in range(H)]
        Cr = [[(x * 11 + y * 2 + 99) & 255 for x in range((W + 1) // 2)] for y in range(H)]
    return Y, Cb, Cr


def good_beats(rng, W, H, style='random'):
    return fm.frame_to_beats(*rand_frame(rng, W, H, style))


def garbage(rng, n):
    return [(rng.randrange(1 << 16), 0, rng.randrange(2)) for _ in range(n)]


def err_beats(rng, W, H, kind, x, y):
    """One frame with an injected protocol error at pixel (x, y).
    kind: 'early' (tlast at x<W-1), 'miss' (no tlast at x=W-1),
    'sof' (tuser on pixel (x,y), stream continues),
    'trunc' (frame cut before (x,y); the next segment's SOF follows)."""
    b = good_beats(rng, W, H)
    i = y * W + x
    d, u, l = b[i]
    if kind == 'early':
        assert x < W - 1
        b[i] = (d, u, 1)
    elif kind == 'miss':
        assert x == W - 1
        b[i] = (d, u, 0)
    elif kind == 'sof':
        assert i > 0
        b[i] = (d, 1, l)
    elif kind == 'trunc':
        assert i > 0
        b = b[:i]
    else:
        raise ValueError(kind)
    return b


# ----------------------------------------------------------------------------
# environment
# ----------------------------------------------------------------------------
class Env:
    def __init__(self, dut, seed):
        self.dut = dut
        self.rng = random.Random(seed)
        self.seed = seed
        self.clk = dut.clk

    async def start(self):
        cocotb.start_soon(Clock(self.clk, 10, unit='ns').start())
        d = self.dut
        for s in (d.s_tvalid, d.s_tdata, d.s_tuser, d.s_tlast, d.row_release,
                  d.ly_bank, d.ly_y, d.ly_xw, d.c_bank, d.c_comp, d.c_y, d.c_xw,
                  d.s_axil_awvalid, d.s_axil_awaddr, d.s_axil_wvalid, d.s_axil_wdata,
                  d.s_axil_wstrb, d.s_axil_bready, d.s_axil_arvalid, d.s_axil_araddr,
                  d.s_axil_rready, d.frame_done, d.byte_pulse, d.core_busy):
            s.value = 0
        await self.reset()

    async def reset(self):
        self.dut.rst_n.value = 0
        for _ in range(3):
            await RisingEdge(self.clk)
        self.dut.rst_n.value = 1
        await RisingEdge(self.clk)

    async def cycles(self, n):
        for _ in range(n):
            await RisingEdge(self.clk)

    # ---------------- AXI4-Lite master ----------------
    async def _chan(self, valid, ready, setters, delay):
        await self.cycles(delay)
        for s, v in setters:
            s.value = v
        valid.value = 1
        while True:
            await ReadOnly()
            r = int(ready.value)
            await RisingEdge(self.clk)
            if r:
                break
        valid.value = 0

    async def _resp(self, valid, ready, delay, fields):
        await self.cycles(delay)
        ready.value = 1
        while True:
            await ReadOnly()
            v = int(valid.value)
            vals = [U(f) for f in fields]
            await RisingEdge(self.clk)
            if v:
                break
        ready.value = 0
        return vals

    async def csr_write(self, addr, data, strb=0xF, aw_delay=None, w_delay=None, b_delay=None):
        d, rng = self.dut, self.rng
        aw_delay = rng.randrange(3) if aw_delay is None else aw_delay
        w_delay = rng.randrange(3) if w_delay is None else w_delay
        b_delay = rng.randrange(3) if b_delay is None else b_delay
        t1 = cocotb.start_soon(self._chan(d.s_axil_awvalid, d.s_axil_awready,
                                          [(d.s_axil_awaddr, addr)], aw_delay))
        t2 = cocotb.start_soon(self._chan(d.s_axil_wvalid, d.s_axil_wready,
                                          [(d.s_axil_wdata, data), (d.s_axil_wstrb, strb)],
                                          w_delay))
        await t1
        await t2
        (bresp,) = await self._resp(d.s_axil_bvalid, d.s_axil_bready, b_delay, [d.s_axil_bresp])
        assert bresp == 0, f"BRESP={bresp}"

    async def csr_read(self, addr, ar_delay=None, r_delay=None):
        d, rng = self.dut, self.rng
        ar_delay = rng.randrange(3) if ar_delay is None else ar_delay
        r_delay = rng.randrange(3) if r_delay is None else r_delay
        await self._chan(d.s_axil_arvalid, d.s_axil_arready, [(d.s_axil_araddr, addr)], ar_delay)
        rdata, rresp = await self._resp(d.s_axil_rvalid, d.s_axil_rready, r_delay,
                                        [d.s_axil_rdata, d.s_axil_rresp])
        assert rresp == 0, f"RRESP={rresp}"
        return rdata

    # ---------------- stream driver ----------------
    async def drive(self, beats, gap, on_accept=None):
        d, rng = self.dut, self.rng
        i = 0
        while i < len(beats):
            if gap and rng.random() < gap:
                d.s_tvalid.value = 0
                d.s_tdata.value = rng.randrange(1 << 16)       # junk while invalid
                d.s_tuser.value = rng.randrange(2)
                d.s_tlast.value = rng.randrange(2)
                await RisingEdge(self.clk)
                continue
            data, u, l = beats[i]
            d.s_tdata.value = data
            d.s_tuser.value = u
            d.s_tlast.value = l
            d.s_tvalid.value = 1
            wait = 0
            while True:
                await ReadOnly()
                r = int(d.s_tready.value)
                await RisingEdge(self.clk)
                if r:
                    break
                wait += 1
                assert wait < 1_000_000, f"s_tready stuck low at beat {i}"
            if on_accept:
                on_accept(i)
            i += 1
        d.s_tvalid.value = 0
        TOTALS['beats'] += len(beats)

    # ---------------- monitor ----------------
    async def monitor(self):
        d = self.dut
        while True:
            await RisingEdge(self.clk)
            await ReadOnly()
            self.cycle_cnt += 1
            ep = U(d.err_pulse)
            if ep:
                for b in ERR_BITS:
                    if ep & b:
                        self.pulses[b] += 1
            if int(d.frame_err.value):
                self.frame_err += 1
            if int(d.s_tvalid.value) and not int(d.s_tready.value):
                self.stalls += 1
            # white-box: a pixel (input or fill) must never go to a full bank,
            # i.e. the input is stalled while both banks are full
            fe = d.u_fe
            if int(fe.pix_fire.value) and not int(fe.bank_free.value):
                raise AssertionError("pixel written while both banks are full")

    # ---------------- core model ----------------
    async def read_bank(self, bank, W):
        d = self.dut
        lw, cw = W // 4, W // 8
        la = [(y, xw) for y in range(16) for xw in range(lw)]
        ca = [(c, y, xw) for c in range(2) for y in range(8) for xw in range(cw)]
        Y = [[0] * W for _ in range(16)]
        C = [[[0] * (W // 2) for _ in range(8)] for _ in range(2)]
        n = max(len(la), len(ca))
        d.ly_bank.value = bank
        d.c_bank.value = bank

        def set_addr(k):
            if k < len(la):
                d.ly_y.value, d.ly_xw.value = la[k]
            if k < len(ca):
                c, y, xw = ca[k]
                d.c_comp.value, d.c_y.value, d.c_xw.value = c, y, xw

        set_addr(0)
        await RisingEdge(self.clk)
        for k in range(n):
            set_addr(k + 1)
            await ReadOnly()
            if k < len(la):
                v = U(d.ly_data)
                y, xw = la[k]
                for j in range(4):
                    Y[y][4 * xw + j] = (v >> (8 * j)) & 255
            if k < len(ca):
                v = U(d.c_data)
                c, y, xw = ca[k]
                for j in range(4):
                    C[c][y][4 * xw + j] = (v >> (8 * j)) & 255
            await RisingEdge(self.clk)
        TOTALS['words'] += len(la) + len(ca)
        return Y, C

    async def core(self):
        d, rng = self.dut, self.rng
        cur = None
        while True:
            await ReadOnly()
            rv = int(d.row_valid.value)
            await RisingEdge(self.clk)
            if not rv:
                p = int(self.rng.random() < self.byte_rate)
                d.byte_pulse.value = p
                self.byte_pulses += p
                continue
            d.byte_pulse.value = 0
            d.core_busy.value = 1
            bank = U(d.row_bank)
            meta = dict(first=U(d.row_first), last=U(d.row_last), w=U(d.row_w_mbs),
                        h=U(d.row_h_mbs), qp=U(d.row_qp), mby=U(d.row_mby))
            W = meta['w'] * 16
            assert bank == self.exp_bank, f"row_bank {bank} expected {self.exp_bank}"
            self.exp_bank ^= 1
            Y, C = await self.read_bank(bank, W)
            TOTALS['rows'] += 1
            if meta['first']:
                assert cur is None, "row_first while a frame is in progress"
                cur = dict(W=W, H=meta['h'] * 16, qp=meta['qp'], Y=[], Cb=[], Cr=[], mby=0)
            assert cur is not None, "row without row_first"
            assert meta['mby'] == cur['mby'], f"row_mby {meta['mby']} expected {cur['mby']}"
            assert meta['w'] * 16 == cur['W'] and meta['h'] * 16 == cur['H'] and meta['qp'] == cur['qp']
            assert meta['last'] == int(cur['mby'] == meta['h'] - 1), "row_last wrong"
            cur['mby'] += 1
            cur['Y'] += Y
            cur['Cb'] += C[0]
            cur['Cr'] += C[1]
            await self.cycles(rng.randint(*self.rel_delay))
            d.row_release.value = 1
            await RisingEdge(self.clk)
            d.row_release.value = 0
            if meta['last']:
                self.frames.append(cur)
                cur = None
                d.frame_done.value = 1
                await RisingEdge(self.clk)
                d.frame_done.value = 0
            d.core_busy.value = 0

    # ---------------- scenario ----------------
    async def run(self, segments, gap=0.1, rel_delay=(0, 10), byte_rate=0.0, name=''):
        """segments: list of (W, H, qp, beats).  The cfg of segment 0 is written
        before streaming; the cfg of segment k+1 is written while segment k is
        streaming (right after its first SOF beat was accepted), checking that
        the cfg is sampled only at SOF acceptance."""
        d = self.dut
        await self.reset()
        self.frames, self.exp_bank = [], 0
        self.pulses = {b: 0 for b in ERR_BITS}
        self.frame_err = self.stalls = self.cycle_cnt = self.byte_pulses = 0
        self.rel_delay, self.byte_rate = rel_delay, byte_rate

        # model
        exp, models, state = [], [], 'WAIT'
        for (W, H, qp, beats) in segments:
            m = fm.FrontendModel(W, H)
            m.state = state
            m.run(beats)
            assert m.state in ('WAIT', 'DROP'), "segment must end outside a frame"
            state = m.state
            models.append(m)
            exp += [(-(-W // 16) * 16, -(-H // 16) * 16, min(qp, 51), f) for f in m.frames]   # coded (padded) size

        W0, H0, qp0, _ = segments[0]
        await self.csr_write(R_WIDTH, W0)
        await self.csr_write(R_HEIGHT, H0)
        await self.csr_write(R_QP, qp0)
        tmon = cocotb.start_soon(self.monitor())
        tcore = cocotb.start_soon(self.core())

        pending = []
        for k, (W, H, qp, beats) in enumerate(segments):
            sofs = [i for i, b in enumerate(beats) if b[1]]
            sof_idx = sofs[-1] if sofs else None      # last SOF of the segment
            nxt = segments[k + 1] if k + 1 < len(segments) else None

            def on_accept(i, sof_idx=sof_idx, nxt=nxt):
                if nxt is not None and i == sof_idx:
                    async def wr():
                        await self.csr_write(R_WIDTH, nxt[0])
                        await self.csr_write(R_HEIGHT, nxt[1])
                        await self.csr_write(R_QP, nxt[2])
                    pending.append(cocotb.start_soon(wr()))
            if nxt is not None:
                assert sof_idx is not None and len(beats) - sof_idx > 64
            await self.drive(beats, gap, on_accept)
            for t in pending:
                await t
            pending.clear()

        # drain
        idle_cnt = 0
        while True:
            await ReadOnly()
            idle = not int(d.fe_busy.value) and not int(d.core_busy.value)
            await RisingEdge(self.clk)
            idle_cnt = idle_cnt + 1 if idle else 0
            if idle and len(self.frames) >= len(exp):
                break
            assert idle_cnt < 2000, \
                f"{name}: idle with {len(self.frames)} frames, expected {len(exp)}"
        await self.cycles(5)
        tcore.cancel()
        tmon.cancel()

        # ---- compare frames
        assert len(self.frames) == len(exp), \
            f"{name}: got {len(self.frames)} frames, expected {len(exp)}"
        for n, (got, (W, H, qp, (Y, Cb, Cr, fl))) in enumerate(zip(self.frames, exp)):
            assert (got['W'], got['H'], got['qp']) == (W, H, qp), \
                f"{name} frame {n}: geometry/qp {got['W'], got['H'], got['qp']} != {W, H, qp}"
            for comp, a, b in (('Y', got['Y'], Y), ('Cb', got['Cb'], Cb), ('Cr', got['Cr'], Cr)):
                if a != b:
                    for yy, (ra, rb) in enumerate(zip(a, b)):
                        if ra != rb:
                            xx = next(i for i in range(len(ra)) if ra[i] != rb[i])
                            raise AssertionError(
                                f"{name} frame {n} (err={fl:#x}) {comp} mismatch at x={xx} y={yy}: "
                                f"rtl {ra[xx]} model {rb[xx]}")
        # ---- compare error accounting
        exp_pulses = {b: sum(m.pulses[b] for m in models) for b in ERR_BITS}
        exp_sticky = 0
        for m in models:
            exp_sticky |= m.sticky
        exp_ferr = sum(m.frame_err for m in models)
        assert self.pulses == exp_pulses, f"{name}: pulses {self.pulses} != model {exp_pulses}"
        assert self.frame_err == exp_ferr, f"{name}: frame_err {self.frame_err} != {exp_ferr}"
        assert U(d.err_flags) == exp_sticky, f"{name}: err_flags {U(d.err_flags):#x} != {exp_sticky:#x}"
        assert await self.csr_read(R_ERR) == exp_sticky
        assert await self.csr_read(R_ERR_FRAMES) == exp_ferr
        assert await self.csr_read(R_FRAME_CNT) == len(exp)
        assert await self.csr_read(R_BYTE_CNT) == self.byte_pulses
        assert await self.csr_read(R_STATUS) == 0
        nb = sum(len(s[3]) for s in segments)
        TOTALS['frames'] += len(exp)
        TOTALS['scenarios'] += 1
        d._log.info(f"[{name}] seed={self.seed} beats={nb} frames={len(exp)} "
                    f"(filled {exp_ferr}) cycles={self.cycle_cnt} stalls={self.stalls} "
                    f"pulses={[self.pulses[b] for b in ERR_BITS]} OK")
        d._log.info(f"totals so far: {TOTALS}")
        return self


# ----------------------------------------------------------------------------
# tests
# ----------------------------------------------------------------------------
@cocotb.test()
async def test_csr(dut):
    """Register reset values, RW, QP clamp, WSTRB, W1C, counters, AXI handshake orders."""
    env = Env(dut, 1)
    await env.start()
    exp_reset = {R_CTRL: 7, R_QP: 28, R_WIDTH: 64, R_HEIGHT: 48, R_FRAME_CNT: 0,
                 R_BYTE_CNT: 0, R_ERR: 0, R_ERR_FRAMES: 0, R_STATUS: 0, R_ID: 0x48323634,
                 0x28: 16384, 0x2C: (51 << 8) | 10, 0x30: 0, 0x34: 8, 0x38: 0, 0xFC: 0}   # RC_TARGET, RC_QP_RANGE, RC_QP (tb: 0), GOP
    n = 0
    for a, v in exp_reset.items():
        got = await env.csr_read(a)
        assert got == v, f"reset value @{a:#x}: {got:#x} != {v:#x}"
        n += 1
    assert U(dut.cfg_enable) == 1 and U(dut.cfg_qp) == 28
    assert U(dut.cfg_width) == 64 and U(dut.cfg_height) == 48

    # RW with every handshake order (AW first, W first, simultaneous, delayed B)
    for aw_d, w_d in ((0, 0), (0, 4), (4, 0), (2, 2), (1, 0)):
        for b_d in (0, 3):
            for addr, val, mask in ((R_CTRL, env.rng.randrange(1 << 17), 0x1FFFF),   # b0 enable, b1 rec_en, b2 dbk, b3 I4, b4 RC, b5 P, b6 CABAC, b8:7 cabac_init_idc, b16:9 slice rows
                                    (0x34, env.rng.randrange(256), 0xFF),             # GOP
                                    (0x28, env.rng.randrange(1 << 32), 0xFFFFFFFF),   # RC_TARGET
                                    (0x2C, (env.rng.randrange(52) << 8) | env.rng.randrange(52), 0x3F3F),  # RC_QP_RANGE
                                    (R_WIDTH, env.rng.randrange(4096), 0xFFF),
                                    (R_HEIGHT, env.rng.randrange(4096), 0xFFF),
                                    (R_QP, env.rng.randrange(52), 0x3F)):
                junk = (env.rng.randrange(1 << 15) << 17 if addr == R_CTRL else
                        (env.rng.randrange(1 << 20) << 12 if addr in (R_WIDTH, R_HEIGHT) else 0))
                await env.csr_write(addr, val | junk,
                                    aw_delay=aw_d, w_delay=w_d, b_delay=b_d)
                got = await env.csr_read(addr, ar_delay=b_d, r_delay=w_d)
                assert got == val & mask, f"RW @{addr:#x}: {got:#x} != {val & mask:#x}"
                n += 1
    # RO registers ignore writes
    for a in (R_FRAME_CNT, R_BYTE_CNT, R_ERR_FRAMES, R_STATUS, R_ID):
        before = await env.csr_read(a)
        await env.csr_write(a, 0xFFFFFFFF)
        assert await env.csr_read(a) == before
        n += 1
    # QP clamp
    for w, e in ((51, 51), (52, 51), (63, 51), (0x12345, 51), (0, 0), (27, 27), (0xFFFFFFFF, 51)):
        await env.csr_write(R_QP, w)
        assert await env.csr_read(R_QP) == e, f"QP clamp {w:#x}"
        assert U(dut.cfg_qp) == e
        n += 1
    # WSTRB: only byte 1 written
    await env.csr_write(R_WIDTH, 0x0A0)
    await env.csr_write(R_WIDTH, 0x00000500, strb=0x2)
    assert await env.csr_read(R_WIDTH) == 0x5A0
    await env.csr_write(R_WIDTH, 0x000000FF, strb=0x0)
    assert await env.csr_read(R_WIDTH) == 0x5A0
    await env.csr_write(R_QP, 0x3F00, strb=0x2)      # byte1 -> value 0x3F00+low -> clamp
    assert await env.csr_read(R_QP) == 51
    n += 4

    # outstanding write: second AW/W accepted while B of the first is not taken
    d = dut
    t1 = cocotb.start_soon(env._chan(d.s_axil_awvalid, d.s_axil_awready, [(d.s_axil_awaddr, R_HEIGHT)], 0))
    t2 = cocotb.start_soon(env._chan(d.s_axil_wvalid, d.s_axil_wready,
                                     [(d.s_axil_wdata, 0x111), (d.s_axil_wstrb, 0xF)], 0))
    await t1
    await t2
    await env.cycles(2)
    assert U(d.s_axil_bvalid) == 1 and U(d.cfg_height) == 0x111
    t1 = cocotb.start_soon(env._chan(d.s_axil_awvalid, d.s_axil_awready, [(d.s_axil_awaddr, R_HEIGHT)], 0))
    t2 = cocotb.start_soon(env._chan(d.s_axil_wvalid, d.s_axil_wready,
                                     [(d.s_axil_wdata, 0x222), (d.s_axil_wstrb, 0xF)], 0))
    await t1
    await t2
    await env.cycles(3)
    assert U(d.cfg_height) == 0x111, "second write must wait for the first B handshake"
    await env._resp(d.s_axil_bvalid, d.s_axil_bready, 0, [d.s_axil_bresp])
    await env._resp(d.s_axil_bvalid, d.s_axil_bready, 1, [d.s_axil_bresp])
    assert U(d.cfg_height) == 0x222
    await env.cycles(2)
    assert U(d.s_axil_bvalid) == 0
    n += 3

    # counters + W1C via direct pulses (force the front-end error pulses is not
    # possible here; use frame_done/byte_pulse and a real error later)
    nf, nb = 0, 0
    for _ in range(200):
        f, b = env.rng.randrange(2), env.rng.randrange(2)
        d.frame_done.value, d.byte_pulse.value = f, b
        nf += f
        nb += b
        await RisingEdge(env.clk)
    d.frame_done.value = d.byte_pulse.value = 0
    await RisingEdge(env.clk)
    assert await env.csr_read(R_FRAME_CNT) == nf
    assert await env.csr_read(R_BYTE_CNT) == nb
    d.core_busy.value = 1
    await RisingEdge(env.clk)
    assert await env.csr_read(R_STATUS) == 1
    d.core_busy.value = 0
    await RisingEdge(env.clk)
    assert await env.csr_read(R_STATUS) == 0
    n += 4

    # W1C with real error pulses: data before SOF (b3) and bad config (b4)
    await env.csr_write(R_WIDTH, 2050)        # bad: wider than MAX_W
    await env.csr_write(R_HEIGHT, 16)
    await env.drive(garbage(env.rng, 5) + [(0x8080, 1, 0)] + garbage(env.rng, 5), 0.0)
    await env.cycles(3)
    assert await env.csr_read(R_ERR) == fm.ERR_DATA | fm.ERR_CFG
    await env.csr_write(R_ERR, fm.ERR_CFG | fm.ERR_EARLY)
    assert await env.csr_read(R_ERR) == fm.ERR_DATA
    await env.csr_write(R_ERR, 0xFFFFFFFF, strb=0x2)     # byte 1 only -> no effect
    assert await env.csr_read(R_ERR) == fm.ERR_DATA
    await env.csr_write(R_ERR, 0xFFFFFFFF)
    assert await env.csr_read(R_ERR) == 0
    assert U(d.err_flags) == fm.ERR_DATA | fm.ERR_CFG    # front-end flags: reset only
    n += 4
    dut._log.info(f"test_csr: {n} register checks OK")


SIZES = [(16, 16), (48, 32), (64, 48)]


@cocotb.test()
async def test_frames_random(dut):
    """>= 8 back-to-back frames per run, sizes 16x16/48x32/64x48, random gaps, several seeds."""
    env = Env(dut, 0)
    await env.start()
    for seed in (11, 22, 33):
        for (W, H) in SIZES:
            env.rng = random.Random(seed * 1000 + W)
            env.seed = seed
            rng = env.rng
            beats = []
            for f in range(8):
                beats += good_beats(rng, W, H, 'random' if f else 'pattern')
            qp = rng.randrange(52)
            gap = rng.choice([0.0, 0.05, 0.3, 0.6])
            await env.run([(W, H, qp, beats)], gap=gap, rel_delay=(0, rng.choice([2, 30, 300])),
                          byte_rate=0.1, name=f"rand{W}x{H}")


@cocotb.test()
async def test_mixed_sizes(dut):
    """Size / QP changes between frames (cfg sampled at SOF acceptance)."""
    env = Env(dut, 5)
    await env.start()
    rng = env.rng
    segs = []
    for k in range(10):
        W, H = rng.choice(SIZES + [(32, 16), (16, 48), (128, 16)])
        segs.append((W, H, rng.randrange(60), good_beats(rng, W, H)))
    await env.run(segs, gap=0.2, rel_delay=(0, 20), name="mixed")


@cocotb.test()
async def test_throughput(dut):
    """No gaps + fast core: exactly one beat per clock, never stalled."""
    env = Env(dut, 7)
    await env.start()
    for (W, H) in ((64, 48), (256, 32)):
        beats = []
        for _ in range(8):
            beats += good_beats(env.rng, W, H)
        e = await env.run([(W, H, 20, beats)], gap=0.0, rel_delay=(0, 0), name=f"tput{W}x{H}")
        assert e.stalls == 0, f"stalled {e.stalls} cycles with a free bank"


@cocotb.test()
async def test_backpressure(dut):
    """Slow core: both banks fill, s_tready drops, nothing is lost."""
    env = Env(dut, 9)
    await env.start()
    for (W, H) in ((16, 16), (48, 32), (64, 48)):
        beats = []
        for _ in range(8):
            beats += good_beats(env.rng, W, H)
        e = await env.run([(W, H, 33, beats)], gap=0.1, rel_delay=(200, 3000),
                          name=f"bp{W}x{H}")
        assert e.stalls > 0, "expected backpressure"


@cocotb.test()
async def test_wide(dut):
    """Wide frames: 640x32 and the maximum width 2048x16."""
    env = Env(dut, 13)
    await env.start()
    beats = []
    for _ in range(3):
        beats += good_beats(env.rng, 640, 32)
    await env.run([(640, 32, 30, beats)], gap=0.05, rel_delay=(0, 50), name="w640x32")
    beats = good_beats(env.rng, 2048, 16) + good_beats(env.rng, 2048, 16, 'pattern')
    await env.run([(2048, 16, 51, beats)], gap=0.02, rel_delay=(0, 2000), name="w2048x16")


def corner_errors(W, H):
    """(kind, x, y) at the first/last line and first/last pixel."""
    return [('early', 0, 0), ('early', W - 2, 0), ('early', 0, H - 1), ('early', W - 2, H - 1),
            ('early', 5, 1), ('early', 3, 15 % H),
            ('miss', W - 1, 0), ('miss', W - 1, H - 1), ('miss', W - 1, 1),
            ('sof', 1, 0), ('sof', W - 1, 0), ('sof', 0, 1), ('sof', 0, H - 1),
            ('sof', W - 1, H - 1), ('sof', 7, 16 % H),
            ('trunc', 1, 0), ('trunc', 0, 1), ('trunc', W - 1, H - 1), ('trunc', 0, H - 1),
            ('trunc', 9, H // 2 + 1)]


@cocotb.test()
async def test_protocol_errors(dut):
    """All four protocol error kinds at corner positions, garbage before SOF,
    resynchronisation, filled frames, frame_err counting."""
    env = Env(dut, 17)
    await env.start()
    for (W, H) in ((16, 16), (48, 32), (64, 48)):
        rng = env.rng
        segs = []
        cases = corner_errors(W, H)
        for k, (kind, x, y) in enumerate(cases):
            beats = []
            if k % 3 == 0:
                beats += garbage(rng, rng.randrange(1, 6))       # data before SOF
            beats += err_beats(rng, W, H, kind, x, y)
            if kind != 'sof' and k % 2:
                beats += garbage(rng, rng.randrange(1, 4))       # tail after a broken frame
            beats += good_beats(rng, W, H)                       # resync frame
            segs.append((W, H, 25, beats))
        await env.run(segs, gap=0.15, rel_delay=(0, 40), name=f"err-corner{W}x{H}")


@cocotb.test()
async def test_protocol_errors_slow_core(dut):
    """Errors while both banks are full: the 128-fill must wait for row_release."""
    env = Env(dut, 19)
    await env.start()
    rng = env.rng
    for (W, H) in ((16, 16), (48, 32), (64, 48)):
        segs = []
        for (kind, x, y) in corner_errors(W, H)[::3]:
            segs.append((W, H, 3, err_beats(rng, W, H, kind, x, y) + good_beats(rng, W, H)))
        e = await env.run(segs, gap=0.0, rel_delay=(500, 4000), name=f"err-slow{W}x{H}")
        assert e.stalls > 0


@cocotb.test()
async def test_protocol_errors_random(dut):
    """Random error injection, several seeds, >= 8 frames per run."""
    env = Env(dut, 0)
    await env.start()
    kinds = ['early', 'miss', 'sof', 'trunc', 'pre', 'none', 'none']
    for seed in (101, 202, 303, 404):
        env.rng = random.Random(seed)
        env.seed = seed
        rng = env.rng
        W, H = rng.choice(SIZES)
        beats = []
        for f in range(10):
            kind = rng.choice(kinds)
            x, y = rng.randrange(W), rng.randrange(H)
            if kind == 'early':
                beats += err_beats(rng, W, H, kind, min(x, W - 2), y)
            elif kind == 'miss':
                beats += err_beats(rng, W, H, kind, W - 1, y)
            elif kind in ('sof', 'trunc'):
                beats += err_beats(rng, W, H, kind, max(x, 1), y)
            elif kind == 'pre':
                beats += garbage(rng, rng.randrange(1, 20)) + good_beats(rng, W, H)
            else:
                beats += good_beats(rng, W, H)
        beats += good_beats(rng, W, H)
        await env.run([(W, H, 40, beats)], gap=0.2, rel_delay=(0, rng.choice([5, 500])),
                      name=f"err-rand{W}x{H}")


@cocotb.test()
async def test_cropping(dut):
    """Sizes that are not multiples of 16 (Stretch 3): horizontal padding beats, vertical read clamp,
    odd W (missing last Cr) and odd H (last 4:2:2 line paired with itself), 1x1, with protocol errors,
    slow core and back-to-back size changes."""
    env = Env(dut, 31)
    await env.start()
    rng = env.rng
    sizes = [(1, 1), (17, 9), (3, 5), (33, 18), (15, 31), (2, 1), (1, 17), (47, 47), (130, 3)]
    for k, (W, H) in enumerate(sizes):
        beats = good_beats(rng, W, H, 'pattern') + good_beats(rng, W, H)
        if W >= 2:
            beats += err_beats(rng, W, H, 'early', rng.randrange(W - 1), rng.randrange(H))
        beats += err_beats(rng, W, H, 'miss', W - 1, rng.randrange(H))
        if W * H > 1:
            i = rng.randrange(1, W * H)
            beats += err_beats(rng, W, H, 'sof', i % W, i // W)
        beats += good_beats(rng, W, H)
        await env.run([(W, H, 20 + k, beats)], gap=0.1, rel_delay=(0, 30), name=f"crop{W}x{H}")
    # size changes back to back (each segment's last frame is long enough for the CSR writes)
    segs = [(W, H, 30, good_beats(rng, W, H) + good_beats(rng, W, H)) for (W, H) in ((17, 9), (33, 18), (47, 47))]
    await env.run(segs, gap=0.05, rel_delay=(0, 30), name="crop-seq")
    await env.run([(17, 9, 5, good_beats(rng, 17, 9) * 6)], gap=0.0, rel_delay=(300, 2000), name="crop-slow")


@cocotb.test()
async def test_bad_config(dut):
    """W/H = 0 or too big: frames dropped + flag b4; then recovery (any other size is legal: cropping)."""
    env = Env(dut, 23)
    await env.start()
    rng = env.rng
    segs = []
    for (W, H) in ((0, 16), (2049, 16), (2064, 16), (16, 0), (16, 2049), (16, 2064), (4080, 4080), (0, 0)):
        segs.append((W, H, 10, garbage(rng, 3) + good_beats(rng, 16, 16) + good_beats(rng, 16, 16)))
        segs.append((16, 16, 12, good_beats(rng, 16, 16) + garbage(rng, 2)))
    segs.append((48, 32, 12, good_beats(rng, 48, 32)))
    await env.run(segs, gap=0.1, rel_delay=(0, 10), name="badcfg")


@cocotb.test()
async def test_model_helpers(dut):
    """Pure-Python checks of the colour helpers + a frame built from RGB."""
    env = Env(dut, 29)
    await env.start()
    assert fm.rgb_to_ycbcr601_full(255, 255, 255) == (255, 128, 128)
    assert fm.rgb_to_ycbcr601_full(0, 0, 0) == (0, 128, 128)
    assert fm.rgb_to_ycbcr601_full(255, 0, 0) == (77, 85, 255)
    assert fm.rgb_to_ycbcr601_full(0, 0, 255) == (29, 255, 107)
    assert fm.ycc444_to_422([[1, 2, 3, 3, 255, 0]]) == [[2, 3, 128]]
    b = fm.frame_to_beats([[1, 2], [3, 4]], [[10], [11]], [[20], [21]])
    assert b == [(1 | 10 << 8, 1, 0), (2 | 20 << 8, 0, 1), (3 | 11 << 8, 0, 0), (4 | 21 << 8, 0, 1)]
    W, H = 32, 32
    rng = env.rng
    Y, Cb, Cr = [], [], []
    for y in range(H):
        rows = [fm.rgb_to_ycbcr601_full(*(rng.randrange(256) for _ in range(3))) for _ in range(W)]
        Y.append([p[0] for p in rows])
        Cb.append([p[1] for p in rows])
        Cr.append([p[2] for p in rows])
    beats = fm.frame_to_beats(Y, fm.ycc444_to_422(Cb), fm.ycc444_to_422(Cr))
    m = fm.FrontendModel(W, H)
    (fY, fCb, fCr, fl), = m.run(beats)
    assert fY == Y and fl == 0 and len(fCb) == H // 2 and len(fCb[0]) == W // 2
    await env.run([(W, H, 28, beats * 8)], gap=0.1, name="rgb")
