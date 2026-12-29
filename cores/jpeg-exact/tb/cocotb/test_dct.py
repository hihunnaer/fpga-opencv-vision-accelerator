"""dct2d unit test: level-shiftable samples of every block -> 2-D islow FDCT
coefficients, compared with jpeg_ref taps['coefs'] (and the tag/nat/order fields).

in  {last_blk, comp[1:0], sample[7:0]}  (row-major inside a block)
out {last_blk, comp[1:0], nat[5:0], coef[15:0]}  column by column, nat = u*8+k
"""
import cocotb

from tbcommon import (XVAL, Traffic, Results, golden, qt_q, run_stream, start, u, sext, idle, COL_ORDER)

# (content, w, h, color)
CASES = [
    ('camera', 64, 64, False),
    ('noise', 17, 23, False),
    ('checker', 24, 16, False),
    ('astronaut', 64, 48, True),
    ('noise', 16, 16, True),
    ('flat0', 9, 1, False),
    ('flat255', 8, 8, True),
    ('checker', 16, 8, True),
    ('noise', 64, 64, True),
    ('coffee', 40, 24, True),
    ('text', 64, 64, False),
]


def stimulus(taps):
    shifted = taps['shifted']
    comp = taps['comp']
    n = shifted.shape[0]
    items, exp = [], []
    for b in range(n):
        last = int(b == n - 1)
        c = int(comp[b])
        for v in (shifted[b] + 128).reshape(-1):
            items.append((last << 10) | (c << 8) | int(v))
        flat = taps['coefs'][b].reshape(-1)
        for nat in COL_ORDER:
            exp.append((last, c, nat, int(flat[nat])))
    return items, exp


@cocotb.test()
async def test_dct(dut):
    res = Results('test_dct', 'coefficients')
    await start(dut)
    dut.in_valid.value = 0
    dut.out_ready.value = 0
    for i, (content, w, h, color) in enumerate(CASES):
        _, taps = golden(content, w, h, color, qt_q(75))
        items, exp = stimulus(taps)
        tr = Traffic.pick(1000 + i, i)

        def drive(x):
            dut.in_data.value = x

        def read():
            d = u(dut.out_data)
            if d == XVAL:
                return 'X'
            return (d >> 24) & 1, (d >> 22) & 3, (d >> 16) & 63, sext(d, 16)

        outs, extra, cyc, _ = await run_stream(dut, items, drive, dut.in_valid, dut.in_ready,
                                               dut.out_valid, dut.out_ready, read, tr, n_out=len(exp))
        mism = res.compare(dut._log, f'{content}_{w}x{h}_{"c444" if color else "gray"}', outs, exp, extra,
                           fmt=lambda k: f'blk {k // 64} pos {k % 64} (last,comp,nat,coef)')
        res.case(f'{content}_{w}x{h}_{"c444" if color else "gray"}', len(exp), mism, cyc, tr,
                 blocks=len(exp) // 64)
        await idle(dut, 4)
    res.finish(dut._log)
