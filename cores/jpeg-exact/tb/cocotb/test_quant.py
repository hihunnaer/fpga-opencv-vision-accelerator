"""quantizer unit test (through tb/cocotb/tb_quant.sv, which holds the qtable RAM).

Feeds taps['coefs'] in the RTL dct2d order (column by column, nat = u*8+k) with
{last_blk, comp} tags and compares every output with taps['quant'] (Y -> table 0,
Cb/Cr -> table 1), for quality tables (q=1, 50, 100), random uniform / small tables,
plus a synthetic set of random coefficients over the full |coef| <= 16000 range.

in  {last_blk, comp[1:0], nat[5:0], coef[15:0]}
out {last_blk, comp[1:0], nat[5:0], q[11:0]}
"""

import numpy as np
import cocotb
from cocotb.triggers import FallingEdge

from tbcommon import (XVAL, Traffic, Results, golden, qt_q, qt_rand, run_stream, start, u, sext, idle,
                      COL_ORDER, jr, C)

# (content, w, h, color, qtables, label)
CASES = [
    ('noise', 16, 16, True, qt_q(100), 'q100'),
    ('camera', 64, 32, False, qt_q(1), 'q1'),
    ('astronaut', 24, 24, True, qt_q(50), 'q50'),
    ('checker', 17, 23, True, qt_rand(3), 'rqt3'),
    ('noise', 32, 32, False, qt_rand(7, 'small'), 'rqt7s'),
    ('coffee', 16, 16, True, qt_rand(11), 'rqt11'),
    ('flat_rand', 9, 9, True, qt_q(1), 'q1'),
    ('noise', 8, 8, True, [[1] * 64, [255] * 64], 'all1_all255'),
]


async def load_tables(dut, qt):
    for t in range(2):
        for nat in range(64):
            await FallingEdge(dut.clk)
            dut.qt_we.value = 1
            dut.qt_waddr.value = (t << 6) | nat
            dut.qt_wdata.value = int(qt[t][nat])
    await FallingEdge(dut.clk)
    dut.qt_we.value = 0


def stimulus(coefs, comp, quant):
    n = coefs.shape[0]
    items, exp = [], []
    for b in range(n):
        last, c = int(b == n - 1), int(comp[b])
        cf, qf = coefs[b].reshape(-1), quant[b].reshape(-1)
        for nat in COL_ORDER:
            items.append((last << 24) | (c << 22) | (nat << 16) | (int(cf[nat]) & 0xFFFF))
            exp.append((last, c, nat, int(qf[nat])))
    return items, exp


def synthetic(seed, nblk=48):
    rng = np.random.default_rng(seed)
    coefs = rng.integers(-16000, 16001, (nblk, 8, 8)).astype(np.int64)
    # mix in exact rounding boundaries: multiples of 8Q +/- 4Q
    comp = rng.integers(0, 3, nblk)
    qt = [C.random_qtable(seed + 1), C.random_qtable(seed + 2)]
    for b in range(0, nblk, 3):
        q8 = np.asarray(qt[0 if comp[b] == 0 else 1]).reshape(8, 8) * 8
        k = rng.integers(-15, 16, (8, 8))
        coefs[b] = np.clip(k * q8 + (q8 >> 1) + rng.integers(-1, 2, (8, 8)), -16000, 16000)
    quant = np.empty_like(coefs)
    for b in range(nblk):
        quant[b] = jr.quantize(coefs[b], qt[0 if comp[b] == 0 else 1])
    return coefs, comp, quant, qt


@cocotb.test()
async def test_quant(dut):
    res = Results('test_quant', 'coefficients')
    await start(dut)
    dut.in_valid.value = 0
    dut.out_ready.value = 0
    dut.qt_we.value = 0
    runs = []
    for content, w, h, color, qt, label in CASES:
        _, taps = golden(content, w, h, color, qt)
        runs.append((f'{content}_{w}x{h}_{"c444" if color else "gray"}_{label}', taps['coefs'],
                     taps['comp'], taps['quant'], qt))
    for k in range(2):
        coefs, comp, quant, qt = synthetic(500 + k)
        runs.append((f'synthetic_random_{k}', coefs, comp, quant, qt))

    for i, (name, coefs, comp, quant, qt) in enumerate(runs):
        await load_tables(dut, qt)
        items, exp = stimulus(coefs, comp, quant)
        tr = Traffic.pick(2000 + i, i)

        def drive(x):
            dut.in_data.value = x

        def read():
            d = u(dut.out_data)
            if d == XVAL:
                return 'X'
            return (d >> 20) & 1, (d >> 18) & 3, (d >> 12) & 63, sext(d, 12)

        outs, extra, cyc, _ = await run_stream(dut, items, drive, dut.in_valid, dut.in_ready,
                                               dut.out_valid, dut.out_ready, read, tr, n_out=len(exp))
        mism = res.compare(dut._log, name, outs, exp, extra,
                           fmt=lambda k: f'blk {k // 64} pos {k % 64} coef {sext(items[k], 16)} (last,comp,nat,q)')
        nz = int(np.count_nonzero(quant))
        res.case(name, len(exp), mism, cyc, tr, nonzero=nz)
        await idle(dut, 4)
    res.finish(dut._log)
