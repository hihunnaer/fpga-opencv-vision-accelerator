"""Crafted baseline JPEG streams for the decoder case matrix (v3.0, review findings B33-B36).

A small writer (any coefficient values, Huffman tables with every RS symbol) and generators for
streams no quantising encoder writes but libjpeg-turbo decodes without warnings:
  * extreme coefficients (dequantised values beyond 16 bits, IDCT outputs far outside 0..255),
  * DC sizes 12..15 / AC sizes 11..15, a run that passes coefficient 63, a ZRL past 63,
and variants of Pillow files: RGB colour space (Adobe transform 0, R/G/B component IDs),
DHT segments removed (Motion-JPEG style), JFIF + R/G/B IDs (still YCbCr).
All generators are deterministic (seeded); the reference is always Pillow's decode.
"""
import io
import struct

import numpy as np
from PIL import Image


def seg(m, payload):
    return bytes([0xFF, m]) + struct.pack('>H', len(payload) + 2) + payload


def dqt(tq, q_zz):
    return seg(0xDB, bytes([tq]) + bytes(q_zz))


def dht(tc, th, bits, vals):
    return seg(0xC4, bytes([(tc << 4) | th]) + bytes(bits) + bytes(vals))


def sof(w, h, comps):          # comps: (id, hv, tq)
    return seg(0xC0, struct.pack('>BHHB', 8, h, w, len(comps)) + b''.join(bytes(c) for c in comps))


def sos(sc):                   # sc: (id, td, ta)
    return seg(0xDA, bytes([len(sc)]) + b''.join(bytes([i, (d << 4) | a]) for i, d, a in sc) + bytes([0, 63, 0]))


def flat_table(symbols):
    """A table with every symbol at length 8 (up to 255 symbols: next code 255 < 256, not over-full)."""
    symbols = sorted(set(symbols))
    assert len(symbols) <= 255
    bits = [0] * 16
    bits[7] = len(symbols)
    codes = {s: (i, 8) for i, s in enumerate(symbols)}
    return bits, symbols, codes


DC_SYMS = list(range(16))
AC_SYMS = [0x00, 0xF0] + [(r << 4) | s for r in range(16) for s in range(1, 16)]
DCT = flat_table(DC_SYMS)
ACT = flat_table(AC_SYMS)


class BitWriter:
    def __init__(self):
        self.out, self.acc, self.n = bytearray(), 0, 0

    def put(self, v, n):
        for i in range(n - 1, -1, -1):
            self.acc = (self.acc << 1) | ((v >> i) & 1)
            self.n += 1
            if self.n == 8:
                self.out.append(self.acc)
                if self.acc == 0xFF:
                    self.out.append(0)
                self.acc, self.n = 0, 0

    def flush(self):
        while self.n:
            self.put(1, 1)
        return bytes(self.out)


def magnitude(v):
    if v == 0:
        return 0, 0
    s = abs(v).bit_length()
    return s, (v if v > 0 else v + (1 << s) - 1)


def encode_block(bw, tokens):
    """tokens: ('dc', diff) then ('ac', run, value) / ('zrl',) / ('eob',)."""
    for t in tokens:
        if t[0] == 'dc':
            s, b = magnitude(t[1])
            c, L = DCT[2][s]
            bw.put(c, L)
            bw.put(b, s)
        elif t[0] == 'ac':
            s, b = magnitude(t[2])
            c, L = ACT[2][(t[1] << 4) | s]
            bw.put(c, L)
            bw.put(b, s)
        elif t[0] == 'raw':             # arbitrary bits (e.g. a code that matches nothing)
            bw.put(t[1], t[2])
        elif t[0] == 'zrl':
            c, L = ACT[2][0xF0]
            bw.put(c, L)
        else:
            c, L = ACT[2][0x00]
            bw.put(c, L)


def gray_file(w, h, q_zz, blocks):
    bw = BitWriter()
    for toks in blocks:
        encode_block(bw, toks)
    return (b'\xff\xd8' + dqt(0, q_zz) + sof(w, h, [(1, 0x11, 0)]) + dht(0, 0, DCT[0], DCT[1]) +
            dht(1, 0, ACT[0], ACT[1]) + sos([(1, 0, 0)]) + bw.flush() + b'\xff\xd9')


def random_block(rng, extreme):
    hi = 32767 if extreme else 2047
    toks = [('dc', int(rng.integers(-hi, hi + 1)))]
    k = 1
    while k < 64 and rng.random() > 0.25:
        run = int(rng.integers(0, 6))
        if k + run > 63:
            break
        k += run
        lim = int(rng.choice([31, 1023, 32767 if extreme else 1023]))
        toks.append(('ac', run, int(rng.integers(1, lim + 1)) * (1 if rng.random() < 0.5 else -1)))
        k += 1
    if k < 64:
        toks.append(('eob',))
    return toks


def coef_case(seed):
    """Gray file, 1..4 x 1..3 blocks, random Q, coefficients up to 15 bits (extreme)."""
    rng = np.random.default_rng(1000 + seed)
    bx, by = int(rng.integers(1, 5)), int(rng.integers(1, 4))
    w, h = 8 * bx - int(rng.integers(0, 8)), 8 * by - int(rng.integers(0, 8))
    q = [int(x) for x in rng.integers(1, 256, 64)] if seed % 3 else [int(x) for x in rng.integers(1, 9, 64)]
    extreme = seed % 2 == 0
    return gray_file(max(w, 1), max(h, 1), q, [random_block(rng, extreme) for _ in range(bx * by)])


def special_case(name):
    q1 = [1] * 64
    if name == 'run_past63':        # k = 60, run 7 -> lands on 63 (libjpeg: position 63, block ends)
        return gray_file(8, 8, q1, [[('dc', 40)] + [('ac', 0, 3)] * 59 + [('ac', 7, -9)]])
    if name == 'ac_size11':
        return gray_file(8, 8, q1, [[('dc', 0), ('ac', 0, 1500), ('ac', 3, -2047), ('eob',)]])
    if name == 'ac_size15':
        return gray_file(16, 8, [1] * 64, [[('dc', 0), ('ac', 0, 30000), ('eob',)], [('dc', 7), ('ac', 5, -32767), ('eob',)]])
    if name == 'dc_size12':
        return gray_file(16, 8, q1, [[('dc', 3000), ('eob',)], [('dc', -4000), ('ac', 1, 5), ('eob',)]])
    if name == 'zrl_past63':        # k = 50, ZRL -> k = 66: block ends without EOB
        return gray_file(8, 8, q1, [[('dc', 10)] + [('ac', 0, 2)] * 49 + [('zrl',)]])
    if name == 'dc_only_wrap':      # DC-only block whose in0 << 2 wraps in 16-bit lanes
        return gray_file(16, 8, [10] * 64, [[('dc', 1500), ('eob',)], [('dc', -2400), ('eob',)]])
    if name == 'ac_deq_zero':       # AC coefficient 512 x Q 128 = 65536: zero after vpmullw, not DC-only
        q = [10] * 64
        q[2] = 128
        return gray_file(8, 8, q, [[('dc', 1500), ('ac', 1, 512), ('eob',)]])
    if name == 'bad_code':          # 17 one-bits where block 3's DC code belongs: libjpeg decodes
        rng = np.random.default_rng(77)  # symbol 0 (silently on its fast path), so the frame continues
        blocks = [random_block(rng, False) for _ in range(256)]
        blocks[3] = [('raw', (1 << 17) - 1, 17)] + blocks[3][1:]
        return gray_file(128, 128, [int(x) for x in rng.integers(1, 30, 64)], blocks)
    raise KeyError(name)


SPECIALS = ['bad_code', 'run_past63', 'ac_size11', 'ac_size15', 'dc_size12', 'zrl_past63', 'dc_only_wrap', 'ac_deq_zero']


def pillow_file(img, sub, q=80, **kw):
    b = io.BytesIO()
    Image.fromarray(img).save(b, 'JPEG', quality=q, subsampling=sub, **kw)
    return b.getvalue()


def strip_segments(data, markers):
    """Remove every header segment whose marker is in `markers` (before SOS)."""
    out, i = bytearray(data[:2]), 2
    while True:
        m, L = data[i + 1], (data[i + 2] << 8) | data[i + 3]
        if m == 0xDA:
            return bytes(out) + data[i:]
        if m not in markers:
            out += data[i:i + 2 + L]
        i += 2 + L


def set_ids(data, ids):
    """Rewrite the component IDs in SOF0 and SOS."""
    b = bytearray(data)
    i = b.index(b'\xff\xc0')
    for c in range(3):
        b[i + 10 + 3 * c] = ids[c]
    j = b.index(b'\xff\xda')
    for c in range(3):
        b[j + 5 + 2 * c] = ids[c]
    return bytes(b)


def colour_case(name, img):
    if name == 'keep_rgb_444':      # Pillow keep_rgb: Adobe APP14 transform 0, no JFIF
        return pillow_file(img, 0, keep_rgb=True)
    if name == 'rgb_ids_420':       # no JFIF / Adobe, component IDs 'R','G','B' -> RGB
        return set_ids(strip_segments(pillow_file(img, 2), {0xE0}), b'RGB')
    if name == 'rgb_ids_444':
        return set_ids(strip_segments(pillow_file(img, 0), {0xE0}), b'RGB')
    if name == 'jfif_rgb_ids_444':  # JFIF present: YCbCr whatever the IDs
        return set_ids(pillow_file(img, 0), b'RGB')
    if name == 'hdr_rst_dnl_dri0_444':  # RST0 and DNL between segments, DRI with interval 0,
        d = pillow_file(img, 0)           # an unused DHT table Th=2: libjpeg ignores all of them
        i = d.index(b'\xff\xdb')
        extra = (b'\xff\xd0' + seg(0xDC, b'\x00\x28') + seg(0xDD, b'\x00\x00') +
                 dht(0, 2, [0, 1, 1] + [0] * 13, [0, 1]))
        return d[:i] + extra + d[i:]
    if name == 'nodht_444':
        return strip_segments(pillow_file(img, 0, q=75), {0xC4})
    if name == 'nodht_420':
        return strip_segments(pillow_file(img, 2, q=75), {0xC4})
    raise KeyError(name)


COLOURS = ['hdr_rst_dnl_dri0_444', 'keep_rgb_444', 'rgb_ids_420', 'rgb_ids_444', 'jfif_rgb_ids_444', 'nodht_444', 'nodht_420']
