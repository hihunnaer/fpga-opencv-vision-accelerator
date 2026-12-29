"""symbol_gen unit test: quantized coefficients -> run/size symbols, compared with
jpeg_ref taps['symbols'] (DC run=-1, ZRL=(15,0,0), EOB=(0,0,0)), the Huffman table
select (Y -> 0, Cb/Cr -> 1) and the `last` flag (set on the final symbol of the
frame only).  Each frame starts with a frame_start pulse (DC predictors reset).

in  {last_blk, comp[1:0], nat[5:0], q[11:0]}  (fed in the RTL dct2d column order)
out {last, tbl, dc, rs[7:0], mag[11:0]}
"""
import numpy as np
import cocotb

from tbcommon import (XVAL, Traffic, Results, golden, qt_q, run_stream, start, u, idle, pulse, COL_ORDER, jr, C)

CASES = [
    ('camera', 64, 64, False, qt_q(50), 'q50'),
    ('astronaut', 32, 32, True, qt_q(75), 'q75'),
    ('noise', 16, 16, True, qt_q(100), 'q100'),
    ('flat_rand', 17, 23, True, qt_q(90), 'q90'),
    ('checker', 16, 16, False, qt_q(95), 'q95'),
    ('noise', 8, 8, False, [[1] * 64] * 2, 'all1'),
    ('noise', 32, 32, False, [C.crafted_qtable(17)] * 2, 'z17'),
    ('noise', 32, 32, False, [C.crafted_qtable(33)] * 2, 'z33'),
    ('noise', 32, 32, False, [C.crafted_qtable(62)] * 2, 'z62'),
    ('noise', 32, 32, False, [C.crafted_qtable(63)] * 2, 'z63'),
    ('noise', 9, 1, True, [C.crafted_qtable(48)] * 2, 'z48'),
]


def decode_mag(size, mag):
    if size == 0:
        return 0
    return mag if (mag >> (size - 1)) & 1 else mag - (1 << size) + 1


def synthetic(seed, nblk=60):
    """Random sparse blocks in MCU order (3 comps) with extreme DC jumps (size 11 diffs),
    AC values up to +/-1023 (size 10) and long zero runs (ZRL chains)."""
    rng = np.random.default_rng(seed)
    q = np.zeros((nblk, 64), np.int64)                 # zig-zag order
    for b in range(nblk):
        q[b, 0] = [-1024, 1016, 0, 1023, -1023][rng.integers(0, 5)]
        nnz = int(rng.integers(0, 12))
        pos = rng.choice(np.arange(1, 64), nnz, replace=False)
        vals = rng.integers(-1023, 1024, nnz)
        vals[vals == 0] = 1
        q[b, pos] = vals
    q[1, 1:] = 0
    q[1, 63] = -1                                       # 3 ZRL + run 14
    q[2, 1:] = 0
    q[2, 17] = 5                                        # ZRL then run 0
    q[3, 1:] = 0
    q[3, 16] = 1023                                     # run 15 exactly (no ZRL)
    q[-1, 63] = 7                                       # last block ends nonzero
    nat = np.zeros_like(q)
    nat[:, jr.ZIGZAG] = q
    comp = np.tile(np.arange(3), nblk // 3)
    preds = [0, 0, 0]
    syms = []
    for b in range(nblk):
        sy, preds[comp[b]] = jr.block_symbols(q[b], preds[comp[b]])
        syms.append(sy)
    return nat.reshape(-1, 8, 8), comp, syms


@cocotb.test()
async def test_symbols(dut):
    res = Results('test_symbols', 'symbols')
    await start(dut)
    dut.in_valid.value = 0
    dut.out_ready.value = 0
    dut.frame_start.value = 0
    dut.ri.value = 0          # no restart interval (DRI paths are checked by scripts/run_dri_cases.py)
    dut.nbm.value = 3
    runs = []
    for content, w, h, color, qt, label in CASES:
        _, taps = golden(content, w, h, color, qt)
        runs.append((f'{content}_{w}x{h}_{"c444" if color else "gray"}_{label}',
                     taps['quant'], taps['comp'], taps['symbols']))
    for k in range(2):
        runs.append((f'synthetic_{k}',) + synthetic(700 + k))
    tot = dict(zrl=0, eob=0, dc=0, ac=0, last_on_nonEOB=0)
    for i, (name, quant, comp, syms) in enumerate(runs):
        await pulse(dut, dut.frame_start)
        n = quant.shape[0]
        items = []
        exp = []
        for b in range(n):
            last, c = int(b == n - 1), int(comp[b])
            qf = quant[b].reshape(-1)
            for nat in COL_ORDER:
                items.append((last << 20) | (c << 18) | (nat << 12) | (int(qf[nat]) & 0xFFF))
            for j, sy in enumerate(syms[b]):
                exp.append((int(last and j == len(syms[b]) - 1), int(c != 0), tuple(int(x) for x in sy)))
        tr = Traffic.pick(3000 + i, i)

        def drive(x):
            dut.in_data.value = x

        def read():
            d = u(dut.out_data)
            if d == XVAL:
                return 'X'
            last, tbl, dc = (d >> 22) & 1, (d >> 21) & 1, (d >> 20) & 1
            rs, mag = (d >> 12) & 0xFF, d & 0xFFF
            size = rs & 15
            run = -1 if dc else rs >> 4
            if dc and rs >> 4:
                run = -100 - (rs >> 4)                   # malformed DC symbol
            if size and mag >> size:
                size = 100 + size                        # stray magnitude bits
            return (last, tbl, (run, size, decode_mag(rs & 15, mag)))

        outs, extra, cyc, _ = await run_stream(dut, items, drive, dut.in_valid, dut.in_ready,
                                               dut.out_valid, dut.out_ready, read, tr, n_out=len(exp))
        mism = res.compare(dut._log, name, outs, exp, extra, fmt=lambda k: f'symbol {k} (last,tbl,sym)')
        st = dict(zrl=sum(e[2] == (15, 0, 0) for e in exp), eob=sum(e[2] == (0, 0, 0) for e in exp),
                  dc=sum(e[2][0] == -1 for e in exp))
        st['ac'] = len(exp) - st['zrl'] - st['eob'] - st['dc']
        st['last_on_nonEOB'] = int(exp[-1][2] != (0, 0, 0))
        for k in tot:
            tot[k] += st[k]
        res.case(name, len(exp), mism, cyc, tr, blocks=n, **st)
        await idle(dut, 4)
    res.notes.update(tot)
    res.finish(dut._log)
