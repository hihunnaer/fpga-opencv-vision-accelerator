"""jpeg_dec_ref.py - bit-exact golden model of the jpeg-exact *decoder* (v3.0).

Reproduces what Pillow 13.0.0 / libjpeg-turbo 3.2.0 does with default settings
(dct_method = JDCT_ISLOW, do_fancy_upsampling = TRUE, no block smoothing for a
baseline file):
  * Annex-F canonical Huffman decoding (any DHT tables), DC prediction, run-length,
    de-zig-zag, dequantisation (coef * Q, 16-bit tables not supported: 8-bit DQT only);
  * the islow IDCT as libjpeg-turbo's AVX2 code computes it (CONST_BITS 13, PASS1_BITS 2;
    16-bit lanes, saturating packs; see idct_blocks), identical to jidctint.c for every
    block a quantising encoder can produce;
  * jdsample.c: h2v2_fancy_upsample (triangle filter, bias 8 / 7) when the downsampled
    width is > 2, otherwise h2v2_upsample (pixel replication); context rows replicate the
    first / last real chroma row (jdmainct.c);
  * jdcolor.c ycc_rgb_convert with the fixed-point tables (FIX(1.40200) ...).
Supported: baseline SOF0, 8-bit, Huffman, 1 or 3 components, sampling 4:4:4 (all 0x11),
4:2:0 (Y 0x22, Cb/Cr 0x11). Anything else raises Unsupported.
"""
import numpy as np

ZIGZAG = [0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5,
          12, 19, 26, 33, 40, 48, 41, 34, 27, 20, 13, 6, 7, 14, 21, 28,
          35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51,
          58, 59, 52, 45, 38, 31, 39, 46, 53, 60, 61, 54, 47, 55, 62, 63]


class Unsupported(Exception):
    pass


class Corrupt(Exception):
    pass


# --------------------------------------------------------------------------
# Headers
# --------------------------------------------------------------------------
# DRI / RSTn (restart intervals) are decoded when True (the RTL gained them in v3.0 stretch 1);
# when False a DRI segment is Unsupported, as in the v3.0 MVP.
DRI_SUPPORTED = True
# 4:2:2 (Y 2x1, chroma 1x1; stretch 2) is decoded when True
SUPPORT_422 = True


def parse(data):
    """Return dict with qt, huff tables (bits, vals), frame, scan, scan_offset, ri."""
    if data[:2] != b'\xff\xd8':
        raise Corrupt('no SOI')
    i = 2
    qt, dc, ac = {}, {}, {}
    frame = None
    ri = 0
    saw_jfif = saw_adobe = False
    adobe_transform = 1
    while True:
        while i < len(data) and data[i] == 0xFF and i + 1 < len(data) and data[i + 1] == 0xFF:
            i += 1                                     # fill bytes
        if i + 4 > len(data):
            raise Corrupt('truncated header')
        if data[i] != 0xFF:
            raise Corrupt(f'marker expected at {i}')
        m = data[i + 1]
        if 0xD0 <= m <= 0xD7:                      # RSTn between segments: ignored (traced) by libjpeg
            i += 2
            continue
        L = (data[i + 2] << 8) | data[i + 3]
        p = data[i + 4:i + 2 + L]
        if m == 0xDB:
            j = 0
            while j < len(p):
                pq, tq = p[j] >> 4, p[j] & 15
                if pq != 0:
                    raise Unsupported('16-bit DQT')
                qt[tq] = [0] * 64
                for k in range(64):
                    qt[tq][ZIGZAG[k]] = p[j + 1 + k]
                j += 65
        elif m == 0xC4:
            j = 0
            while j < len(p):
                tc, th = p[j] >> 4, p[j] & 15
                bits = list(p[j + 1:j + 17])
                n = sum(bits)
                vals = list(p[j + 17:j + 17 + n])
                (dc if tc == 0 else ac)[th] = (bits, vals)
                j += 17 + n
        elif m == 0xC0:
            prec, h, w, nc = p[0], (p[1] << 8) | p[2], (p[3] << 8) | p[4], p[5]
            if prec != 8:
                raise Unsupported('precision')
            comps = [dict(id=p[6 + 3 * c], h=p[7 + 3 * c] >> 4, v=p[7 + 3 * c] & 15, tq=p[8 + 3 * c])
                     for c in range(nc)]
            frame = dict(w=w, h=h, comps=comps)
        elif m in (0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            raise Unsupported(f'SOF{m - 0xC0}')
        elif m == 0xE0 and L - 2 >= 14 and p[:5] == b'JFIF\x00':     # jdmarker.c examine_app0
            saw_jfif = True
        elif m == 0xEE and L - 2 >= 12 and p[:5] == b'Adobe':         # examine_app14
            saw_adobe, adobe_transform = True, p[11]
        elif m == 0xDD:
            if L != 4:
                raise Corrupt('DRI length')
            ri = (p[0] << 8) | p[1]                 # 0 disables restarts again
            if ri and not DRI_SUPPORTED:
                raise Unsupported('DRI')
        elif m == 0xDA:
            ns = p[0]
            sc = [dict(id=p[1 + 2 * k], td=p[2 + 2 * k] >> 4, ta=p[2 + 2 * k] & 15) for k in range(ns)]
            ss, se, ahal = p[1 + 2 * ns], p[2 + 2 * ns], p[3 + 2 * ns]
            if frame is None or ss != 0 or se != 63 or ahal != 0:
                raise Unsupported('scan parameters')
            # jdapimin.c default_decompress_parms, 3 components: JFIF -> YCbCr; else Adobe
            # transform 0 -> RGB (1 or other -> YCbCr); else component IDs 'R','G','B' -> RGB
            ids = [c['id'] for c in frame['comps']]
            if saw_jfif:
                rgb = False
            elif saw_adobe:
                rgb = adobe_transform == 0
            else:
                rgb = ids == [0x52, 0x47, 0x42]
            return dict(qt=qt, dc=dc, ac=ac, frame=frame, scan=sc, offset=i + 2 + L, ri=ri,
                        rgb=rgb and len(ids) == 3)
        elif m == 0xD9:
            raise Corrupt('EOI before SOS')
        i += 2 + L


def check_supported(hd):
    f = hd['frame']
    nc = len(f['comps'])
    samp = [(c['h'], c['v']) for c in f['comps']]
    # jdinput.c initial_setup: JERR_BAD_SAMPLING unless 1 <= H, V <= 4
    if any(not (1 <= h <= 4 and 1 <= v <= 4) for h, v in samp):
        raise Corrupt(f'bad sampling factors {samp}')
    if nc == 1:
        mode = 'gray'
        # a single-component scan is non-interleaved: one block per MCU whatever H/V say
        # (jdinput.c per_scan_setup), and the component is full size (W*H/Hmax = W)
        f['comps'][0]['h'] = f['comps'][0]['v'] = 1
    elif nc == 3 and samp == [(1, 1)] * 3:
        mode = '444'
    elif nc == 3 and samp == [(2, 2), (1, 1), (1, 1)]:
        mode = '420'
    elif nc == 3 and samp == [(2, 1), (1, 1), (1, 1)] and SUPPORT_422:
        mode = '422'
    else:
        raise Unsupported(f'components/sampling {samp}')
    if len(hd['scan']) != nc or [s['id'] for s in hd['scan']] != [c['id'] for c in f['comps']]:
        raise Unsupported('scan must be interleaved, all components')
    if any(s['td'] > 1 or s['ta'] > 1 for s in hd['scan']):
        raise Unsupported('Huffman table 2/3 used by the scan')      # the RTL keeps tables 0/1 only
    if f['w'] == 0 or f['h'] == 0:
        raise Unsupported('zero size')
    if f['h'] > 65500 or f['w'] > 65500:            # libjpeg JPEG_MAX_DIMENSION (JERR_IMAGE_TOO_BIG)
        raise Unsupported('dimension > 65500')
    return mode


# --------------------------------------------------------------------------
# Entropy decoding
# --------------------------------------------------------------------------
import os as _os, sys as _sys   # noqa: E401,E402
_sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import jpeg_ref as _E   # noqa: E402  (Annex K tables of the encoder model)
STD_TABLES = {('dc', 0): _E.DC_LUMA, ('dc', 1): _E.DC_CHROMA, ('ac', 0): _E.AC_LUMA, ('ac', 1): _E.AC_CHROMA}


def check_table(bits, vals, is_dc):
    """jdhuff.c jpeg_make_d_derived_tbl: JERR_BAD_HUFF_TABLE when the code space overflows
    (next code >= 2^L after the codes of length L) or a DC table holds a symbol > 15."""
    code = 0
    for L in range(1, 17):
        code += bits[L - 1]
        if code >= (1 << L):
            raise Corrupt('bad Huffman table (code space)')
        code <<= 1
    if is_dc and any(v > 15 for v in vals):
        raise Corrupt('bad Huffman table (DC symbol > 15)')


def build_table(bits, vals):
    """Annex F.2.2.3: mincode / maxcode / valptr per code length 1..16."""
    mincode, maxcode, valptr = [0] * 17, [-1] * 17, [0] * 17
    code = k = 0
    for L in range(1, 17):
        valptr[L] = k
        mincode[L] = code
        code += bits[L - 1]
        k += bits[L - 1]
        maxcode[L] = code - 1 if bits[L - 1] else -1
        code <<= 1
    return mincode, maxcode, valptr, vals


class BitReader:
    """Scan bit reader. A marker (FF xx, xx != 00) or the end of the data stops the byte feed and
    zero bits follow, as in libjpeg. Unlike libjpeg (a warning), consuming any of those zero bits
    is an error here (`Corrupt('truncated')`), matching the RTL (ERRCODE 5)."""
    def __init__(self, data, pos):
        self.d, self.p, self.acc, self.n, self.marker = data, pos, 0, 0, None
        self.real = 0                               # real (non-padding) bits fed and not consumed
        self.bad_codes = 0                          # codes that matched nothing (symbol 0 used)

    def restart(self, expect):
        """End of a restart interval: drop the buffered bits; the next marker must be RST`expect`."""
        self.acc = self.n = self.real = 0
        if self.marker is None:                    # the interval's data did not reach the marker
            while self.p < len(self.d) and not (self.d[self.p] == 0xFF and self.p + 1 < len(self.d)
                                                 and self.d[self.p + 1] not in (0x00, 0xFF)):
                self.p += 1
            self.marker = self.d[self.p + 1] if self.p + 1 < len(self.d) else -1
        if self.marker != 0xD0 + expect:
            raise Corrupt('restart marker')
        self.p += 2
        self.marker = None

    def fill(self):
        while self.n <= 24:
            b = 0
            if self.marker is None and self.p < len(self.d):
                b = self.d[self.p]
                if b == 0xFF:
                    nb = self.d[self.p + 1] if self.p + 1 < len(self.d) else 0xD9
                    if nb == 0x00:
                        self.p += 2
                        self.real += 8
                    else:
                        self.marker = nb            # stop feeding; zeros from now on
                        b = 0
                    if self.marker is not None:
                        b = 0
                else:
                    self.p += 1
                    self.real += 8
            elif self.marker is None:
                self.marker = -1                   # ran off the end of the data
            self.acc = (self.acc << 8) | b
            self.n += 8

    def bits(self, k):
        if k == 0:
            return 0
        self.fill()
        if k > self.real:
            raise Corrupt('truncated')
        self.real -= k
        self.n -= k
        v = (self.acc >> self.n) & ((1 << k) - 1)
        self.acc &= (1 << self.n) - 1
        return v


def decode_symbol(br, tab):
    mincode, maxcode, valptr, vals = tab
    code = br.bits(1)
    L = 1
    while code > maxcode[L]:
        L += 1
        code = (code << 1) | br.bits(1)
        if L > 16:
            # libjpeg-turbo: maxcode[17] is a sentinel, so 17 bits are consumed and the symbol
            # is 0 (decode_mcu_fast: silently; jpeg_huff_decode: with a warning). B37.
            br.bad_codes += 1
            return 0
    idx = valptr[L] + code - mincode[L]
    if idx >= len(vals):
        raise Corrupt('Huffman index')
    return vals[idx]


def extend(v, s):
    return v - (1 << s) + 1 if s and v < (1 << (s - 1)) else v


# --------------------------------------------------------------------------
# IDCT (jidctint.c) and range limit
# --------------------------------------------------------------------------
CB, P1 = 13, 2
F0298, F0390, F0541, F0765 = 2446, 3196, 4433, 6270
F0899, F1175, F1501, F1847 = 7373, 9633, 12299, 15137
F1961, F2053, F2562, F3072 = 16069, 16819, 20995, 25172


def _idct_1d(v, shift, pass2):
    """v: int64 array [..., 8] -> 8 outputs before range limit (pass 2) / workspace (pass 1)."""
    z2, z3 = v[..., 2], v[..., 6]
    z1 = (z2 + z3) * F0541
    tmp2 = z1 + z3 * (-F1847)
    tmp3 = z1 + z2 * F0765
    z2, z3 = v[..., 0], v[..., 4]
    if pass2:
        z2 = z2 + (1 << (P1 + 2))                   # fudge factor for the final descale
    tmp0 = (z2 + z3) << CB
    tmp1 = (z2 - z3) << CB
    tmp10, tmp13 = tmp0 + tmp3, tmp0 - tmp3
    tmp11, tmp12 = tmp1 + tmp2, tmp1 - tmp2
    t0, t1, t2, t3 = v[..., 7], v[..., 5], v[..., 3], v[..., 1]
    z1, z2, z3, z4 = t0 + t3, t1 + t2, t0 + t2, t1 + t3
    z5 = (z3 + z4) * F1175
    t0, t1, t2, t3 = t0 * F0298, t1 * F2053, t2 * F3072, t3 * F1501
    z1, z2 = z1 * (-F0899), z2 * (-F2562)
    z3, z4 = z3 * (-F1961) + z5, z4 * (-F0390) + z5
    t0, t1, t2, t3 = t0 + z1 + z3, t1 + z2 + z4, t2 + z2 + z3, t3 + z1 + z4
    if pass2:
        f = lambda x: x >> shift                    # noqa: E731  (fudge already added)
    else:
        f = lambda x: (x + (1 << (shift - 1))) >> shift   # noqa: E731
    return np.stack([f(tmp10 + t3), f(tmp11 + t2), f(tmp12 + t1), f(tmp13 + t0),
                     f(tmp13 - t0), f(tmp12 - t1), f(tmp11 - t2), f(tmp10 - t3)], axis=-1)


def range_limit(x):
    """idct_range_limit[(x) & RANGE_MASK] of jdmaster.c prepare_range_limit_table."""
    y = np.asarray(x, dtype=np.int64) & 1023
    return np.where(y < 128, y + 128, np.where(y < 512, 255, np.where(y < 896, 0, y - 896))).astype(np.int64)


def wrap(x, bits):
    """Two's-complement wrap to `bits` (the RTL register widths)."""
    h = 1 << (bits - 1)
    return ((np.asarray(x, dtype=np.int64) + h) & ((1 << bits) - 1)) - h


def _idct_1d_simd(v, shift):
    """One 8-point pass with the arithmetic of libjpeg-turbo's AVX2 islow IDCT
    (jidctint-avx2.asm), which is what Pillow runs on x86-64 with AVX2:
      * 16-bit lanes: in0 +/- in4 and the odd pre-sums z3 = in7 + in3, z4 = in5 + in1 wrap
        (vpaddw / vpsubw);
      * the rotations are 16 x 16 -> 32-bit vpmaddwd pairs (exact), sums in 32 bits (wrap);
      * descale with a rounding constant, then 16-bit saturation (vpackssdw).
    v: [..., 8] int64 holding int16 values. Returns [..., 8] int16 values (saturated)."""
    w16 = lambda x: wrap(x, 16)                     # noqa: E731
    w32 = lambda x: wrap(x, 32)                     # noqa: E731
    z2, z3 = v[..., 2], v[..., 6]
    tmp3 = z2 * (F0541 + F0765) + z3 * F0541
    tmp2 = z2 * F0541 + z3 * (F0541 - F1847)
    tmp0 = w16(v[..., 0] + v[..., 4]) << CB
    tmp1 = w16(v[..., 0] - v[..., 4]) << CB
    tmp10, tmp13, tmp11, tmp12 = tmp0 + tmp3, tmp0 - tmp3, tmp1 + tmp2, tmp1 - tmp2
    a0, a1, a2, a3 = v[..., 7], v[..., 5], v[..., 3], v[..., 1]
    z3, z4 = w16(a0 + a2), w16(a1 + a3)
    zz3 = z3 * (F1175 - F1961) + z4 * F1175
    zz4 = z3 * F1175 + z4 * (F1175 - F0390)
    o0 = a0 * (F0298 - F0899) + a3 * (-F0899) + zz3
    o3 = a0 * (-F0899) + a3 * (F1501 - F0899) + zz4
    o1 = a1 * (F2053 - F2562) + a2 * (-F2562) + zz4
    o2 = a1 * (-F2562) + a2 * (F3072 - F2562) + zz3
    f = lambda x: np.clip(w32(w32(x) + (1 << (shift - 1))) >> shift, -32768, 32767)   # noqa: E731
    return np.stack([f(tmp10 + o3), f(tmp11 + o2), f(tmp12 + o1), f(tmp13 + o0),
                     f(tmp13 - o0), f(tmp12 - o1), f(tmp11 - o2), f(tmp10 - o3)], axis=-1)


def idct_blocks(deq):
    """deq: int64 [N, 8, 8] dequantised coefficients (natural order) -> [N, 8, 8] samples.

    Model of libjpeg-turbo 3.2.0's AVX2 islow IDCT (what Pillow runs on this x86-64 machine),
    found by fuzzing crafted extreme-coefficient files against Pillow (bug B34):
      * dequantisation keeps the low 16 bits of coef x Q (vpmullw);
      * if the coefficients of rows 1..7 of the whole block are zero, the workspace is in0 << PASS1_BITS in 16-bit
        lanes (wraps) for every row, else pass 1 runs on the columns (`_idct_1d_simd`);
      * pass 2 on the rows, then saturation to -128..127 and +128 (vpacksswb, vpaddb).
    For every block a quantising encoder can produce, this equals jidctint.c (C path); the
    two differ only for out-of-range inputs, where the C range-limit table wraps."""
    dc_only = ~deq[:, 1:, :].any(axis=(1, 2))       # tested on the coefficients (coef != 0), before vpmullw
    deq = wrap(deq, 16)
    ws = _idct_1d_simd(deq.transpose(0, 2, 1), CB - P1).transpose(0, 2, 1)   # ws[n, row, col]
    ws[dc_only] = wrap(deq[dc_only, 0:1, :] << P1, 16)
    out = _idct_1d_simd(ws, CB + P1 + 3)
    return np.clip(out, -128, 127) + 128


# --------------------------------------------------------------------------
# Upsampling and colour conversion
# --------------------------------------------------------------------------
def h2v2_fancy(c, wd, hd):
    """c: chroma plane [rows>=hd, cols>=wd] int64 (real samples [:hd, :wd]).
    Returns [2*hd, 2*wd] per jdsample.c h2v2_fancy_upsample."""
    c = c[:hd, :wd]
    up = np.concatenate([c[:1], c[:-1]], 0)        # row above (first row replicated)
    dn = np.concatenate([c[1:], c[-1:]], 0)        # row below (last row replicated)
    out = np.zeros((2 * hd, 2 * wd), np.int64)
    for v, nb in ((0, up), (1, dn)):
        col = c * 3 + nb                            # [hd, wd]
        if wd == 1:
            out[v::2, 0] = (col[:, 0] * 4 + 8) >> 4
            out[v::2, 1] = (col[:, 0] * 4 + 7) >> 4
            continue
        left = np.concatenate([col[:, :1], col[:, :-1]], 1)
        right = np.concatenate([col[:, 1:], col[:, -1:]], 1)
        even = (col * 3 + left + 8) >> 4
        odd = (col * 3 + right + 7) >> 4
        even[:, 0] = (col[:, 0] * 4 + 8) >> 4
        odd[:, -1] = (col[:, -1] * 4 + 7) >> 4
        out[v::2, 0::2] = even
        out[v::2, 1::2] = odd
    return out


def h2v2_box(c, wd, hd):
    c = c[:hd, :wd]
    return np.repeat(np.repeat(c, 2, 0), 2, 1)


def h2v1_fancy(c, wd):
    """jdsample.c h2v1_fancy_upsample: per row, out[2i] = (3 c[i] + c[i-1] + 1) >> 2,
    out[2i+1] = (3 c[i] + c[i+1] + 2) >> 2, with the edge samples replicated
    (out[0] = c[0], out[2wd-1] = c[wd-1])."""
    c = c[:, :wd]
    prev = np.concatenate([c[:, :1], c[:, :-1]], 1)
    nxt = np.concatenate([c[:, 1:], c[:, -1:]], 1)
    even = (3 * c + prev + 1) >> 2
    odd = (3 * c + nxt + 2) >> 2
    even[:, 0] = c[:, 0]
    odd[:, -1] = c[:, -1]
    out = np.empty((c.shape[0], 2 * wd), np.int64)
    out[:, 0::2], out[:, 1::2] = even, odd
    return out


def h2v1_box(c, wd):
    return np.repeat(c[:, :wd], 2, 1)


def ycc_rgb(y, cb, cr):
    xcr, xcb = cr - 128, cb - 128
    r = y + ((91881 * xcr + 32768) >> 16)
    g = y + ((-22554 * xcb + 32768 - 46802 * xcr) >> 16)
    b = y + ((116130 * xcb + 32768) >> 16)
    return np.clip(np.stack([r, g, b], -1), 0, 255)


# --------------------------------------------------------------------------
# Top level
# --------------------------------------------------------------------------
def decode(data, taps=False):
    """Returns dict(pixels=uint8 [H,W] or [H,W,3], mode, w, h, symbols, ...)."""
    hd = parse(data)
    mode = check_supported(hd)
    f = hd['frame']
    w, h = f['w'], f['h']
    comps = f['comps']
    mcu_w, mcu_h = {'420': (16, 16), '422': (16, 8)}.get(mode, (8, 8))
    mx, my = (w + mcu_w - 1) // mcu_w, (h + mcu_h - 1) // mcu_h
    tabs = {}
    for s in hd['scan']:
        for key, d in (('dc', hd['dc']), ('ac', hd['ac'])):
            t = s['td'] if key == 'dc' else s['ta']
            if t not in d:
                # libjpeg-turbo jdhuff.c jinit_huff_decoder -> std_huff_tables(): tables still
                # undefined when decoding starts get the Annex K tables (slot 0 luminance,
                # slot 1 chrominance), so DHT-less Motion-JPEG frames decode
                d[t] = STD_TABLES[(key, t)]
            check_table(d[t][0], d[t][1], key == 'dc')
            tabs[(key, t)] = build_table(*d[t])
    for c in comps:
        if c['tq'] not in hd['qt']:
            raise Corrupt('missing DQT')
    # block layout per MCU
    layout = []
    for ci, c in enumerate(comps):
        for yy in range(c['v']):
            for xx in range(c['h']):
                layout.append((ci, yy, xx))
    planes = [np.zeros((my * 8 * c['v'], mx * 8 * c['h']), np.int64) for c in comps]
    br = BitReader(data, hd['offset'])
    pred = [0] * len(comps)
    nsym = 0
    coef_tap = []
    ri, nrst = hd.get('ri', 0), 0
    for m in range(mx * my):
        if ri and m and m % ri == 0:               # restart interval boundary (T.81 F.2.1.3, jdhuff process_restart)
            br.restart(nrst % 8)
            nrst += 1
            pred = [0] * len(comps)
        bx0, by0 = m % mx, m // mx
        blocks = []
        for ci, yy, xx in layout:
            s = hd['scan'][ci]
            dct, act = tabs[('dc', s['td'])], tabs[('ac', s['ta'])]
            zz = [0] * 64
            t = decode_symbol(br, dct)
            nsym += 1
            # libjpeg-turbo jdhuff.c decode_mcu: sizes up to 15 are decoded, k + r > 63 writes
            # position 63 (jpeg_natural_order has 16 extra entries of 63) and ends the block, a
            # ZRL reaching k >= 64 ends the block. None of these is a warning in libjpeg.
            pred[ci] += extend(br.bits(t), t)
            zz[0] = int(wrap(pred[ci], 16))                  # (JCOEF) s
            k = 1
            while k < 64:
                rs = decode_symbol(br, act)
                nsym += 1
                r, sz = rs >> 4, rs & 15
                if sz == 0:
                    if r == 15:
                        k += 16
                        continue
                    break
                k = min(k + r, 63)
                zz[k] = int(wrap(extend(br.bits(sz), sz), 16))
                k += 1
            nat = np.zeros(64, np.int64)
            q = hd['qt'][comps[ci]['tq']]
            for kk in range(64):
                nat[ZIGZAG[kk]] = zz[kk] * q[ZIGZAG[kk]]
            blocks.append((ci, yy, xx, nat.reshape(8, 8)))
            if taps:
                coef_tap.append((ci, list(zz)))
        deq = np.stack([b[3] for b in blocks])
        smp = idct_blocks(deq)
        for (ci, yy, xx, _), blk in zip(blocks, smp):
            c = comps[ci]
            r0 = (by0 * c['v'] + yy) * 8
            c0 = (bx0 * c['h'] + xx) * 8
            planes[ci][r0:r0 + 8, c0:c0 + 8] = blk
    if br.marker not in (0xD9, -1, None):
        pass                                       # trailing marker: ignored like libjpeg
    conv = (lambda a, b, c: np.stack([a, b, c], axis=-1)) if hd['rgb'] else ycc_rgb   # RGB: null_convert
    if mode == 'gray':
        px = planes[0][:h, :w]
    elif mode == '444':
        px = conv(planes[0][:h, :w], planes[1][:h, :w], planes[2][:h, :w])
    elif mode == '422':
        wd = (w + 1) // 2
        up = h2v1_fancy if wd > 2 else h2v1_box
        cb = up(planes[1][:h], wd)[:h, :w]
        cr = up(planes[2][:h], wd)[:h, :w]
        px = conv(planes[0][:h, :w], cb, cr)
    else:
        wd, hdn = (w + 1) // 2, (h + 1) // 2
        up = h2v2_fancy if wd > 2 else h2v2_box
        cb = up(planes[1], wd, hdn)[:h, :w]
        cr = up(planes[2], wd, hdn)[:h, :w]
        px = conv(planes[0][:h, :w], cb, cr)
    out = dict(pixels=px.astype(np.uint8), mode=mode, w=w, h=h, symbols=nsym, mcus=mx * my, bad_codes=br.bad_codes)
    if taps:
        out['coefs'] = coef_tap
        out['planes'] = planes
    return out
