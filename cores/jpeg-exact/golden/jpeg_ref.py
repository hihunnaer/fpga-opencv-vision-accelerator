"""jpeg_ref.py - bit-exact golden model of the jpeg-exact encoder.

Implements the CONTRACT in docs/spec.md: libjpeg 'islow' baseline JPEG as
used by Pillow 13.0.0 / libjpeg-turbo 3.2.0.  All arithmetic uses Python ints
or NumPy int64 (dtype asserted) so nothing wraps silently.

Public API
    encode(img, qtables, mode)  -> dict of taps (see bottom of file)
    quality_table(q, chroma)    -> natural-order 64-entry table (libjpeg scaling)
    BASE_LUMA, BASE_CHROMA, ZIGZAG
"""
import numpy as np

# --------------------------------------------------------------------------
# Tables
# --------------------------------------------------------------------------
# ZIGZAG[k] = natural index of the k-th coefficient in zig-zag order
ZIGZAG = [0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5,
          12, 19, 26, 33, 40, 48, 41, 34, 27, 20, 13, 6, 7, 14, 21, 28,
          35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51,
          58, 59, 52, 45, 38, 31, 39, 46, 53, 60, 61, 54, 47, 55, 62, 63]

# ITU-T T.81 Annex K.1 base tables, natural order
BASE_LUMA = [16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55,
             14, 13, 16, 24, 40, 57, 69, 56, 14, 17, 22, 29, 51, 87, 80, 62,
             18, 22, 37, 56, 68, 109, 103, 77, 24, 35, 55, 64, 81, 104, 113, 92,
             49, 64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112, 100, 103, 99]
BASE_CHROMA = [17, 18, 24, 47, 99, 99, 99, 99, 18, 21, 26, 66, 99, 99, 99, 99,
               24, 26, 56, 99, 99, 99, 99, 99, 47, 66, 99, 99, 99, 99, 99, 99] + [99] * 32

# Annex K.3 Huffman tables: (BITS[1..16], HUFFVAL)
DC_LUMA = ([0, 1, 5, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0], list(range(12)))
DC_CHROMA = ([0, 3, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0], list(range(12)))
AC_LUMA = ([0, 2, 1, 3, 3, 2, 4, 3, 5, 5, 4, 4, 0, 0, 1, 0x7d], [
    0x01, 0x02, 0x03, 0x00, 0x04, 0x11, 0x05, 0x12, 0x21, 0x31, 0x41, 0x06, 0x13, 0x51, 0x61, 0x07,
    0x22, 0x71, 0x14, 0x32, 0x81, 0x91, 0xa1, 0x08, 0x23, 0x42, 0xb1, 0xc1, 0x15, 0x52, 0xd1, 0xf0,
    0x24, 0x33, 0x62, 0x72, 0x82, 0x09, 0x0a, 0x16, 0x17, 0x18, 0x19, 0x1a, 0x25, 0x26, 0x27, 0x28,
    0x29, 0x2a, 0x34, 0x35, 0x36, 0x37, 0x38, 0x39, 0x3a, 0x43, 0x44, 0x45, 0x46, 0x47, 0x48, 0x49,
    0x4a, 0x53, 0x54, 0x55, 0x56, 0x57, 0x58, 0x59, 0x5a, 0x63, 0x64, 0x65, 0x66, 0x67, 0x68, 0x69,
    0x6a, 0x73, 0x74, 0x75, 0x76, 0x77, 0x78, 0x79, 0x7a, 0x83, 0x84, 0x85, 0x86, 0x87, 0x88, 0x89,
    0x8a, 0x92, 0x93, 0x94, 0x95, 0x96, 0x97, 0x98, 0x99, 0x9a, 0xa2, 0xa3, 0xa4, 0xa5, 0xa6, 0xa7,
    0xa8, 0xa9, 0xaa, 0xb2, 0xb3, 0xb4, 0xb5, 0xb6, 0xb7, 0xb8, 0xb9, 0xba, 0xc2, 0xc3, 0xc4, 0xc5,
    0xc6, 0xc7, 0xc8, 0xc9, 0xca, 0xd2, 0xd3, 0xd4, 0xd5, 0xd6, 0xd7, 0xd8, 0xd9, 0xda, 0xe1, 0xe2,
    0xe3, 0xe4, 0xe5, 0xe6, 0xe7, 0xe8, 0xe9, 0xea, 0xf1, 0xf2, 0xf3, 0xf4, 0xf5, 0xf6, 0xf7, 0xf8,
    0xf9, 0xfa])
AC_CHROMA = ([0, 2, 1, 2, 4, 4, 3, 4, 7, 5, 4, 4, 0, 1, 2, 0x77], [
    0x00, 0x01, 0x02, 0x03, 0x11, 0x04, 0x05, 0x21, 0x31, 0x06, 0x12, 0x41, 0x51, 0x07, 0x61, 0x71,
    0x13, 0x22, 0x32, 0x81, 0x08, 0x14, 0x42, 0x91, 0xa1, 0xb1, 0xc1, 0x09, 0x23, 0x33, 0x52, 0xf0,
    0x15, 0x62, 0x72, 0xd1, 0x0a, 0x16, 0x24, 0x34, 0xe1, 0x25, 0xf1, 0x17, 0x18, 0x19, 0x1a, 0x26,
    0x27, 0x28, 0x29, 0x2a, 0x35, 0x36, 0x37, 0x38, 0x39, 0x3a, 0x43, 0x44, 0x45, 0x46, 0x47, 0x48,
    0x49, 0x4a, 0x53, 0x54, 0x55, 0x56, 0x57, 0x58, 0x59, 0x5a, 0x63, 0x64, 0x65, 0x66, 0x67, 0x68,
    0x69, 0x6a, 0x73, 0x74, 0x75, 0x76, 0x77, 0x78, 0x79, 0x7a, 0x82, 0x83, 0x84, 0x85, 0x86, 0x87,
    0x88, 0x89, 0x8a, 0x92, 0x93, 0x94, 0x95, 0x96, 0x97, 0x98, 0x99, 0x9a, 0xa2, 0xa3, 0xa4, 0xa5,
    0xa6, 0xa7, 0xa8, 0xa9, 0xaa, 0xb2, 0xb3, 0xb4, 0xb5, 0xb6, 0xb7, 0xb8, 0xb9, 0xba, 0xc2, 0xc3,
    0xc4, 0xc5, 0xc6, 0xc7, 0xc8, 0xc9, 0xca, 0xd2, 0xd3, 0xd4, 0xd5, 0xd6, 0xd7, 0xd8, 0xd9, 0xda,
    0xe2, 0xe3, 0xe4, 0xe5, 0xe6, 0xe7, 0xe8, 0xe9, 0xea, 0xf2, 0xf3, 0xf4, 0xf5, 0xf6, 0xf7, 0xf8,
    0xf9, 0xfa])


def huff_codes(spec):
    """T.81 Annex C: (bits, vals) -> {symbol: (code, length)}"""
    bits, vals = spec
    codes, code, k = {}, 0, 0
    for length in range(1, 17):
        for _ in range(bits[length - 1]):
            codes[vals[k]] = (code, length)
            code += 1
            k += 1
        code <<= 1
    return codes


DC_CODES = [huff_codes(DC_LUMA), huff_codes(DC_CHROMA)]
AC_CODES = [huff_codes(AC_LUMA), huff_codes(AC_CHROMA)]


def quality_table(q, chroma=False):
    """libjpeg jpeg_quality_scaling + jpeg_add_quant_table(force_baseline=TRUE)"""
    q = max(1, min(100, int(q)))
    scale = 5000 // q if q < 50 else 200 - 2 * q
    base = BASE_CHROMA if chroma else BASE_LUMA
    return [max(1, min(255, (b * scale + 50) // 100)) for b in base]


# --------------------------------------------------------------------------
# Datapath stages
# --------------------------------------------------------------------------
CONST_BITS, PASS1_BITS = 13, 2
F0298, F0390, F0541, F0765 = 2446, 3196, 4433, 6270
F0899, F1175, F1501, F1847 = 7373, 9633, 12299, 15137
F1961, F2053, F2562, F3072 = 16069, 16819, 20995, 25172


def descale(x, n):
    return (x + (1 << (n - 1))) >> n          # arithmetic shift on int64


def fdct_1d(d, pass1):
    """jfdctint.c 1-D islow on the last axis of int64 array d[..., 8]."""
    d0, d1, d2, d3, d4, d5, d6, d7 = [d[..., i] for i in range(8)]
    tmp0, tmp7 = d0 + d7, d0 - d7
    tmp1, tmp6 = d1 + d6, d1 - d6
    tmp2, tmp5 = d2 + d5, d2 - d5
    tmp3, tmp4 = d3 + d4, d3 - d4
    tmp10, tmp13 = tmp0 + tmp3, tmp0 - tmp3
    tmp11, tmp12 = tmp1 + tmp2, tmp1 - tmp2
    sh = CONST_BITS - PASS1_BITS if pass1 else CONST_BITS + PASS1_BITS
    out = [None] * 8
    if pass1:
        out[0] = (tmp10 + tmp11) << PASS1_BITS
        out[4] = (tmp10 - tmp11) << PASS1_BITS
    else:
        out[0] = descale(tmp10 + tmp11, PASS1_BITS)
        out[4] = descale(tmp10 - tmp11, PASS1_BITS)
    z1 = (tmp12 + tmp13) * F0541
    out[2] = descale(z1 + tmp13 * F0765, sh)
    out[6] = descale(z1 - tmp12 * F1847, sh)
    z1, z2, z3, z4 = tmp4 + tmp7, tmp5 + tmp6, tmp4 + tmp6, tmp5 + tmp7
    z5 = (z3 + z4) * F1175
    t4, t5, t6, t7 = tmp4 * F0298, tmp5 * F2053, tmp6 * F3072, tmp7 * F1501
    z1, z2 = -z1 * F0899, -z2 * F2562
    z3, z4 = -z3 * F1961 + z5, -z4 * F0390 + z5
    out[7] = descale(t4 + z1 + z3, sh)
    out[5] = descale(t5 + z2 + z4, sh)
    out[3] = descale(t6 + z2 + z3, sh)
    out[1] = descale(t7 + z1 + z4, sh)
    return np.stack(out, axis=-1)


def fdct_blocks(blocks):
    """blocks: int64 [N,8,8] level-shifted samples -> int64 [N,8,8] coefs (x8 scaled)."""
    assert blocks.dtype == np.int64
    rows = fdct_1d(blocks, True)                       # per row
    cols = fdct_1d(rows.transpose(0, 2, 1), False)     # per column
    out = cols.transpose(0, 2, 1)
    assert np.abs(out).max(initial=0) < 32768          # fits s16
    return out, rows


def quantize(coefs, qnat):
    """Rounded division by 8Q, sign-symmetric (libjpeg quantize)."""
    q8 = np.asarray(qnat, dtype=np.int64).reshape(8, 8) * 8
    a = np.abs(coefs)
    r = (a + (q8 >> 1)) // q8
    return np.where(coefs < 0, -r, r)


def rgb2ycc(rgb):
    """libjpeg jccolor rgb_ycc_convert (SCALEBITS 16).  rgb: int64 [H,W,3]."""
    assert rgb.dtype == np.int64
    R, G, B = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    y = (19595 * R + 38470 * G + 7471 * B + 32768) >> 16
    cb = (-11059 * R - 21709 * G + 32768 * B + (128 << 16) + 32767) >> 16
    cr = (32768 * R - 27439 * G - 5329 * B + (128 << 16) + 32767) >> 16
    return np.stack([y, cb, cr], axis=-1)


def pad_plane(p):
    """Edge-replicate a [H,W] plane up to multiples of 8 (clamp coordinates)."""
    h, w = p.shape
    H8, W8 = (h + 7) // 8 * 8, (w + 7) // 8 * 8
    ys = np.minimum(np.arange(H8), h - 1)
    xs = np.minimum(np.arange(W8), w - 1)
    return p[ys][:, xs]


def plane_blocks(p):
    H8, W8 = p.shape
    return p.reshape(H8 // 8, 8, W8 // 8, 8).transpose(0, 2, 1, 3).reshape(-1, 8, 8)


# --------------------------------------------------------------------------
# Entropy coding
# --------------------------------------------------------------------------
def nbits(v):
    return int(abs(int(v))).bit_length()


def block_symbols(zz, pred):
    """zz: 64 ints in zig-zag order. Returns list of (run, size, value) and new pred.
    DC symbol uses run=-1; ZRL = (15,0,0); EOB = (0,0,0)."""
    syms = []
    diff = int(zz[0]) - pred
    syms.append((-1, nbits(diff), diff))
    run = 0
    for k in range(1, 64):
        v = int(zz[k])
        if v == 0:
            run += 1
            continue
        while run > 15:
            syms.append((15, 0, 0))
            run -= 16
        syms.append((run, nbits(v), v))
        run = 0
    if run > 0:
        syms.append((0, 0, 0))
    return syms, int(zz[0])


def sym_bits(sym, tbl):
    """(run,size,value) -> list of (code, length) bit fields."""
    run, size, v = sym
    if run < 0:
        code, ln = DC_CODES[tbl][size]
    else:
        code, ln = AC_CODES[tbl][(run << 4) | size]
    fields = [(code, ln)]
    if size:
        mag = v if v >= 0 else v - 1
        fields.append((mag & ((1 << size) - 1), size))
    return fields


def pack_bits(fields):
    """Concatenate bit fields MSB-first, pad final byte with 1s, stuff 0xFF."""
    acc, n, raw = 0, 0, bytearray()
    for code, ln in fields:
        acc = (acc << ln) | code
        n += ln
        while n >= 8:
            n -= 8
            raw.append((acc >> n) & 0xFF)
        acc &= (1 << n) - 1
    if n:
        raw.append(((acc << (8 - n)) | ((1 << (8 - n)) - 1)) & 0xFF)
    out = bytearray()
    for b in raw:
        out.append(b)
        if b == 0xFF:
            out.append(0x00)
    return bytes(raw), bytes(out)


# --------------------------------------------------------------------------
# Headers
# --------------------------------------------------------------------------
def seg(marker, payload):
    return bytes([0xFF, marker]) + (len(payload) + 2).to_bytes(2, 'big') + payload


def dht(tc, th, spec):
    bits, vals = spec
    return seg(0xC4, bytes([(tc << 4) | th]) + bytes(bits) + bytes(vals))


def headers(width, height, qtabs, ncomp):
    h = b'\xFF\xD8'
    h += seg(0xE0, b'JFIF\x00' + bytes([1, 1, 0, 0, 1, 0, 1, 0, 0]))
    for t in range(1 if ncomp == 1 else 2):
        h += seg(0xDB, bytes([t]) + bytes(qtabs[t][z] for z in ZIGZAG))
    sof = bytes([8]) + height.to_bytes(2, 'big') + width.to_bytes(2, 'big') + bytes([ncomp])
    for c in range(ncomp):
        sof += bytes([c + 1, 0x11, 0 if c == 0 else 1])
    h += seg(0xC0, sof)
    h += dht(0, 0, DC_LUMA) + dht(1, 0, AC_LUMA)
    if ncomp == 3:
        h += dht(0, 1, DC_CHROMA) + dht(1, 1, AC_CHROMA)
    sos = bytes([ncomp])
    for c in range(ncomp):
        sos += bytes([c + 1, 0x00 if c == 0 else 0x11])
    h += seg(0xDA, sos + bytes([0, 63, 0]))
    return h


# --------------------------------------------------------------------------
# Top level
# --------------------------------------------------------------------------
def encode(img, qtables, mode=None):
    """img: uint8 [H,W] (gray) or [H,W,3] (RGB).  qtables: [luma] or [luma, chroma]
    natural-order lists.  Returns a dict of taps; taps['jpeg'] is the file."""
    a = np.asarray(img).astype(np.int64)
    gray = a.ndim == 2
    if mode is None:
        mode = 'gray' if gray else '444'
    h, w = a.shape[:2]
    assert 1 <= w <= 65535 and 1 <= h <= 65535
    planes = [a] if gray else [rgb2ycc(a)[..., c] for c in range(3)]
    ncomp = len(planes)
    qt = [list(map(int, qtables[0])), list(map(int, qtables[1 if len(qtables) > 1 else 0]))]
    for t in qt:
        assert len(t) == 64 and all(1 <= v <= 255 for v in t)
    # per-component block arrays in raster block order
    comp_blocks = [plane_blocks(pad_plane(p)) - 128 for p in planes]
    nblk = comp_blocks[0].shape[0]
    # MCU order: for each block position, components 0..ncomp-1
    shifted = np.stack(comp_blocks, axis=1).reshape(-1, 8, 8)
    comp_of = np.tile(np.arange(ncomp), nblk)
    coefs, rows = fdct_blocks(shifted)
    quant = np.empty_like(coefs)
    for c in range(ncomp):
        sel = comp_of == c
        quant[sel] = quantize(coefs[sel], qt[0 if c == 0 else 1])
    zz = quant.reshape(-1, 64)[:, ZIGZAG]
    preds = [0] * ncomp
    symbols, fields = [], []
    for i in range(zz.shape[0]):
        c = int(comp_of[i])
        tbl = 0 if c == 0 else 1
        syms, preds[c] = block_symbols(zz[i], preds[c])
        symbols.append(syms)
        for s in syms:
            fields.extend(sym_bits(s, tbl))
    raw, scan = pack_bits(fields)
    hdr = headers(w, h, qt, ncomp)
    jpeg = hdr + scan + b'\xFF\xD9'
    return dict(shifted=shifted, rows=rows, coefs=coefs, quant=quant, zigzag=zz,
                comp=comp_of, symbols=symbols, raw_scan=raw, scan=scan,
                header=hdr, jpeg=jpeg)


def encode_bytes(img, qtables):
    return encode(img, qtables)['jpeg']
