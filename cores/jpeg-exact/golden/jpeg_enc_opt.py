"""jpeg_enc_opt.py - v4.0 golden encoder: gray / 4:4:4 / 4:2:2 / 4:2:0, optional restart
interval (DRI), standard (Annex K) or optimized (libjpeg optimize_coding) Huffman tables.

Contract: the whole file equals Pillow 13.0.0 / libjpeg-turbo 3.2.0
    Image.save(f, 'JPEG', quality=q, subsampling=s, optimize=opt, restart_marker_blocks=ri)
byte for byte (and OpenCV's IMWRITE_JPEG_OPTIMIZE / IMWRITE_JPEG_RST_INTERVAL output).

The sample path (colour conversion, edge expansion, downsampling, FDCT, quantization, dummy
blocks) is jpeg_ref.py / jpeg420.py (proven against Pillow since v1.0 / v2.0) plus 4:2:2
(jcsample.c h2v1_downsample: (a + b + bias) >> 1, bias 0, 1, 0, 1, ...). On top:
  * restart intervals (jchuff.c emit_restart): every `ri` MCUs the bit buffer is padded with
    1-bits, RSTm (m = 0..7 cyclic) is written and the DC predictors reset; DRI goes between
    the DHT segments and SOS (jcmarker.c write_scan_header);
  * optimize (jchuff.c finish_pass_gather): pass 1 counts the symbols of the actual symbol
    stream per *table* (Cb and Cr share table 1), golden/huff_opt.py builds the tables, pass
    2 codes with them; one DHT per used table in the order DC0, AC0, DC1, AC1.
"""
import numpy as np

import huff_opt as HO
import jpeg_ref as jr

MODES = ('gray', '444', '422', '420')
SAMP = {'gray': (1, 1), '444': (1, 1), '422': (2, 1), '420': (2, 2), '411': (4, 1), '440': (1, 2)}   # Y (h, v)


def _rep(p, h, w):
    H, W = p.shape
    return p[np.minimum(np.arange(h), H - 1)][:, np.minimum(np.arange(w), W - 1)]


def _quant_blocks(plane, q):
    b = jr.plane_blocks(plane) - 128
    coefs, _ = jr.fdct_blocks(b)
    return jr.quantize(coefs, q).reshape(-1, 64)[:, jr.ZIGZAG]


def _down(p, hs, vs):
    """jcsample.c h2v1 / h2v2 downsampling (rounding bias alternates across columns); other
    factors (4:1:1, 4:4:0) use int_downsample: (sum + n/2) / n with a constant bias."""
    if (hs, vs) not in ((2, 2), (2, 1)):
        H, W = p.shape
        s = p.reshape(H // vs, vs, W // hs, hs).sum(axis=(1, 3))
        n = hs * vs
        return (s + n // 2) // n
    if hs == 2 and vs == 2:
        s = p[0::2, 0::2] + p[0::2, 1::2] + p[1::2, 0::2] + p[1::2, 1::2]
        bias = np.where(np.arange(s.shape[1]) % 2 == 0, 1, 2)[None, :]
        return (s + bias) >> 2
    s = p[:, 0::2] + p[:, 1::2]
    bias = np.where(np.arange(s.shape[1]) % 2 == 0, 0, 1)[None, :]
    return (s + bias) >> 1


def mcus(img, qt, mode):
    """List of MCUs; each MCU is a list of (component, 64 zig-zag quantized coefficients)."""
    a = np.asarray(img).astype(np.int64)
    h, w = a.shape[:2]
    if mode == 'gray':
        p = a if a.ndim == 2 else a[..., 0]
        z = _quant_blocks(jr.pad_plane(p), qt[0])
        return [[(0, z[i])] for i in range(z.shape[0])]
    ycc = jr.rgb2ycc(a)
    hs, vs = SAMP[mode]
    mcux, mcuy = (w + 8 * hs - 1) // (8 * hs), (h + 8 * vs - 1) // (8 * vs)
    ybw, ybh = (w + 7) // 8, (h + 7) // 8
    cw, ch = (w + hs - 1) // hs, (h + vs - 1) // vs
    cbw, cbh = (cw + 7) // 8, (ch + 7) // 8
    Y = _rep(ycc[..., 0], mcuy * 8 * vs, ybw * 8)
    yq = _quant_blocks(Y, qt[0]).reshape(mcuy * vs, ybw, 64)
    chroma = []
    for c in (1, 2):
        if hs == 1 and vs == 1:
            ds = _rep(ycc[..., c], cbh * 8, cbw * 8)
        else:
            # columns to 2 x chroma width in blocks x 8, rows only to the row-group height (vs);
            # the downsampled rows are then replicated to the iMCU height (jcprepct.c)
            full = _rep(ycc[..., c], (h + vs - 1) // vs * vs, cbw * 8 * hs)
            ds = _rep(_down(full, hs, vs), cbh * 8, cbw * 8)
        chroma.append(_quant_blocks(ds, qt[1]).reshape(cbh, cbw, 64))
    assert cbw == mcux and cbh == mcuy
    out, prev = [], None
    for my in range(mcuy):
        for mx in range(mcux):
            m = []
            for yy in range(vs):
                for xx in range(hs):
                    by, bx = vs * my + yy, hs * mx + xx
                    if by < ybh and bx < ybw:
                        blk = yq[by, bx].copy()
                    else:                       # dummy block: DC of the previous Y block, AC 0
                        blk = np.zeros(64, np.int64)
                        blk[0] = prev[0]
                    m.append((0, blk))
                    prev = blk
            m.append((1, chroma[0][my, mx]))
            m.append((2, chroma[1][my, mx]))
            out.append(m)
    return out


def symbol_stream(mcu_list, restart=0):
    """[(mcu index, component, (run, size, value))], DC predictors reset at each interval."""
    out, preds = [], [0, 0, 0]
    for i, m in enumerate(mcu_list):
        if restart and i % restart == 0:
            preds = [0, 0, 0]
        for c, blk in m:
            syms, preds[c] = jr.block_symbols(blk, preds[c])
            out.extend((i, c, s) for s in syms)
    return out


def _sym_key(c, s):
    """(table class, table id, Huffman symbol) of a (run, size, value) symbol."""
    run, size, _ = s
    return (0 if run < 0 else 1), (0 if c == 0 else 1), (size if run < 0 else (run << 4) | size)


def tables(stream, ncomp, optimize):
    """{(class, id): (bits, huffval)} for the tables the scan uses."""
    used = [(0, 0), (1, 0)] + ([(0, 1), (1, 1)] if ncomp == 3 else [])
    if not optimize:
        std = {(0, 0): jr.DC_LUMA, (1, 0): jr.AC_LUMA, (0, 1): jr.DC_CHROMA, (1, 1): jr.AC_CHROMA}
        return {k: (list(std[k][0]), list(std[k][1])) for k in used}
    counts = {k: [0] * 256 for k in used}
    for _, c, s in stream:
        tc, th, v = _sym_key(c, s)
        counts[(tc, th)][v] += 1
    return {k: HO.gen_optimal_table(counts[k]) for k in used}


def scan_bytes(stream, tabs, nmcu, restart=0):
    codes = {k: HO.derived_codes(*v) for k, v in tabs.items()}
    out, fields, cur = bytearray(), [], 0

    def flush():
        _, stuffed = jr.pack_bits(fields)
        out.extend(stuffed)
        fields.clear()

    for i, c, s in stream:
        if restart and i != cur and i % restart == 0:
            flush()
            out.extend(bytes([0xFF, 0xD0 + (i // restart - 1) % 8]))
        cur = i
        tc, th, v = _sym_key(c, s)
        code, ln = codes[(tc, th)][v]
        fields.append((code, ln))
        if s[1]:
            fields.append(((s[2] if s[2] >= 0 else s[2] - 1) & ((1 << s[1]) - 1), s[1]))
    flush()
    return bytes(out)


def headers(w, h, qt, mode, tabs, restart=0):
    ncomp = 1 if mode == 'gray' else 3
    hdr = b'\xFF\xD8' + jr.seg(0xE0, b'JFIF\x00' + bytes([1, 1, 0, 0, 1, 0, 1, 0, 0]))
    for t in range(1 if ncomp == 1 else 2):
        hdr += jr.seg(0xDB, bytes([t]) + bytes(qt[t][z] for z in jr.ZIGZAG))
    hs, vs = SAMP[mode]
    sof = bytes([8]) + h.to_bytes(2, 'big') + w.to_bytes(2, 'big') + bytes([ncomp])
    for c in range(ncomp):
        sof += bytes([c + 1, (hs << 4 | vs) if c == 0 else 0x11, 0 if c == 0 else 1])
    hdr += jr.seg(0xC0, sof)
    for th in range(1 if ncomp == 1 else 2):
        for tc in (0, 1):
            bits, vals = tabs[(tc, th)]
            hdr += jr.seg(0xC4, bytes([(tc << 4) | th]) + bytes(bits) + bytes(vals))
    if restart:
        hdr += jr.seg(0xDD, restart.to_bytes(2, 'big'))
    sos = bytes([ncomp])
    for c in range(ncomp):
        sos += bytes([c + 1, 0x00 if c == 0 else 0x11])
    return hdr + jr.seg(0xDA, sos + bytes([0, 63, 0]))


def encode(img, qtables, mode, optimize=False, restart=0):
    """-> dict(jpeg=bytes, tables=..., counts per table, nmcu)."""
    a = np.asarray(img)
    h, w = a.shape[:2]
    qt = [list(map(int, qtables[0])), list(map(int, qtables[1 if len(qtables) > 1 else 0]))]
    ml = mcus(a, qt, mode)
    stream = symbol_stream(ml, restart)
    tabs = tables(stream, 1 if mode == 'gray' else 3, optimize)
    scan = scan_bytes(stream, tabs, len(ml), restart)
    jpeg = headers(w, h, qt, mode, tabs, restart) + scan + b'\xFF\xD9'
    return dict(jpeg=jpeg, tables=tabs, nmcu=len(ml), nsym=len(stream))
