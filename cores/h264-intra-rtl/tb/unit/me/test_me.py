"""h264_me vs golden/pframe.py: for every MB of several P pictures, the chosen mv, the 16x16 luma
prediction and both 8x8 chroma predictions.  The reference picture is held in a memory model with
the RTL layout (luma stride RSTR_Y words, Cb at RBASE_CB, Cr at RBASE_CR); mvp comes from the golden."""
import os
import sys

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, ReadOnly, FallingEdge

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')
sys.path.insert(0, os.path.join(ROOT, 'golden'))
sys.path.insert(0, os.path.join(ROOT, 'tb', 'verilator'))
import h264_golden as g  # noqa: E402
import pframe as pf  # noqa: E402
from run_system import make_frame  # noqa: E402

RSTR_Y, RSTR_C, RBASE_CB, RBASE_CR = 44, 22, 6336, 7920


def word(row, xw):
    return sum(row[xw * 4 + j] << (8 * j) for j in range(4))


def refmem(Y, U, V):
    m = {}
    for y, row in enumerate(Y):
        for xw in range(len(row) // 4):
            m[y * RSTR_Y + xw] = word(row, xw)
    for base, P in ((RBASE_CB, U), (RBASE_CR, V)):
        for y, row in enumerate(P):
            for xw in range(len(row) // 4):
                m[base + y * RSTR_C + xw] = word(row, xw)
    return m


def sequences():
    rng = np.random.default_rng(9)
    out = []
    for (kind, W, H, qp, step) in (('pan', 64, 48, 26, (3, 2)), ('pan', 48, 32, 40, (-5, 1)), ('moving', 64, 32, 20, None),
                                   ('noise', 32, 32, 30, None), ('pan', 176, 32, 16, (7, -3))):
        fr = []
        for t in range(3):
            if kind == 'pan':
                y, cb, cr = make_frame('img:astronaut', W + 64, H + 64, np.random.default_rng(0), 0)
                ox, oy = 32 + step[0] * t, 32 + step[1] * t
                y, cb, cr = y[oy:oy + H, ox:ox + W], cb[oy:oy + H, ox // 2:ox // 2 + W // 2], cr[oy:oy + H, ox // 2:ox // 2 + W // 2]
            else:
                y, cb, cr = make_frame(kind, W, H, rng, t)
            Y, U, V, _ = g.pad_to_mbs(np.asarray(y).tolist(), np.asarray(cb).tolist(), np.asarray(cr).tolist())
            fr.append((Y, U, V))
        out.append((kind, W, H, qp, fr))
    return out


@cocotb.test()
async def test_me(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit='ns').start())
    dut.rst_n.value = 0
    dut.start.value = 0
    dut.pl_y.value = 0
    dut.pl_xw.value = 0
    dut.pc_comp.value = 0
    dut.pc_y.value = 0
    for _ in range(3):
        await RisingEdge(dut.clk)
    dut.rst_n.value = 1
    pf.KEEP_PRED = True
    ctx = {'Y': None, 'ref': {}, 'mby': 0}

    async def ram():           # source port: 1-cycle latency; reference port: 2-cycle (h264_refstore)
        pend = None
        rpend = []
        while True:
            await RisingEdge(dut.clk)
            await ReadOnly()
            cur = (int(dut.src_y.value), int(dut.src_xw.value))
            rpend.append(int(dut.ref_addr.value))
            await FallingEdge(dut.clk)
            if pend is not None and ctx['Y'] is not None:
                sy, sx = pend
                Yc = ctx['Y']
                dut.src_data.value = word(Yc[ctx['mby'] * 16 + sy], sx) if sx < len(Yc[0]) // 4 else 0
            if len(rpend) > 2:
                ra = rpend.pop(0)
                if ctx['Y'] is not None:
                    dut.ref_data.value = ctx['ref'].get(ra, 0xDEADBEEF)
            pend = cur
    dut.src_data.value = 0
    dut.ref_data.value = 0
    cocotb.start_soon(ram())
    n_mb = 0
    mvs = set()
    for kind, W, H, qp, fr in sequences():
        rs = pf.encode_gop(fr, qp, gop=8, deblock=True)
        for k in range(1, len(fr)):
            ref = refmem(rs[k - 1].Y, rs[k - 1].Cb, rs[k - 1].Cr)
            Ycur = fr[k][0]
            wm, hm = W // 16, H // 16
            for mi in rs[k].mb_info:
                mbx, mby = mi['mbx'], mi['mby']
                await FallingEdge(dut.clk)
                dut.mbx.value, dut.mby.value, dut.w_mbs.value, dut.h_mbs.value = mbx, mby, wm, hm
                dut.qp.value = qp
                dut.mvp_x.value = mi['mvp'][0] & 0xff
                dut.mvp_y.value = mi['mvp'][1] & 0xff
                ctx['Y'], ctx['ref'], ctx['mby'] = Ycur, ref, mby
                for _ in range(3):
                    await FallingEdge(dut.clk)
                dut.start.value = 1
                await FallingEdge(dut.clk)
                dut.start.value = 0
                ctx['Y'], ctx['ref'], ctx['mby'] = Ycur, ref, mby
                cyc = 0
                while True:
                    await RisingEdge(dut.clk)
                    await ReadOnly()
                    done = int(dut.done.value)
                    await FallingEdge(dut.clk)
                    cyc += 1
                    if done:
                        break
                    assert cyc < 8000, 'ME hung'
                tag = f'{kind} {W}x{H} qp{qp} pic{k} mb({mbx},{mby})'
                mvx, mvy = dut.mv_x.value.to_signed(), dut.mv_y.value.to_signed()
                if (mvx, mvy) != mi['mv']:
                    R0 = rs[k - 1].Y
                    for r in range(32):
                        exp_row = [R0[min(max(mby * 16 - 8 + r, 0), H - 1)][min(max(mbx * 16 - 8 + x, 0), W - 1)] for x in range(32)]
                        v = int(dut.win[r].value)
                        got_row = [(v >> (8 * x)) & 255 for x in range(32)]
                        if got_row != exp_row:
                            dut._log.error(f'  window row {r}: got {got_row[:12]} exp {exp_row[:12]}')
                            break
                    for y in range(16):
                        v = int(dut.srcm[y].value)
                        got = [(v >> (8 * x)) & 255 for x in range(16)]
                        exp = [Ycur[mby * 16 + y][mbx * 16 + x] for x in range(16)]
                        if got != exp:
                            dut._log.error(f'  src row {y}: got {got[:8]} exp {exp[:8]}')
                            break
                    lam = pf.LAMBDA[qp]
                    srcb = [Ycur[mby * 16 + y][mbx * 16 + x] for y in range(16) for x in range(16)]
                    for (qx, qy) in ((mvx, mvy), mi['mv']):
                        p_ = pf.pred_luma(rs[k - 1].Y, mbx * 16, mby * 16, qx // 4, qy // 4, W, H)
                        sd = sum(abs(a - b) for a, b in zip(srcb, p_))
                        dut._log.error(f'  golden cost of {(qx, qy)}: sad {sd} + {lam}*{pf.se_bits(qx - mi["mvp"][0]) + pf.se_bits(qy - mi["mvp"][1])}')
                    dut._log.error(f'{tag} cyc {cyc} best_c {int(dut.best_c.value)} sad {int(dut.sad.value)} mvp {mi["mvp"]}')
                assert (mvx, mvy) == mi['mv'], (tag, (mvx, mvy), mi['mv'])
                mvs.add(mi['mv'])
                # luma prediction
                for y in range(16):
                    for xw in range(4):
                        dut.pl_y.value, dut.pl_xw.value = y, xw
                        await FallingEdge(dut.clk)
                        await FallingEdge(dut.clk)
                        got = int(dut.pl_data.value)
                        exp = sum(mi['lp'][y * 16 + xw * 4 + j] << (8 * j) for j in range(4))
                        if got != exp:
                            row = [mi['lp'][y * 16 + i] for i in range(16)]
                            dut._log.error(f"{tag} mv {mi['mv']} row {y} golden {row}")
                            for x2 in range(4):
                                dut.pl_xw.value = x2
                                await FallingEdge(dut.clk)
                                await FallingEdge(dut.clk)
                                v = int(dut.pl_data.value)
                                dut._log.error(f"  rtl word {x2}: {[(v >> (8 * j)) & 255 for j in range(4)]}")
                            ref0 = rs[k - 1].Y
                            dut._log.error(f"  ref rows 0..2 x 0..15: {[ref0[r][:16] for r in range(3)]}")
                        assert got == exp, (tag, 'luma pred', y, xw, hex(got), hex(exp))
                for c in range(2):
                    for y in range(8):
                        dut.pc_comp.value, dut.pc_y.value = c, y
                        await FallingEdge(dut.clk)
                        await FallingEdge(dut.clk)
                        v = int(dut.pc_data.value)
                        for x in range(8):
                            got = (v >> (8 * x)) & 255
                            assert got == mi['cp'][c][y * 8 + x], (tag, 'chroma pred', c, y, x, got, mi['cp'][c][y * 8 + x])
                n_mb += 1
    dut._log.info(f'{n_mb} MBs: mv, 16x16 luma and 2x8x8 chroma prediction == golden; {len(mvs)} distinct mvs; '
                  f'last MB {cyc} cycles')
    assert len(mvs) > 10
