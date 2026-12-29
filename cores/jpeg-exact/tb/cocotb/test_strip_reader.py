"""strip_reader unit test: raster pixels {eof, eol, Cr, Cb, Y} -> block samples
{last_blk, comp, sample} in MCU order, compared with taps['shifted'] + 128 (which
includes libjpeg edge replication to multiples of 8) and the comp / last_blk tags.

Gray frames carry random junk in the Cb/Cr bytes (must be ignored).  Frames of
different size / mode run back-to-back in one instance, each after a frame_start pulse.
"""
import numpy as np
import cocotb

from tbcommon import XVAL, Traffic, Results, golden, qt_q, run_stream, start, u, idle, pulse, jr

# (content, w, h, color)
CASES = [
    ('camera', 17, 23, False),
    ('astronaut', 17, 23, True),
    ('noise', 9, 1, True),
    ('noise', 1, 1, False),
    ('coffee', 1, 1, True),
    ('chelsea', 7, 5, False),
    ('rocket', 33, 9, True),
    ('noise', 8, 8, False),
    ('ramp', 16, 17, False),
    ('astronaut', 64, 64, True),
    ('noise', 2048, 1, False),
]


@cocotb.test()
async def test_strip_reader(dut):
    res = Results('test_strip_reader', 'samples')
    await start(dut)
    dut.in_valid.value = 0
    dut.out_ready.value = 0
    dut.frame_start.value = 0
    junk = np.random.default_rng(55)
    for i, (content, w, h, color) in enumerate(CASES):
        img, taps = golden(content, w, h, color, qt_q(75))
        a = img.astype(np.int64)
        if color:
            ycc = jr.rgb2ycc(a)
            pix = ycc[..., 0] | (ycc[..., 1] << 8) | (ycc[..., 2] << 16)
        else:
            pix = a | (junk.integers(0, 1 << 16, a.shape) << 8)
        items = []
        for y in range(h):
            for x in range(w):
                eol = int(x == w - 1)
                eof = int(eol and y == h - 1)
                items.append((eof << 25) | (eol << 24) | int(pix[y, x]))
        sh = taps['shifted']
        n = sh.shape[0]
        exp = []
        for b in range(n):
            last, c = int(b == n - 1), int(taps['comp'][b])
            exp += [(last, c, int(v)) for v in (sh[b] + 128).reshape(-1)]

        dut.mode.value = int(color)
        dut.width.value = w
        await pulse(dut, dut.frame_start)
        tr = Traffic.pick(5000 + i, i)

        def drive(x):
            dut.in_data.value = x

        def read():
            d = u(dut.out_data)
            if d == XVAL:
                return 'X'
            return (d >> 10) & 1, (d >> 8) & 3, d & 0xFF

        outs, extra, cyc, nin = await run_stream(dut, items, drive, dut.in_valid, dut.in_ready,
                                                 dut.out_valid, dut.out_ready, read, tr, n_out=len(exp))
        mism = res.compare(dut._log, f'{content}_{w}x{h}_{"c444" if color else "gray"}', outs, exp, extra,
                           fmt=lambda k: f'blk {k // 64} (r{k % 64 // 8},c{k % 8}) (last,comp,sample)')
        if nin != len(items):
            mism += 1
            res.err(dut._log, f'{content}_{w}x{h}: only {nin}/{len(items)} pixels accepted')
        res.case(f'{content}_{w}x{h}_{"c444" if color else "gray"}', len(exp), mism, cyc, tr,
                 pixels=len(items), blocks=n)
        await idle(dut, 3)
    res.finish(dut._log)
