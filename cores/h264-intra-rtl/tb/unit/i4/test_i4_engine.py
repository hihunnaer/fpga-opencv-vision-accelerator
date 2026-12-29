"""h264_i4_engine vs golden/intra4x4.py i4_path(), macroblock by macroblock.

The MB context (unfiltered reconstruction of the neighbours, 4x4 modes of the neighbour MBs)
is taken from a complete golden encode with Intra4x4 enabled, so every MB sees exactly the
neighbours it has inside the real encoder: picture edges, top-right availability at the right
picture edge, I16 / I_PCM neighbours (mode 2), all 9 modes, QP 0..51 (I4 levels never exceed 2063, see the end of the test).
Checked per MB: every level-buffer word (block b row r), every reconstructed row, the 16 modes,
prev_intra4x4_pred_mode_flag / rem codes, total cost, coded 8x8 pattern, big flag."""
import os
import random
import sys

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, ReadOnly

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')
sys.path.insert(0, os.path.join(ROOT, 'golden'))
import h264_golden as g  # noqa: E402
import testimages as ti  # noqa: E402
from intra4x4 import i4_path  # noqa: E402
from h264_golden import BLK_XY  # noqa: E402

LEVEL_MAX = 2063


def pack8(v):
    return sum((x & 0xFF) << (8 * i) for i, x in enumerate(v))


def s13(x):
    x &= 0x1FFF
    return x - 0x2000 if x & 0x1000 else x


def frames():
    """(name, Y, U, V, qp) list: natural images, synthetic patterns, noise (big levels)."""
    out = []
    names = ['astronaut', 'camera', 'brick', 'text', 'checker4', 'grad_diag', 'noise_mixed', 'coffee']
    qps = [0, 6, 12, 17, 22, 26, 28, 31, 36, 40, 45, 51]
    k = 0
    for nm in names:
        for q in (qps[k % len(qps)], qps[(k + 5) % len(qps)]):
            _, Y, U, V = ti.get_test_image(nm, 64, 48)
            out.append((nm, Y, U, V, q))
            k += 1
    rng = random.Random(5)
    import numpy as np
    for it in range(3):
        r = np.random.default_rng(it)
        Y = r.integers(0, 256, (32, 48)); U = r.integers(0, 256, (16, 24)); V = r.integers(0, 256, (16, 24))
        out.append((f'noise{it}', Y, U, V, rng.choice([0, 2, 4])))
    return out


@cocotb.test()
async def test_i4_engine(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit='ns').start())
    dut.rst_n.value = 0
    dut.start.value = 0
    dut.src_data.value = 0
    dut.inter.value = 0           # intra mode (inter mode is covered with the P-picture tests)
    dut.pred_data.value = 0
    for _ in range(3):
        await RisingEdge(dut.clk)
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)
    n_mb = n_big = 0
    mode_hist = [0] * 9
    for name, Y, U, V, qp in frames():
        H, W = Y.shape
        wm, hm = W // 16, H // 16
        r = g.encode_frame(Y.astype(int).tolist(), U.astype(int).tolist(), V.astype(int).tolist(), qp, i4=True)
        Yu = r.Yu
        m4 = [[2] * (wm * 4) for _ in range(hm * 4)]
        for mi in r.mb_info:
            if mi['i4']:
                for b in range(16):
                    gx, gy = BLK_XY[b][0] // 4, BLK_XY[b][1] // 4
                    m4[mi['mby'] * 4 + gy][mi['mbx'] * 4 + gx] = mi['modes'][b]
        Yl = Y.astype(int).tolist()
        for mby in range(hm):
            for mbx in range(wm):
                x0, y0 = mbx * 16, mby * 16
                src = [Yl[y0 + y][x0 + x] for y in range(16) for x in range(16)]
                exp = i4_path(src, Yu, mbx, mby, wm, qp, m4)
                # drive the MB context
                dut.qp.value = qp
                dut.avail_a.value = int(mbx > 0)
                dut.avail_b.value = int(mby > 0)
                dut.avail_tr.value = int(mby > 0 and mbx < wm - 1)
                dut.top_y.value = pack8(Yu[y0 - 1][x0:x0 + 16]) if mby > 0 else 0
                dut.top_right.value = pack8(Yu[y0 - 1][x0 + 16:x0 + 20]) if (mby > 0 and mbx < wm - 1) else 0
                dut.tl_y.value = Yu[y0 - 1][x0 - 1] if (mby > 0 and mbx > 0) else 0
                dut.left_y.value = pack8([Yu[y0 + y][x0 - 1] for y in range(16)]) if mbx > 0 else 0
                ml = [m4[mby * 4 + rr][mbx * 4 - 1] for rr in range(4)] if mbx > 0 else [0] * 4
                mt = [m4[mby * 4 - 1][mbx * 4 + c] for c in range(4)] if mby > 0 else [0] * 4
                dut.mode_left.value = sum(v << (4 * i) for i, v in enumerate(ml))
                dut.mode_top.value = sum(v << (4 * i) for i, v in enumerate(mt))
                await RisingEdge(dut.clk)
                dut.start.value = 1
                await RisingEdge(dut.clk)
                dut.start.value = 0
                lev = {}
                rec = {}
                cyc = 0
                pend = None
                while True:
                    await ReadOnly()
                    sy, sx = int(dut.src_y.value), int(dut.src_xw.value)
                    if int(dut.lw_we.value):
                        a = int(dut.lw_addr.value)
                        d = int(dut.lw_data.value)
                        lev[a] = [s13(d >> (13 * k)) for k in range(4)]
                    if int(dut.rw_we.value):
                        rec[(int(dut.rw_y.value), int(dut.rw_xw.value))] = int(dut.rw_data.value)
                    done = int(dut.done.value)
                    await RisingEdge(dut.clk)
                    # 1-cycle source RAM
                    dut.src_data.value = pack8(src[sy * 16 + sx * 4: sy * 16 + sx * 4 + 4])
                    cyc += 1
                    if done:
                        break
                    assert cyc < 5000, 'engine hung'
                tag = f'{name} qp{qp} mb({mbx},{mby})'
                big = exp['big'] > LEVEL_MAX
                assert int(dut.big.value) == int(big), (tag, 'big')
                n_big += big
                n_mb += 1
                if big:      # I_PCM: after the first oversized block golden and RTL legitimately diverge
                    continue
                modes = int(dut.modes.value)
                mcode = int(dut.mcode.value)
                for b in range(16):
                    assert (modes >> (4 * b)) & 15 == exp['modes'][b], (tag, 'mode', b)
                    code = (mcode >> (4 * b)) & 15
                    assert code >> 3 == exp['flag'][b], (tag, 'flag', b)
                    if not exp['flag'][b]:
                        assert code & 7 == exp['rem'][b], (tag, 'rem', b)
                    for rr in range(4):
                        assert lev[b * 4 + rr] == exp['lev'][b][rr * 4:rr * 4 + 4], (tag, 'lev', b, rr)
                    mode_hist[exp['modes'][b]] += 1
                for y in range(16):
                    for xw in range(4):
                        assert rec[(y, xw)] == pack8(exp['rec'][y * 16 + xw * 4:y * 16 + xw * 4 + 4]), (tag, 'rec', y, xw)
                assert int(dut.cost.value) == exp['cost'], (tag, 'cost', int(dut.cost.value), exp['cost'])
                cbp8 = sum(1 << i for i in range(4) if any(any(exp['lev'][b]) for b in range(4 * i, 4 * i + 4)))
                assert int(dut.cbp8.value) == cbp8, (tag, 'cbp8')
    dut._log.info(f'{n_mb} MBs, 0 mismatches; MBs with |level| > 2063: {n_big}; mode histogram {mode_hist}; '
                  f'last MB {cyc} cycles')
    # Intra4x4 levels cannot exceed 2063 with 8-bit samples: the largest is |W00| = 16*255 = 4080
    # at QP 0 -> (4080*13107 + f) >> 15 = 1632 (I16 reaches it through the DC Hadamard), so big
    # stays 0 here; the I_PCM path of I_NxN MBs is driven by chroma and covered by the system gate.
    assert n_big == 0 and min(mode_hist) > 0
