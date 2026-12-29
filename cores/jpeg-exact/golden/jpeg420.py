"""jpeg420.py - STRETCH: golden model for Pillow's default RGB save (4:2:0, h2v2).

libjpeg details reproduced (jcsample.c h2v2_downsample, jcprepct.c, jccoefct.c):
  * Y is edge-replicated to the iMCU height (16 rows) and width_in_blocks x 8 columns;
    chroma full-resolution rows are replicated only to an even count and columns to
    2 x chroma_width_in_blocks x 8 before downsampling, then the *downsampled* rows are
    replicated to the iMCU height (found by decoding Pillow's coefficients: bug_log B21);
  * h2v2: out = (a + b + c + d + bias) >> 2, bias alternating 1, 2 across output columns;
  * MCU = 4 Y blocks (2x2, row-major) + Cb + Cr; Y blocks beyond width_in_blocks /
    height_in_blocks inside the last MCU column / row are *dummy blocks*: all-zero AC and
    DC copied from the previous block (left neighbour; for a dummy row, the block just
    before it in the MCU), quantized domain.
The RTL implements the same behaviour (rtl/strip_reader.sv, rtl/symbol_gen.sv)."""
import numpy as np
import jpeg_ref as jr


def _rep(p, h, w):
    H, W = p.shape
    return p[np.minimum(np.arange(h), H - 1)][:, np.minimum(np.arange(w), W - 1)]


def h2v2(p):
    s = p[0::2, 0::2] + p[0::2, 1::2] + p[1::2, 0::2] + p[1::2, 1::2]
    bias = np.where(np.arange(s.shape[1]) % 2 == 0, 1, 2)[None, :]
    return (s + bias) >> 2


def _quant_blocks(plane, q):
    b = jr.plane_blocks(plane) - 128
    coefs, _ = jr.fdct_blocks(b)
    return jr.quantize(coefs, q).reshape(-1, 64)[:, jr.ZIGZAG]


def encode420(img, qtables):
    a = np.asarray(img).astype(np.int64)
    assert a.ndim == 3
    h, w = a.shape[:2]
    ycc = jr.rgb2ycc(a)
    mcux, mcuy = (w + 15) // 16, (h + 15) // 16
    ybw, ybh = (w + 7) // 8, (h + 7) // 8                 # Y width/height in blocks
    cbw, cbh = ((w + 1) // 2 + 7) // 8, ((h + 1) // 2 + 7) // 8
    qt = [list(map(int, qtables[0])), list(map(int, qtables[1]))]
    Y = _rep(ycc[..., 0], mcuy * 16, ybw * 8)
    yq = _quant_blocks(Y, qt[0]).reshape(mcuy * 2, ybw, 64)
    chroma = []
    for c in (1, 2):
        # rows: only to the row-group height (2) before downsampling; the downsampled rows
        # are then replicated to the iMCU height (jcprepct.c, second expand_bottom_edge)
        full = _rep(ycc[..., c], (h + 1) // 2 * 2, cbw * 16)
        ds = _rep(h2v2(full), cbh * 8, cbw * 8)
        chroma.append(_quant_blocks(ds, qt[1]).reshape(cbh, cbw, 64))
    assert cbw == mcux and cbh == mcuy
    seq = []                                           # (component, zigzag block)
    for my in range(mcuy):
        for mx in range(mcux):
            for yy in range(2):
                for xx in range(2):
                    by, bx = 2 * my + yy, 2 * mx + xx
                    if by < ybh and bx < ybw:
                        blk = yq[by, bx].copy()
                    else:
                        blk = np.zeros(64, np.int64)
                        prev = seq[-1][1]               # left neighbour or block before the dummy row
                        blk[0] = prev[0]
                    seq.append((0, blk))
            seq.append((1, chroma[0][my, mx]))
            seq.append((2, chroma[1][my, mx]))
    preds = [0, 0, 0]
    fields = []
    for c, blk in seq:
        syms, preds[c] = jr.block_symbols(blk, preds[c])
        for s in syms:
            fields.extend(jr.sym_bits(s, 0 if c == 0 else 1))
    _, scan = jr.pack_bits(fields)
    hdr = bytearray(jr.headers(w, h, qt, 3))
    i = hdr.index(b'\xff\xc0')
    hdr[i + 11] = 0x22                                 # Y sampling factors 2x2
    return bytes(hdr) + scan + b'\xff\xd9'
