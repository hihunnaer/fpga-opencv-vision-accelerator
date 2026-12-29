"""rgb2ycc unit test: UG934 RGB (G=[7:0], B=[15:8], R=[23:16]) -> {Cr, Cb, Y}
compared with jpeg_ref.rgb2ycc (libjpeg jccolor, SCALEBITS 16), with the {eof, eol}
flags passed through.  Covers all 8 0/255 corners, every grey level, single-channel
ramps, RGB triples whose Y/Cb/Cr sums sit exactly on a rounding boundary, and
random RGB values; then gray mode (mode=0: [7:0] passes through, the
upper 16 bits are zero).
"""
import numpy as np
import cocotb

from tbcommon import XVAL, Traffic, Results, run_stream, start, u, idle, jr


def rgb_sets():
    rng = np.random.default_rng(42)
    corners = np.array([[r, g, b] for r in (0, 255) for g in (0, 255) for b in (0, 255)], np.int64)
    v = np.arange(256, dtype=np.int64)
    z = np.zeros(256, np.int64)
    ramps = np.concatenate([np.stack([v, v, v], 1), np.stack([v, z, z], 1), np.stack([z, v, z], 1),
                            np.stack([z, z, v], 1), np.stack([v, 255 - v, v[::-1]], 1)])
    rnd = rng.integers(0, 256, (4000, 3)).astype(np.int64)
    return [('corners', corners), ('ramps', ramps), ('boundary', boundary_vectors(rng)), ('random', rnd)]


COEF = dict(y=(19595, 38470, 7471, 32768), cb=(-11059, -21709, 32768, (128 << 16) + 32767),
            cr=(32768, -27439, -5329, (128 << 16) + 32767))


def boundary_vectors(rng, per=200):
    """RGB triples whose Y / Cb / Cr sum lands exactly on a rounding boundary
    (fraction 0x0000 or 0xFFFF before >> 16): one-off errors in the offsets show here."""
    G, B = np.meshgrid(np.arange(256), np.arange(256), indexing='ij')
    G, B = G.ravel().astype(np.int64), B.ravel().astype(np.int64)
    out = []
    for cr_, cg, cb, off in COEF.values():
        hits = []
        for R in range(256):
            f = (cr_ * R + cg * G + cb * B + off) & 0xFFFF
            sel = np.nonzero((f == 0) | (f == 0xFFFF))[0]
            hits += [(R, int(G[i]), int(B[i])) for i in sel]
        hits = np.array(hits, np.int64)
        if len(hits) > per:
            hits = hits[rng.choice(len(hits), per, replace=False)]
        out.append(hits)
    return np.concatenate(out)


@cocotb.test()
async def test_rgb2ycc(dut):
    res = Results('test_rgb2ycc', 'pixels')
    await start(dut)
    dut.in_valid.value = 0
    dut.out_ready.value = 0
    flags_rng = np.random.default_rng(7)
    runs = [(n, a, 1) for n, a in rgb_sets()]
    runs.append(('gray_mode', np.random.default_rng(9).integers(0, 256, (1000, 3)).astype(np.int64), 0))
    for i, (name, rgb, mode) in enumerate(runs):
        flags = flags_rng.integers(0, 4, len(rgb))
        R, G, B = rgb[:, 0], rgb[:, 1], rgb[:, 2]
        items = [int((f << 24) | (r << 16) | (b << 8) | g) for f, r, g, b in zip(flags, R, G, B)]
        if mode:
            ycc = jr.rgb2ycc(rgb.reshape(-1, 1, 3)).reshape(-1, 3)
            exp = [(int(f), int(y), int(cb), int(cr)) for f, (y, cb, cr) in zip(flags, ycc)]
        else:
            exp = [(int(f), int(g), 0, 0) for f, g in zip(flags, G)]
        dut.mode.value = mode
        tr = Traffic.pick(6000 + i, i)

        def drive(x):
            dut.in_data.value = x

        def read():
            d = u(dut.out_data)
            if d == XVAL:
                return 'X'
            return (d >> 24) & 3, d & 0xFF, (d >> 8) & 0xFF, (d >> 16) & 0xFF

        outs, extra, cyc, _ = await run_stream(dut, items, drive, dut.in_valid, dut.in_ready,
                                               dut.out_valid, dut.out_ready, read, tr, n_out=len(exp))
        mism = res.compare(dut._log, name, outs, exp, extra,
                           fmt=lambda k: f'#{k} RGB={tuple(int(x) for x in rgb[k])} (flags,Y,Cb,Cr)')
        res.case(f'{name}_mode{mode}', len(exp), mism, cyc, tr)
        await idle(dut, 3)
    res.finish(dut._log)
