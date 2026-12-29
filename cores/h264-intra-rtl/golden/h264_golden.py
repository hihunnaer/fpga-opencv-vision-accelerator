#!/usr/bin/env python3
"""Bit-exact Python golden model of the h264-intra-rtl encoder.

H.264 Baseline, 4:2:0 8-bit, every picture = SPS + PPS + one IDR slice,
CAVLC, Intra16x16 (V/H/DC/Plane) + chroma intra (DC/H/V/Plane), fixed QP,
deblocking disabled (disable_deblocking_filter_idc = 1).
I_PCM fallback when a quantised level cannot be coded with the Baseline
level_prefix <= 15 escape range (see docs/design-decisions.md).

This file is the *reference* the RTL must match byte-for-byte, and its
reconstruction must equal FFmpeg's decode of the bytes it writes.
Everything is plain integer arithmetic -- no floats anywhere.
"""
from cavlc_tables import (COEFF_TOKEN, CHROMA_DC_COEFF_TOKEN, TOTAL_ZEROS,
                          CHROMA_DC_TOTAL_ZEROS, RUN_BEFORE)

# ----------------------------------------------------------------------------
# constants
# ----------------------------------------------------------------------------
ZIGZAG4x4 = [0, 1, 4, 8, 5, 2, 3, 6, 9, 12, 13, 10, 7, 11, 14, 15]   # raster idx
# forward quant multipliers MF[qp%6][class]; class 0:(even,even) 1:(odd,odd) 2:other
MF = [[13107, 5243, 8066], [11916, 4660, 7490], [10082, 4194, 6554],
      [9362, 3647, 5825], [8192, 3355, 5243], [7282, 2893, 4559]]
# dequant V[qp%6][class]  (LevelScale4x4 = 16*V with flat scaling matrices)
V = [[10, 16, 13], [11, 18, 14], [13, 20, 16], [14, 23, 18], [16, 25, 20], [18, 29, 23]]
QPC_TABLE = [29, 30, 31, 32, 32, 33, 34, 34, 35, 35, 36, 36, 37, 37, 37, 38,
             38, 38, 39, 39, 39, 39]
# luma4x4BlkIdx -> (x, y) offset inside the MB
BLK_XY = [(((b >> 2) & 1) * 8 + (b & 1) * 4, ((b >> 3) & 1) * 8 + ((b >> 1) & 1) * 4)
          for b in range(16)]
LEVEL_MAX = 2063        # |level| <= 2063 is always codable with level_prefix <= 15
PRED_V, PRED_H, PRED_DC, PRED_P = 0, 1, 2, 3            # Intra16x16PredMode
CPRED_DC, CPRED_H, CPRED_V, CPRED_P = 0, 1, 2, 3        # intra_chroma_pred_mode


def pos_class(i):
    r, c = i >> 2, i & 3
    if (r & 1) == 0 and (c & 1) == 0:
        return 0
    if (r & 1) == 1 and (c & 1) == 1:
        return 1
    return 2


POS_CLASS = [pos_class(i) for i in range(16)]


def chroma_qp(qp):
    q = min(max(qp, 0), 51)
    return q if q < 30 else QPC_TABLE[q - 30]


def clip255(x):
    return 0 if x < 0 else (255 if x > 255 else x)


# ----------------------------------------------------------------------------
# bit writer
# ----------------------------------------------------------------------------
class BitWriter:
    def __init__(self):
        self.bits = []          # list of 0/1

    def u(self, n, v):
        assert 0 <= v < (1 << n) or n == 0, (n, v)
        for i in range(n - 1, -1, -1):
            self.bits.append((v >> i) & 1)

    def ue(self, k):
        assert k >= 0
        m = (k + 1).bit_length() - 1
        self.u(m, 0)
        self.u(m + 1, k + 1)

    def se(self, v):
        self.ue(2 * v - 1 if v > 0 else -2 * v)

    def byte_aligned(self):
        return len(self.bits) % 8 == 0

    def align_zero(self):
        while len(self.bits) % 8:
            self.bits.append(0)

    def trailing(self):
        self.bits.append(1)
        self.align_zero()

    def tobytes(self):
        assert len(self.bits) % 8 == 0
        out = bytearray()
        for i in range(0, len(self.bits), 8):
            b = 0
            for x in self.bits[i:i + 8]:
                b = (b << 1) | x
            out.append(b)
        return bytes(out)


def emulation_prevention(rbsp):
    """00 00 0x (x<=3) -> 00 00 03 0x  (H.264 7.4.1)."""
    out = bytearray()
    zeros = 0
    for b in rbsp:
        if zeros >= 2 and b <= 3:
            out.append(3)
            zeros = 0
        out.append(b)
        zeros = zeros + 1 if b == 0 else 0
    return bytes(out)


def nal(nal_ref_idc, nal_type, rbsp):
    return b'\x00\x00\x00\x01' + bytes([(nal_ref_idc << 5) | nal_type]) + emulation_prevention(rbsp)


# ----------------------------------------------------------------------------
# headers
# ----------------------------------------------------------------------------
def level_idc(w_mbs, h_mbs):
    """smallest level whose MaxFS (Table A-1) covers the picture size:
    3.0 <= 1620 MBs, 3.1 <= 3600, 3.2 <= 5120, 4.0 <= 8192, else 5.1 (<= 36864).
    A.3.1 also requires PicWidthInMbs and FrameHeightInMbs <= sqrt(8*MaxFS):
    3.0 -> 113, 3.1 -> 169, 3.2 -> 202, 4.0 -> 256 (with W,H <= 128 MBs only 3.0 is limited).
    (Bit-rate / MinCR limits are not tracked: fixed QP, no rate control.)"""
    n = w_mbs * h_mbs
    if n <= 1620 and w_mbs <= 113 and h_mbs <= 113:
        return 30
    return 31 if n <= 3600 else 32 if n <= 5120 else 40 if n <= 8192 else 51


def crop_offsets(w_mbs, h_mbs, crop):
    """frame_crop_right/bottom_offset (units of 2 samples, 4:2:0 frame) for a displayed size
    crop = (W, H); odd sizes are rounded up to even (4:2:0 cannot crop to an odd size)."""
    if crop is None:
        return 0, 0
    we, he = crop[0] + (crop[0] & 1), crop[1] + (crop[1] & 1)
    return (16 * w_mbs - we) // 2, (16 * h_mbs - he) // 2


def sps_rbsp(w_mbs, h_mbs, crop=None, cabac=False):
    bw = BitWriter()
    if cabac:
        bw.u(8, 77)             # profile_idc Main (v2.0 CABAC)
        bw.u(1, 0); bw.u(1, 1)  # constraint_set0 = 0, constraint_set1 = 1 (Main)
    else:
        bw.u(8, 66)             # profile_idc Baseline
        bw.u(1, 1); bw.u(1, 0)  # constraint_set0 = 1 (Baseline); constraint_set1 = 0 (see design-decisions §2)
    bw.u(1, 0); bw.u(1, 0); bw.u(1, 0); bw.u(1, 0); bw.u(2, 0)
    bw.u(8, level_idc(w_mbs, h_mbs))
    bw.ue(0)                    # seq_parameter_set_id
    bw.ue(0)                    # log2_max_frame_num_minus4
    bw.ue(2)                    # pic_order_cnt_type
    bw.ue(1)                    # max_num_ref_frames
    bw.u(1, 0)                  # gaps_in_frame_num_value_allowed_flag
    bw.ue(w_mbs - 1)
    bw.ue(h_mbs - 1)
    bw.u(1, 1)                  # frame_mbs_only_flag
    bw.u(1, 1)                  # direct_8x8_inference_flag
    cr, cb = crop_offsets(w_mbs, h_mbs, crop)
    if cr or cb:
        bw.u(1, 1)              # frame_cropping_flag (Stretch 3)
        bw.ue(0); bw.ue(cr); bw.ue(0); bw.ue(cb)   # left, right, top, bottom (CropUnit = 2)
    else:
        bw.u(1, 0)              # frame_cropping_flag
    bw.u(1, 0)                  # vui_parameters_present_flag
    bw.trailing()
    return bw.tobytes()


def pps_rbsp(cabac=False):
    bw = BitWriter()
    bw.ue(0); bw.ue(0)          # pps id, sps id
    bw.u(1, 1 if cabac else 0)  # entropy_coding_mode_flag (0 CAVLC, 1 CABAC)
    bw.u(1, 0)                  # bottom_field_pic_order_in_frame_present_flag
    bw.ue(0)                    # num_slice_groups_minus1
    bw.ue(0); bw.ue(0)          # num_ref_idx_l0/l1_default_active_minus1
    bw.u(1, 0); bw.u(2, 0)      # weighted_pred_flag, weighted_bipred_idc
    bw.se(0); bw.se(0)          # pic_init_qp_minus26, pic_init_qs_minus26
    bw.se(0)                    # chroma_qp_index_offset
    bw.u(1, 1)                  # deblocking_filter_control_present_flag
    bw.u(1, 0)                  # constrained_intra_pred_flag
    bw.u(1, 0)                  # redundant_pic_cnt_present_flag
    bw.trailing()
    return bw.tobytes()


# Multi-slice (v2.1): a slice is SLICE_ROWS whole MB rows (0 = one slice per picture).  Only the
# top neighbours (B, C, D) can lie in another slice; they are then "not available" for intra
# prediction, nC, ctxIdxInc and mv prediction.  Deblocking (disable_deblocking_filter_idc 0) still
# filters across slice edges.  Set by encode_frame / encode_p_frame for the picture being coded.
SLICE_ROWS = 0


def top_ok(mby):
    """the MB row above mby exists and belongs to the same slice."""
    return mby > 0 and (SLICE_ROWS == 0 or mby % SLICE_ROWS != 0)


def slice_starts(hm, slice_rows):
    """first MB row of each slice."""
    return list(range(0, hm, slice_rows)) if slice_rows else [0]


def slice_header(bw, qp, idr_pic_id, deblock=True, first_mb=0):
    bw.ue(first_mb)             # first_mb_in_slice
    bw.ue(7)                    # slice_type I (all slices of picture are I)
    bw.ue(0)                    # pic_parameter_set_id
    bw.u(4, 0)                  # frame_num
    bw.ue(idr_pic_id)           # idr_pic_id
    # pic_order_cnt_type 2 -> nothing
    bw.u(1, 0)                  # no_output_of_prior_pics_flag
    bw.u(1, 0)                  # long_term_reference_flag
    bw.se(qp - 26)              # slice_qp_delta
    if deblock:
        bw.ue(0)                # disable_deblocking_filter_idc = 0 (in-loop filter on)
        bw.se(0)                # slice_alpha_c0_offset_div2
        bw.se(0)                # slice_beta_offset_div2
    else:
        bw.ue(1)                # disable_deblocking_filter_idc = 1


# ----------------------------------------------------------------------------
# transforms / quantisation (encoder side) and dequant / inverse (decoder side)
# ----------------------------------------------------------------------------
def fwd4x4(x):
    """x: 16 residuals raster -> W = Cf X Cf^T (raster)."""
    t = [0] * 16
    for r in range(4):                      # horizontal
        a, b, c, d = x[4 * r:4 * r + 4]
        s03, d03, s12, d12 = a + d, a - d, b + c, b - c
        t[4 * r + 0] = s03 + s12
        t[4 * r + 1] = 2 * d03 + d12
        t[4 * r + 2] = s03 - s12
        t[4 * r + 3] = d03 - 2 * d12
    w = [0] * 16
    for col in range(4):                    # vertical
        a, b, c, d = t[col], t[4 + col], t[8 + col], t[12 + col]
        s03, d03, s12, d12 = a + d, a - d, b + c, b - c
        w[col] = s03 + s12
        w[4 + col] = 2 * d03 + d12
        w[8 + col] = s03 - s12
        w[12 + col] = d03 - 2 * d12
    return w


def hadamard4x4(x):
    t = [0] * 16
    for r in range(4):
        a, b, c, d = x[4 * r:4 * r + 4]
        t[4 * r + 0] = a + b + c + d
        t[4 * r + 1] = a + b - c - d
        t[4 * r + 2] = a - b - c + d
        t[4 * r + 3] = a - b + c - d
    y = [0] * 16
    for col in range(4):
        a, b, c, d = t[col], t[4 + col], t[8 + col], t[12 + col]
        y[col] = a + b + c + d
        y[4 + col] = a + b - c - d
        y[8 + col] = a - b - c + d
        y[12 + col] = a - b + c - d
    return y


def quant(w, mf, qbits, f):
    a = abs(w)
    z = (a * mf + f) >> qbits
    return -z if w < 0 else z


def quant_ac_block(w, qp, start):
    """quantise positions start..15 of a 4x4 block (start=1 for I16 AC/chroma AC)."""
    qbits = 15 + qp // 6
    f = (1 << qbits) // 3
    m = MF[qp % 6]
    return [0 if i < start else quant(w[i], m[POS_CLASS[i]], qbits, f) for i in range(16)]


def dequant_ac(c, qp):
    v = V[qp % 6]
    s = qp // 6
    return [(c[i] * v[POS_CLASS[i]]) << s for i in range(16)]


def idct4x4(d):
    """spec 8.5.12.2: horizontal pass, vertical pass, then (x+32)>>6."""
    f = [0] * 16
    for r in range(4):
        d0, d1, d2, d3 = d[4 * r:4 * r + 4]
        e0, e1, e2, e3 = d0 + d2, d0 - d2, (d1 >> 1) - d3, d1 + (d3 >> 1)
        f[4 * r:4 * r + 4] = [e0 + e3, e1 + e2, e1 - e2, e0 - e3]
    out = [0] * 16
    for col in range(4):
        f0, f1, f2, f3 = f[col], f[4 + col], f[8 + col], f[12 + col]
        g0, g1, g2, g3 = f0 + f2, f0 - f2, (f1 >> 1) - f3, f1 + (f3 >> 1)
        h = [g0 + g3, g1 + g2, g1 - g2, g0 - g3]
        for r in range(4):
            out[4 * r + col] = (h[r] + 32) >> 6
    return out, f


# ----------------------------------------------------------------------------
# intra prediction
# ----------------------------------------------------------------------------
def pred_luma16(mode, top, left, tl):
    """top: 16 samples or None, left: 16 samples or None, tl: int or None.
    returns 256 samples raster or None if mode not available."""
    if mode == PRED_V:
        if top is None:
            return None
        return [top[x] for y in range(16) for x in range(16)]
    if mode == PRED_H:
        if left is None:
            return None
        return [left[y] for y in range(16) for x in range(16)]
    if mode == PRED_DC:
        if top is not None and left is not None:
            dc = (sum(top) + sum(left) + 16) >> 5
        elif left is not None:
            dc = (sum(left) + 8) >> 4
        elif top is not None:
            dc = (sum(top) + 8) >> 4
        else:
            dc = 128
        return [dc] * 256
    # plane
    if top is None or left is None:
        return None
    H = sum((x + 1) * (top[8 + x] - (top[6 - x] if x < 7 else tl)) for x in range(8))
    Vv = sum((y + 1) * (left[8 + y] - (left[6 - y] if y < 7 else tl)) for y in range(8))
    a = 16 * (left[15] + top[15])
    b = (5 * H + 32) >> 6
    c = (5 * Vv + 32) >> 6
    return [clip255((a + b * (x - 7) + c * (y - 7) + 16) >> 5) for y in range(16) for x in range(16)]


def pred_chroma8(mode, top, left, tl):
    """8x8 chroma prediction (4:2:0). returns 64 samples raster or None."""
    if mode == CPRED_DC:
        out = [0] * 64
        for by in range(2):
            for bx in range(2):
                st = sum(top[4 * bx:4 * bx + 4]) if top is not None else None
                sl = sum(left[4 * by:4 * by + 4]) if left is not None else None
                if (bx, by) in ((0, 0), (1, 1)):
                    if st is not None and sl is not None:
                        dc = (st + sl + 4) >> 3
                    elif sl is not None:
                        dc = (sl + 2) >> 2
                    elif st is not None:
                        dc = (st + 2) >> 2
                    else:
                        dc = 128
                elif (bx, by) == (1, 0):
                    if st is not None:
                        dc = (st + 2) >> 2
                    elif sl is not None:
                        dc = (sl + 2) >> 2
                    else:
                        dc = 128
                else:  # (0,1)
                    if sl is not None:
                        dc = (sl + 2) >> 2
                    elif st is not None:
                        dc = (st + 2) >> 2
                    else:
                        dc = 128
                for y in range(4):
                    for x in range(4):
                        out[(4 * by + y) * 8 + 4 * bx + x] = dc
        return out
    if mode == CPRED_H:
        if left is None:
            return None
        return [left[y] for y in range(8) for x in range(8)]
    if mode == CPRED_V:
        if top is None:
            return None
        return [top[x] for y in range(8) for x in range(8)]
    if top is None or left is None:
        return None
    H = sum((x + 1) * (top[4 + x] - (top[2 - x] if x < 3 else tl)) for x in range(4))
    Vv = sum((y + 1) * (left[4 + y] - (left[2 - y] if y < 3 else tl)) for y in range(4))
    a = 16 * (left[7] + top[7])
    b = (34 * H + 32) >> 6
    c = (34 * Vv + 32) >> 6
    return [clip255((a + b * (x - 3) + c * (y - 3) + 16) >> 5) for y in range(8) for x in range(8)]


def sad(a, b):
    return sum(abs(x - y) for x, y in zip(a, b))


# ----------------------------------------------------------------------------
# CAVLC residual block encoding
# ----------------------------------------------------------------------------
def nc_table(nc):
    if nc < 2:
        return 0
    if nc < 4:
        return 1
    if nc < 8:
        return 2
    return 3


def encode_level_codes(levels_rev, trailing_ones, total_coeff):
    """levels_rev: non-T1 levels in reverse scan order (high freq first).
    returns list of (nbits, value) codewords."""
    out = []
    suffix_len = 1 if (total_coeff > 10 and trailing_ones < 3) else 0
    for i, lev in enumerate(levels_rev):
        level_code = 2 * lev - 2 if lev > 0 else -2 * lev - 1
        if i == 0 and trailing_ones < 3:
            level_code -= 2
        if suffix_len == 0:
            if level_code < 14:
                prefix, sbits, sval = level_code, 0, 0
            elif level_code < 30:
                prefix, sbits, sval = 14, 4, level_code - 14
            else:
                prefix, sbits, sval = 15, 12, level_code - 30
        else:
            if level_code < (15 << suffix_len):
                prefix, sbits, sval = level_code >> suffix_len, suffix_len, level_code & ((1 << suffix_len) - 1)
            else:
                prefix, sbits, sval = 15, 12, level_code - (15 << suffix_len)
        assert prefix <= 15 and 0 <= sval < (1 << sbits if sbits else 1), (lev, level_code, suffix_len)
        out.append((prefix + 1, 1))         # level_prefix: prefix zeros then a 1
        if sbits:
            out.append((sbits, sval))
        if suffix_len == 0:
            suffix_len = 1
        if abs(lev) > (3 << (suffix_len - 1)) and suffix_len < 6:
            suffix_len += 1
    return out


def cavlc_block(coeffs, nc, max_num):
    """coeffs: list in scan order (length max_num). nc: -1 for chroma DC.
    returns (codewords [(nbits,value)], total_coeff)."""
    nz = [i for i, c in enumerate(coeffs) if c != 0]
    total = len(nz)
    # trailing ones
    t1 = 0
    for i in reversed(nz):
        if abs(coeffs[i]) == 1 and t1 < 3:
            t1 += 1
        else:
            break
    out = []
    if nc == -1:
        out.append(CHROMA_DC_COEFF_TOKEN[4 * total + t1])
    else:
        out.append(COEFF_TOKEN[nc_table(nc)][4 * total + t1])
    if total == 0:
        return out, 0
    rev = [coeffs[i] for i in reversed(nz)]
    for k in range(t1):
        out.append((1, 1 if rev[k] < 0 else 0))
    out += encode_level_codes(rev[t1:], t1, total)
    if total < max_num:
        tz = nz[-1] + 1 - total
        tab = CHROMA_DC_TOTAL_ZEROS if nc == -1 else TOTAL_ZEROS
        out.append(tab[total - 1][tz])
    else:
        tz = 0
    zeros_left = tz
    pos = list(reversed(nz))
    for k in range(total - 1):
        if zeros_left <= 0:
            break
        run = pos[k] - pos[k + 1] - 1
        out.append(RUN_BEFORE[min(zeros_left, 7) - 1][run])
        zeros_left -= run
    return out, total


def put_codes(bw, codes):
    for n, v in codes:
        bw.u(n, v)


# ----------------------------------------------------------------------------
# colour handling (input side, also mirrored by RTL / testbench)
# ----------------------------------------------------------------------------
def chroma422_to_420(c422):
    """vertical 2:1 average of rows 2k, 2k+1: (a+b+1)>>1.  c422: list of rows.
    An odd last row is paired with itself (frame cropping, odd height)."""
    rows = c422 if len(c422) % 2 == 0 else c422 + [c422[-1]]
    return [[(a + b + 1) >> 1 for a, b in zip(rows[2 * k], rows[2 * k + 1])]
            for k in range(len(rows) // 2)]


def pad_to_mbs(Y, Cb422, Cr422):
    """Frame cropping (Stretch 3): any W x H >= 1 -> coded size ceil16(W) x ceil16(H).
    Input: real 4:2:2 planes (Y: H x W, Cb422/Cr422: H x ceil(W/2)); for an odd W the last
    chroma column has a Cb sample but no Cr sample in the UG934 stream: the caller sets that Cr
    to the previous Cr of the line (128 if W == 1), as the RTL front-end does.
    Padding (identical to rtl/h264_frontend.sv): horizontally in the 4:2:2 domain by repeating
    the last sample (luma) / last chroma column; then 4:2:0 conversion (odd H: the last row is
    paired with itself); then vertically by repeating the last luma row / last 4:2:0 chroma row.
    returns (Y, Cb420, Cr420, (W, H))."""
    H, W = len(Y), len(Y[0])
    Wp, Hp = -(-W // 16) * 16, -(-H // 16) * 16
    Yh = [row + [row[-1]] * (Wp - W) for row in Y]
    C = [[row + [row[-1]] * (Wp // 2 - len(row)) for row in P] for P in (Cb422, Cr422)]
    C = [chroma422_to_420(P) for P in C]
    Yp = Yh + [Yh[-1][:] for _ in range(Hp - H)]
    C = [P + [P[-1][:] for _ in range(Hp // 2 - len(P))] for P in C]
    return Yp, C[0], C[1], (W, H)


# ----------------------------------------------------------------------------
# macroblock / frame encoder
# ----------------------------------------------------------------------------
class FrameResult:
    pass


FORCE_I4 = None   # test hook: None = normal decision, True/False = force I_NxN / I16x16


def encode_frame(Y, Cb, Cr, qp, idr_pic_id=0, stats=None, deblock=True, i4=False, crop=None, cabac=False,
                 slice_rows=0):
    global SLICE_ROWS
    SLICE_ROWS = slice_rows
    try:
        return _encode_frame(Y, Cb, Cr, qp, idr_pic_id, stats, deblock, i4, crop, cabac, slice_rows)
    finally:
        SLICE_ROWS = 0


def _encode_frame(Y, Cb, Cr, qp, idr_pic_id, stats, deblock, i4, crop, cabac, slice_rows):
    """Y: H rows x W, Cb/Cr: H/2 rows x W/2 (already 4:2:0).
    returns FrameResult with .bytes (Annex-B: SPS,PPS,IDR), .Y .Cb .Cr = decoder output
    (deblocked when deblock=True), .Yu .Cbu .Cru = reconstruction before the loop filter
    (what intra prediction uses), .mb_info list.
    crop = (W, H) displayed size (Y/Cb/Cr already padded by pad_to_mbs): SPS frame cropping.
    .Y etc. stay the full coded size; a decoder outputs the top-left (W+W%2) x (H+H%2)."""
    H, W = len(Y), len(Y[0])
    assert H % 16 == 0 and W % 16 == 0 and H >= 16 and W >= 16
    wm, hm = W // 16, H // 16
    qpc = chroma_qp(qp)
    RY = [[0] * W for _ in range(H)]
    RU = [[0] * (W // 2) for _ in range(H // 2)]
    RV = [[0] * (W // 2) for _ in range(H // 2)]
    # total_coeff memories for nC: luma[mby*4+by][mbx*4+bx], chroma per comp
    tcY = [[0] * (wm * 4) for _ in range(hm * 4)]
    tcC = [[[0] * (wm * 2) for _ in range(hm * 2)] for _ in range(2)]
    m4 = [[2] * (wm * 4) for _ in range(hm * 4)]      # Intra4x4 modes (2 for non-I4 MBs)
    starts = slice_starts(hm, slice_rows)
    info = []
    cavlc = b''
    for si, row0 in enumerate(starts):
        row1 = starts[si + 1] if si + 1 < len(starts) else hm
        bw = BitWriter()
        slice_header(bw, qp, idr_pic_id, deblock, row0 * wm)
        for mby in range(row0, row1):
            for mbx in range(wm):
                mi = encode_mb(bw, Y, Cb, Cr, RY, RU, RV, tcY, tcC, mbx, mby, qp, qpc, m4, i4, wm)
                info.append(mi)
        bw.trailing()
        cavlc += nal(3, 5, bw.tobytes())
    r = FrameResult()
    if cabac:
        import cabac as cb
        r.bytes_cavlc = nal(3, 7, sps_rbsp(wm, hm, crop)) + nal(3, 8, pps_rbsp()) + cavlc
        rbsps, scs = [], []
        for si, row0 in enumerate(starts):
            row1 = starts[si + 1] if si + 1 < len(starts) else hm
            bw = BitWriter()
            slice_header(bw, qp, idr_pic_id, deblock, row0 * wm)
            scs.append(cb.slice_data(bw, [mi['syn'] for mi in info[row0 * wm:row1 * wm]], wm, hm, qp, True,
                                     0, row0 * wm))
            rbsps.append(bw.tobytes())
        vcl, r.cabac_zero_words = cb.vcl_nals(3, 5, rbsps, sum(s.e.bins for s in scs), wm * hm)
        r.cabac, r.cabac_slices = scs[0], scs
        r.bytes = nal(3, 7, sps_rbsp(wm, hm, crop, True)) + nal(3, 8, pps_rbsp(True)) + vcl
    else:
        r.bytes = nal(3, 7, sps_rbsp(wm, hm, crop)) + nal(3, 8, pps_rbsp()) + cavlc
    r.Yu, r.Cbu, r.Cru = RY, RU, RV
    r.mb_info = info
    if deblock:
        from deblock import deblock_frame
        DY, DU, DV = [row[:] for row in RY], [row[:] for row in RU], [row[:] for row in RV]
        mbq = [[0 if info[my * wm + mx]['pcm'] else qp for mx in range(wm)] for my in range(hm)]
        deblock_frame(DY, DU, DV, wm, hm, mbq, chroma_qp)
        r.Y, r.Cb, r.Cr = DY, DU, DV
    else:
        r.Y, r.Cb, r.Cr = RY, RU, RV
    return r


def nc_of(tc, r, c, avail_a, avail_b):
    na = tc[r][c - 1] if avail_a else None
    nb = tc[r - 1][c] if avail_b else None
    if na is not None and nb is not None:
        return (na + nb + 1) >> 1
    if na is not None:
        return na
    if nb is not None:
        return nb
    return 0


def encode_mb(bw, Y, Cb, Cr, RY, RU, RV, tcY, tcC, mbx, mby, qp, qpc, m4=None, i4=False, wm=0):
    x0, y0 = mbx * 16, mby * 16
    src = [Y[y0 + y][x0 + x] for y in range(16) for x in range(16)]
    srcC = [[C[y0 // 2 + y][x0 // 2 + x] for y in range(8) for x in range(8)] for C in (Cb, Cr)]
    top = [RY[y0 - 1][x0 + x] for x in range(16)] if top_ok(mby) else None
    left = [RY[y0 + y][x0 - 1] for y in range(16)] if mbx > 0 else None
    tl = RY[y0 - 1][x0 - 1] if (mbx > 0 and top_ok(mby)) else None
    # ---- luma mode decision: SAD, ties -> lowest mode number (V,H,DC,P)
    best = None
    for m in (PRED_V, PRED_H, PRED_DC, PRED_P):
        p = pred_luma16(m, top, left, tl)
        if p is None:
            continue
        s = sad(src, p)
        if best is None or s < best[0]:
            best = (s, m, p)
    _, lmode, lpred = best
    # ---- Intra4x4 alternative (Stretch 2): decided on SAD + lambda * mode bits
    use_i4, r4 = False, None
    if i4:
        from intra4x4 import i4_path, LAMBDA, I4_MB_PENALTY
        r4 = i4_path(src, RY, mbx, mby, wm, qp, m4)
        use_i4 = r4['cost'] < best[0] + LAMBDA[qp] * I4_MB_PENALTY
        if FORCE_I4 is not None:          # test hook (tb/golden/test_i4_coverage.py)
            use_i4 = FORCE_I4
    # ---- chroma mode decision: SAD(Cb)+SAD(Cr), ties -> lowest (DC,H,V,P)
    cx0, cy0 = x0 // 2, y0 // 2
    ctop = [[R[cy0 - 1][cx0 + x] for x in range(8)] if top_ok(mby) else None for R in (RU, RV)]
    cleft = [[R[cy0 + y][cx0 - 1] for y in range(8)] if mbx > 0 else None for R in (RU, RV)]
    ctl = [R[cy0 - 1][cx0 - 1] if (mbx > 0 and top_ok(mby)) else None for R in (RU, RV)]
    bestc = None
    for m in (CPRED_DC, CPRED_H, CPRED_V, CPRED_P):
        ps = [pred_chroma8(m, ctop[k], cleft[k], ctl[k]) for k in range(2)]
        if ps[0] is None:
            continue
        s = sad(srcC[0], ps[0]) + sad(srcC[1], ps[1])
        if bestc is None or s < bestc[0]:
            bestc = (s, m, ps)
    _, cmode, cpred = bestc

    # ---- luma forward transform + quant
    W4 = []
    for b in range(16):
        bx, by = BLK_XY[b]
        res = [src[(by + y) * 16 + bx + x] - lpred[(by + y) * 16 + bx + x] for y in range(4) for x in range(4)]
        W4.append(fwd4x4(res))
    # DC matrix in spatial layout: dcm[(by/4)*4 + bx/4]
    dcm = [0] * 16
    for b in range(16):
        bx, by = BLK_XY[b]
        dcm[(by // 4) * 4 + bx // 4] = W4[b][0]
    hd = [v >> 1 for v in hadamard4x4(dcm)]
    qbits = 15 + qp // 6
    f = (1 << qbits) // 3
    dc_lev = [quant(v, MF[qp % 6][0], qbits + 1, 2 * f) for v in hd]       # spatial raster
    ac_lev = [quant_ac_block(W4[b], qp, 1) for b in range(16)]            # per blk, raster
    cbp_l = 15 if any(any(a) for a in ac_lev) else 0

    # ---- chroma forward
    cW = []      # [comp][blk raster 0..3] -> 16 coeffs
    c_dc = []
    c_ac = []
    qbc = 15 + qpc // 6
    fc = (1 << qbc) // 3
    for k in range(2):
        ws = []
        for b in range(4):
            bx, by = (b & 1) * 4, (b >> 1) * 4
            res = [srcC[k][(by + y) * 8 + bx + x] - cpred[k][(by + y) * 8 + bx + x] for y in range(4) for x in range(4)]
            ws.append(fwd4x4(res))
        cW.append(ws)
        d0, d1, d2, d3 = ws[0][0], ws[1][0], ws[2][0], ws[3][0]
        hdc = [d0 + d1 + d2 + d3, d0 - d1 + d2 - d3, d0 + d1 - d2 - d3, d0 - d1 - d2 + d3]
        c_dc.append([quant(v, MF[qpc % 6][0], qbc + 1, 2 * fc) for v in hdc])
        c_ac.append([quant_ac_block(ws[b], qpc, 1) for b in range(4)])
    any_cac = any(any(a) for k in range(2) for a in c_ac[k])
    any_cdc = any(any(d) for d in c_dc)
    cbp_c = 2 if any_cac else (1 if any_cdc else 0)

    # ---- PCM fallback check
    luma_levels = [v for lv in r4['lev'] for v in lv] if use_i4 else dc_lev + [v for a in ac_lev for v in a]
    all_levels = luma_levels + [v for k in range(2) for v in c_dc[k]] + \
        [v for k in range(2) for a in c_ac[k] for v in a]
    use_pcm = max(abs(v) for v in all_levels) > LEVEL_MAX
    if use_i4:
        cbp_l = sum(1 << i for i in range(4) if any(any(r4['lev'][b]) for b in range(4 * i, 4 * i + 4)))
    mi = {'mbx': mbx, 'mby': mby, 'lmode': lmode, 'cmode': cmode, 'cbp_l': cbp_l, 'cbp_c': cbp_c, 'pcm': use_pcm,
          'i4': use_i4 and not use_pcm, 'modes': r4['modes'] if (use_i4 and not use_pcm) else None}
    if m4 is not None:                      # 4x4 mode memory for the predicted-mode derivation
        for b in range(16):
            gx, gy = BLK_XY[b][0] // 4, BLK_XY[b][1] // 4
            m4[mby * 4 + gy][mbx * 4 + gx] = r4['modes'][b] if (use_i4 and not use_pcm) else 2

    cdc_s = [list(c_dc[k]) for k in range(2)]
    cac_s = [[[c_ac[k][b][z] for z in ZIGZAG4x4[1:]] for b in range(4)] for k in range(2)]
    if use_pcm:
        mi['syn'] = {'t': 'PCM', 'pcm': list(src) + list(srcC[0]) + list(srcC[1])}
    elif use_i4:
        mi['syn'] = {'t': 'I4', 'flag': list(r4['flag']), 'rem': list(r4['rem']), 'cmode': cmode, 'cbp_l': cbp_l,
                     'cbp_c': cbp_c, 'l4': [[r4['lev'][b][z] for z in ZIGZAG4x4] for b in range(16)],
                     'cdc': cdc_s, 'cac': cac_s}
    else:
        mi['syn'] = {'t': 'I16', 'lmode': lmode, 'cmode': cmode, 'cbp_l': cbp_l, 'cbp_c': cbp_c,
                     'dc': [dc_lev[z] for z in ZIGZAG4x4],
                     'ac': [[ac_lev[b][z] for z in ZIGZAG4x4[1:]] for b in range(16)], 'cdc': cdc_s, 'cac': cac_s}
    if use_pcm:
        bw.ue(25)
        bw.align_zero()
        for v in src:
            bw.u(8, v)
        for k in range(2):
            for v in srcC[k]:
                bw.u(8, v)
        for y in range(16):
            for x in range(16):
                RY[y0 + y][x0 + x] = src[y * 16 + x]
        for k, R in enumerate((RU, RV)):
            for y in range(8):
                for x in range(8):
                    R[cy0 + y][cx0 + x] = srcC[k][y * 8 + x]
        for r in range(4):
            for c in range(4):
                tcY[mby * 4 + r][mbx * 4 + c] = 16
        for k in range(2):
            for r in range(2):
                for c in range(2):
                    tcC[k][mby * 2 + r][mbx * 2 + c] = 16
        return mi

    # ---- reconstruction (decoder-exact)
    fdc = hadamard4x4(dc_lev)
    ls0 = 16 * V[qp % 6][0]
    if qp >= 36:
        dcY = [(v * ls0) << (qp // 6 - 6) for v in fdc]
    else:
        dcY = [(v * ls0 + (1 << (5 - qp // 6))) >> (6 - qp // 6) for v in fdc]
    rng = RangeCheck()
    rng.chk(fdc); rng.chk(dcY)
    if use_i4:
        for b in range(16):
            d = dequant_ac(r4['lev'][b], qp)
            rng.chk(d)
            rng.chk(idct4x4(d)[1])
        for y in range(16):
            for x in range(16):
                RY[y0 + y][x0 + x] = r4['rec'][y * 16 + x]
    for b in range(16 if not use_i4 else 0):
        bx, by = BLK_XY[b]
        d = dequant_ac(ac_lev[b], qp)
        d[0] = dcY[(by // 4) * 4 + bx // 4]
        rng.chk(d)
        r, fi = idct4x4(d)
        rng.chk(fi)
        for y in range(4):
            for x in range(4):
                RY[y0 + by + y][x0 + bx + x] = clip255(lpred[(by + y) * 16 + bx + x] + r[4 * y + x])
    for k, R in enumerate((RU, RV)):
        c = c_dc[k]
        fc2 = [c[0] + c[1] + c[2] + c[3], c[0] - c[1] + c[2] - c[3], c[0] + c[1] - c[2] - c[3], c[0] - c[1] - c[2] + c[3]]
        dcC = [((v * 16 * V[qpc % 6][0]) << (qpc // 6)) >> 5 for v in fc2]
        rng.chk(fc2); rng.chk(dcC)
        for b in range(4):
            bx, by = (b & 1) * 4, (b >> 1) * 4
            d = dequant_ac(c_ac[k][b], qpc)
            d[0] = dcC[b]
            rng.chk(d)
            r, fi = idct4x4(d)
            rng.chk(fi)
            for y in range(4):
                for x in range(4):
                    R[cy0 + by + y][cx0 + bx + x] = clip255(cpred[k][(by + y) * 8 + bx + x] + r[4 * y + x])
    mi['range_ok'] = rng.ok

    # ---- bitstream
    if use_i4:
        from intra4x4 import CBP_INTRA_CBP2CODE
        bw.ue(0)                               # mb_type I_NxN (transform_size_8x8_flag absent)
        for b in range(16):
            bw.u(1, r4['flag'][b])             # prev_intra4x4_pred_mode_flag
            if not r4['flag'][b]:
                bw.u(3, r4['rem'][b])          # rem_intra4x4_pred_mode
        bw.ue(cmode)
        cbp = cbp_l | (cbp_c << 4)
        bw.ue(CBP_INTRA_CBP2CODE[cbp])         # coded_block_pattern me(v)
        if cbp:
            bw.se(0)                           # mb_qp_delta
        for b in range(16):
            bx, by = BLK_XY[b]
            r, c = mby * 4 + by // 4, mbx * 4 + bx // 4
            if (cbp_l >> (b >> 2)) & 1:
                nc = nc_of(tcY, r, c, c > 0, by > 0 or top_ok(mby))
                codes, tc = cavlc_block([r4['lev'][b][z] for z in ZIGZAG4x4], nc, 16)
                put_codes(bw, codes)
            else:
                tc = 0
            tcY[r][c] = tc
        _chroma_residual(bw, tcC, mby, mbx, cbp_c, c_dc, c_ac)
        return mi
    mb_type = 1 + lmode + 4 * cbp_c + (12 if cbp_l else 0)
    bw.ue(mb_type)
    bw.ue(cmode)
    bw.se(0)                                   # mb_qp_delta
    # luma DC: nC from block 0 neighbours
    nc = nc_of(tcY, mby * 4, mbx * 4, mbx > 0, top_ok(mby))
    codes, _ = cavlc_block([dc_lev[z] for z in ZIGZAG4x4], nc, 16)
    put_codes(bw, codes)
    for b in range(16):
        bx, by = BLK_XY[b]
        r, c = mby * 4 + by // 4, mbx * 4 + bx // 4
        if cbp_l:
            nc = nc_of(tcY, r, c, c > 0, by > 0 or top_ok(mby))
            codes, tc = cavlc_block([ac_lev[b][z] for z in ZIGZAG4x4[1:]], nc, 15)
            put_codes(bw, codes)
        else:
            tc = 0
        tcY[r][c] = tc
    _chroma_residual(bw, tcC, mby, mbx, cbp_c, c_dc, c_ac)
    return mi


def _chroma_residual(bw, tcC, mby, mbx, cbp_c, c_dc, c_ac):
    if cbp_c:
        for k in range(2):
            codes, _ = cavlc_block(c_dc[k], -1, 4)
            put_codes(bw, codes)
    for k in range(2):
        for b in range(4):
            r, c = mby * 2 + (b >> 1), mbx * 2 + (b & 1)
            if cbp_c == 2:
                nc = nc_of(tcC[k], r, c, c > 0, (b >> 1) > 0 or top_ok(mby))
                codes, tc = cavlc_block([c_ac[k][b][z] for z in ZIGZAG4x4[1:]], nc, 15)
                put_codes(bw, codes)
            else:
                tc = 0
            tcC[k][r][c] = tc


class RangeCheck:
    """H.264 requires intermediate decoder values to fit in 16-bit signed for
    8-bit video; we track it so we never emit a non-conforming stream silently."""
    def __init__(self):
        self.ok = True

    def chk(self, vals):
        for v in vals:
            if v < -32768 or v > 32767:
                self.ok = False


# ----------------------------------------------------------------------------
# sequence helpers
# ----------------------------------------------------------------------------
def encode_sequence(frames, qp):
    """frames: list of (Y, Cb420, Cr420). returns (bytes, [FrameResult])"""
    out = b''
    res = []
    for i, (Y, U, Vv) in enumerate(frames):
        r = encode_frame(Y, U, Vv, qp, idr_pic_id=i & 1)
        out += r.bytes
        res.append(r)
    return out, res
