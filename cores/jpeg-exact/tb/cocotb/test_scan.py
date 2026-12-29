"""Entropy back end unit test: huff_enc -> skid_buf -> bit_packer -> byte_stuffer
(tb/cocotb/tb_scan.sv) fed with the golden symbols; output bytes compared with
taps['scan'] (0xFF-stuffed, 1-padded) and the `last` flag (final byte only; it moves
onto the stuffed 0x00 when the final scan byte is 0xFF).  Several frames run
back-to-back through the same instance (no reset in between).

Corner cases searched deterministically: scan ending byte-aligned (no padding),
final padded byte == 0xFF, final byte-aligned byte == 0xFF.
"""
import numpy as np
import cocotb

from tbcommon import XVAL, Traffic, Results, golden, qt_q, qt_rand, run_stream, start, u, idle, jr, C

CASES = [
    ('noise', 16, 16, True, qt_q(100), 'q100'),
    ('camera', 64, 64, False, qt_q(75), 'q75'),
    ('astronaut', 32, 32, True, qt_q(90), 'q90'),
    ('checker', 16, 16, False, qt_q(95), 'q95'),
    ('noise', 32, 32, False, [C.crafted_qtable(62)] * 2, 'z62'),
    ('flat_rand', 17, 23, True, qt_q(50), 'q50'),
    ('noise', 8, 8, False, [[1] * 64] * 2, 'all1'),
    ('coffee', 24, 16, True, qt_rand(21), 'rqt21'),
]


def sym_words(symbols, comp):
    words = []
    nb = len(symbols)
    for b, syms in enumerate(symbols):
        tbl = int(comp[b] != 0)
        for j, (run, size, v) in enumerate(syms):
            last = int(b == nb - 1 and j == len(syms) - 1)
            mag = (v if v >= 0 else v - 1) & ((1 << size) - 1) if size else 0
            dc = int(run < 0)
            rs = size if dc else (run << 4) | size
            words.append((last << 22) | (tbl << 21) | (dc << 20) | (rs << 12) | mag)
    return words


def total_bits(symbols, comp):
    n = 0
    for b, syms in enumerate(symbols):
        for sy in syms:
            n += sum(ln for _, ln in jr.sym_bits(sy, int(comp[b] != 0)))
    return n


def find_corners():
    """Small noise images whose scan ends (a) byte-aligned, (b) padded with final
    byte 0xFF, (c) byte-aligned with final byte 0xFF."""
    want = {'aligned': None, 'pad_ff': None, 'aligned_ff': None}
    for seed in range(3000):
        qt = [C.random_qtable(seed, 'small' if seed % 2 else 'uniform')] * 2
        img = C.make_image('noise', 8, 8, False, seed=seed)
        t = jr.encode(img, qt)
        nb = total_bits(t['symbols'], t['comp'])
        ff = t['raw_scan'][-1] == 0xFF
        key = ('aligned_ff' if ff else 'aligned') if nb % 8 == 0 else ('pad_ff' if ff else None)
        if key and want[key] is None:
            want[key] = (f'noise_8x8_seed{seed}_{key}', t, nb)
        if want['aligned'] and want['pad_ff']:
            break
    # rare one: synthesise a single luma block whose scan is byte-aligned and ends in 0xFF
    rng = np.random.default_rng(99)
    for it in range(200000):
        if want['aligned_ff'] is not None:
            break
        zz = np.zeros(64, np.int64)
        n = int(rng.integers(1, 8))
        pos = rng.choice(np.arange(1, 64), n, replace=False)
        zz[pos] = rng.integers(-40, 41, n)
        zz[0] = rng.integers(-200, 200)
        if rng.random() < 0.5:
            zz[63] = rng.choice([1, 3, 7, 15, 31, 63])
        syms, _ = jr.block_symbols(zz, 0)
        fields = [f for sy in syms for f in jr.sym_bits(sy, 0)]
        nb = sum(ln for _, ln in fields)
        if nb % 8:
            continue
        raw, scan = jr.pack_bits(fields)
        if raw[-1] == 0xFF:
            want['aligned_ff'] = (f'synthetic_block_it{it}_aligned_ff',
                                  dict(symbols=[syms], comp=[0], raw_scan=raw, scan=scan), nb)
    return [v for v in want.values() if v]


@cocotb.test()
async def test_scan(dut):
    res = Results('test_scan', 'bytes')
    await start(dut)
    dut.in_valid.value = 0
    dut.out_ready.value = 0
    runs = []
    for content, w, h, color, qt, label in CASES:
        _, taps = golden(content, w, h, color, qt)
        runs.append((f'{content}_{w}x{h}_{"c444" if color else "gray"}_{label}', taps,
                     total_bits(taps['symbols'], taps['comp'])))
    runs += find_corners()
    corners = [r[0] for r in runs[len(CASES):]]
    for i, (name, taps, nbits) in enumerate(runs):
        items = sym_words(taps['symbols'], taps['comp'])
        scan = taps['scan']
        exp = [(int(k == len(scan) - 1), b) for k, b in enumerate(scan)]
        tr = Traffic.pick(4000 + i, i)

        def drive(x):
            dut.in_data.value = x

        def read():
            d = u(dut.out_data)
            if d == XVAL:
                return 'X'
            return (d >> 8) & 1, d & 0xFF

        outs, extra, cyc, _ = await run_stream(dut, items, drive, dut.in_valid, dut.in_ready,
                                               dut.out_valid, dut.out_ready, read, tr, n_out=len(exp),
                                               drain=64)
        mism = res.compare(dut._log, name, outs, exp, extra, fmt=lambda k: f'byte {k}/{len(exp)} (last,byte)')
        res.case(name, len(exp), mism, cyc, tr, symbols=len(items), scan_bits=nbits,
                 pad_bits=(-nbits) % 8, ff_bytes=taps['raw_scan'].count(0xFF),
                 final_raw=f'0x{taps["raw_scan"][-1]:02x}')
        await idle(dut, 3)
    res.notes['corner_cases'] = corners
    res.finish(dut._log)
