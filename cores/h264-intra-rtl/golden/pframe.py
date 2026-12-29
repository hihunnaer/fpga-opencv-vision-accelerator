"""P pictures (Stretch 6): P_L0_16x16 with integer-pel motion estimation, P_Skip, I_PCM fallback.

Stream: IDR (h264_golden.encode_frame: SPS + PPS + IDR) followed by P pictures that each reference
the previous decoded (deblocked) picture -- max_num_ref_frames = 1, sliding window, frame_num
counting modulo 16, pic_order_cnt_type 2 (output order = decoding order).

Per MB (all integers, the RTL mirrors it):
  * mvp: median prediction 8.4.1.3 (A left, B top, C top-right or D top-left; one-ref rule;
    B, C unavailable -> A), P_Skip mv 8.4.1.1;
  * ME: full search of integer mvs in [-R, R]^2 around (0, 0), cost = SAD16x16 +
    LAMBDA[qp] * (bits of se(mvd_x) + se(mvd_y)) with mvd in quarter samples; scan rows
    dy = -R..R, columns dx = -R..R, the first minimum wins;
  * prediction: luma integer copy with edge clamping; chroma mv = luma mv (1/8 units), so an odd
    integer luma mv gives a half-sample chroma position: bilinear 8.4.2.2.2;
  * residual: 4x4 core transform on all 16 coefficients (no luma DC transform for inter), chroma
    DC 2x2 + AC as intra; inter rounding f = 2^qbits / 6 (DC: 2f);
  * P_Skip if the chosen mv equals the P_Skip mv and every level is 0;
  * I_PCM (mb_type 30 in a P slice) if a level exceeds 2063.
Deblocking (8.7.2.1): bS 4/3 for intra (I_PCM) MBs, 2 if either 4x4 luma block has coefficients,
1 if the mvs differ by >= 4 quarter samples, else 0.
"""
import h264_golden
from h264_golden import (BitWriter, nal, fwd4x4, quant, dequant_ac, idct4x4, clip255, cavlc_block, put_codes,
                         nc_of, chroma_qp, ZIGZAG4x4, BLK_XY, MF, POS_CLASS, LEVEL_MAX, FrameResult,
                         _chroma_residual, V, encode_frame, top_ok, slice_starts)
from intra4x4 import LAMBDA
import deblock as dbk
import numpy as np

# me(v) for coded_block_pattern, Inter column of Table 9-4 (chroma_format_idc 1 / 2)
CBP_INTER_CODE2CBP = [0, 16, 1, 2, 4, 8, 32, 3, 5, 10, 12, 15, 47, 7, 11, 13, 14, 6, 9, 31, 35, 37, 42, 44,
                      33, 34, 36, 40, 39, 43, 45, 46, 17, 18, 20, 24, 19, 21, 26, 28, 23, 27, 29, 30, 22, 25,
                      38, 41]
CBP_INTER_CBP2CODE = [CBP_INTER_CODE2CBP.index(c) for c in range(48)]
SEARCH_R = 8
KEEP_PRED = False      # test hook: keep the MC predictions in mb_info


def se_bits(v):
    k = 2 * abs(v) - (1 if v > 0 else 0)
    return 2 * (k + 1).bit_length() - 1


def median(a, b, c):
    return max(min(a, b), min(max(a, b), c))


def quant_inter(w, qp):
    qbits = 15 + qp // 6
    f = (1 << qbits) // 6
    m = MF[qp % 6]
    return [quant(w[i], m[POS_CLASS[i]], qbits, f) for i in range(16)]


def p_slice_header(bw, qp, frame_num, deblock, cabac_init_idc=None, first_mb=0):
    bw.ue(first_mb)             # first_mb_in_slice
    bw.ue(5)                    # slice_type P (all slices of the picture are P)
    bw.ue(0)                    # pic_parameter_set_id
    bw.u(4, frame_num & 15)     # frame_num
    # pic_order_cnt_type 2 -> nothing
    bw.u(1, 0)                  # num_ref_idx_active_override_flag (PPS default: 1 reference)
    bw.u(1, 0)                  # ref_pic_list_modification_flag_l0
    bw.u(1, 0)                  # adaptive_ref_pic_marking_mode_flag (sliding window)
    if cabac_init_idc is not None:
        bw.ue(cabac_init_idc)   # cabac_init_idc (entropy_coding_mode_flag = 1)
    bw.se(qp - 26)              # slice_qp_delta
    if deblock:
        bw.ue(0); bw.se(0); bw.se(0)
    else:
        bw.ue(1)


class MvField:
    """per-MB motion info: ref (0 inter, -1 intra), mv in quarter samples."""
    def __init__(self, wm, hm):
        self.wm, self.hm = wm, hm
        self.ref = [[None] * wm for _ in range(hm)]       # None = not yet coded
        self.mv = [[(0, 0)] * wm for _ in range(hm)]
        self.row0 = 0          # first MB row of the current slice (rows above: other slice, unavailable)

    def get(self, x, y):
        """(available, refIdx, mv) of MB (x, y)."""
        if x < 0 or y < self.row0 or x >= self.wm or y >= self.hm or self.ref[y][x] is None:
            return False, -1, (0, 0)
        return True, self.ref[y][x], self.mv[y][x] if self.ref[y][x] == 0 else (0, 0)


def mv_pred(f, mbx, mby):
    aA, rA, mA = f.get(mbx - 1, mby)
    aB, rB, mB = f.get(mbx, mby - 1)
    aC, rC, mC = f.get(mbx + 1, mby - 1)
    if not aC:
        aC, rC, mC = f.get(mbx - 1, mby - 1)        # D replaces C
    if not aB and not aC and aA:
        rB, mB, rC, mC = rA, mA, rA, mA
    n = (rA == 0) + (rB == 0) + (rC == 0)
    if n == 1:
        return mA if rA == 0 else (mB if rB == 0 else mC)
    return (median(mA[0], mB[0], mC[0]), median(mA[1], mB[1], mC[1]))


def skip_mv(f, mbx, mby):
    aA, rA, mA = f.get(mbx - 1, mby)
    aB, rB, mB = f.get(mbx, mby - 1)
    if not aA or not aB or (rA == 0 and mA == (0, 0)) or (rB == 0 and mB == (0, 0)):
        return (0, 0)
    return mv_pred(f, mbx, mby)


def pred_luma(R, x0, y0, mvx, mvy, W, H):
    return [R[min(max(y0 + y + mvy, 0), H - 1)][min(max(x0 + x + mvx, 0), W - 1)] for y in range(16) for x in range(16)]


def pred_chroma(R, x0, y0, mvq, W, H):
    """8x8 chroma prediction, mvq = luma mv in quarter samples (= chroma 1/8 units)."""
    dx, fx = mvq[0] >> 3, mvq[0] & 7
    dy, fy = mvq[1] >> 3, mvq[1] & 7

    def s(x, y):
        return R[min(max(y, 0), H - 1)][min(max(x, 0), W - 1)]
    out = []
    for y in range(8):
        for x in range(8):
            xa, ya = x0 + x + dx, y0 + y + dy
            out.append(((8 - fx) * (8 - fy) * s(xa, ya) + fx * (8 - fy) * s(xa + 1, ya)
                        + (8 - fx) * fy * s(xa, ya + 1) + fx * fy * s(xa + 1, ya + 1) + 32) >> 6)
    return out


def encode_p_frame(Y, Cb, Cr, ref, qp, frame_num, deblock=True, search=SEARCH_R, cabac=False, cabac_init_idc=0,
                   slice_rows=0):
    """Y/Cb/Cr: padded source planes; ref = (Y, Cb, Cr) decoded (deblocked) previous picture.
    slice_rows: MB rows per slice (0 = one slice).
    returns FrameResult: .bytes = the P slice NAL(s), .Y/.Cb/.Cr decoder output, .mb_info."""
    h264_golden.SLICE_ROWS = slice_rows
    try:
        return _encode_p_frame(Y, Cb, Cr, ref, qp, frame_num, deblock, search, cabac, cabac_init_idc, slice_rows)
    finally:
        h264_golden.SLICE_ROWS = 0


def _encode_p_frame(Y, Cb, Cr, ref, qp, frame_num, deblock, search, cabac, cabac_init_idc, slice_rows):
    H, W = len(Y), len(Y[0])
    wm, hm = W // 16, H // 16
    RY0, RU0, RV0 = ref
    qpc = chroma_qp(qp)
    lam = LAMBDA[qp]
    RY = [[0] * W for _ in range(H)]
    RU = [[0] * (W // 2) for _ in range(H // 2)]
    RV = [[0] * (W // 2) for _ in range(H // 2)]
    tcY = [[0] * (wm * 4) for _ in range(hm * 4)]
    tcC = [[[0] * (wm * 2) for _ in range(hm * 2)] for _ in range(2)]
    fld = MvField(wm, hm)
    refp = np.pad(np.asarray(RY0, np.int64), search, mode='edge')     # edge clamping == pred_luma
    starts = slice_starts(hm, slice_rows)
    cavlc = b''
    bw = None
    skip_run = 0
    info = []
    for mby in range(hm):
        if mby in starts:                       # new slice: close the previous one
            if bw is not None:
                if skip_run:
                    bw.ue(skip_run)
                bw.trailing()
                cavlc += nal(2, 1, bw.tobytes())
            skip_run = 0
            bw = BitWriter()
            p_slice_header(bw, qp, frame_num, deblock, None, mby * wm)
            fld.row0 = mby
        for mbx in range(wm):
            x0, y0 = mbx * 16, mby * 16
            cx0, cy0 = x0 // 2, y0 // 2
            src = [Y[y0 + y][x0 + x] for y in range(16) for x in range(16)]
            srcC = [[P[cy0 + y][cx0 + x] for y in range(8) for x in range(8)] for P in (Cb, Cr)]
            mvp = mv_pred(fld, mbx, mby)
            # ---- integer full search (numpy for speed: same integers, same scan order, first minimum)
            srcn = np.asarray(src, np.int64).reshape(16, 16)
            best = None
            for dy in range(-search, search + 1):
                for dx in range(-search, search + 1):
                    blk = refp[y0 + dy + search:y0 + dy + search + 16, x0 + dx + search:x0 + dx + search + 16]
                    c = int(np.abs(srcn - blk).sum()) + lam * (se_bits(4 * dx - mvp[0]) + se_bits(4 * dy - mvp[1]))
                    if best is None or c < best[0]:
                        best = (c, dx, dy)
            _, dx, dy = best
            lp = pred_luma(RY0, x0, y0, dx, dy, W, H)
            mv = (4 * dx, 4 * dy)
            cp = [pred_chroma(P, cx0, cy0, mv, W // 2, H // 2) for P in (RU0, RV0)]
            # ---- residual
            lev = []
            for b in range(16):
                bx, by = BLK_XY[b]
                res = [src[(by + y) * 16 + bx + x] - lp[(by + y) * 16 + bx + x] for y in range(4) for x in range(4)]
                lev.append(quant_inter(fwd4x4(res), qp))
            qbc = 15 + qpc // 6
            fc = (1 << qbc) // 6
            c_dc, c_ac = [], []
            for k in range(2):
                ws = []
                for b in range(4):
                    bx, by = (b & 1) * 4, (b >> 1) * 4
                    res = [srcC[k][(by + y) * 8 + bx + x] - cp[k][(by + y) * 8 + bx + x] for y in range(4) for x in range(4)]
                    ws.append(fwd4x4(res))
                d0, d1, d2, d3 = ws[0][0], ws[1][0], ws[2][0], ws[3][0]
                hdc = [d0 + d1 + d2 + d3, d0 - d1 + d2 - d3, d0 + d1 - d2 - d3, d0 - d1 - d2 + d3]
                c_dc.append([quant(v, MF[qpc % 6][0], qbc + 1, 2 * fc) for v in hdc])
                m = MF[qpc % 6]
                c_ac.append([[0 if i == 0 else quant(ws[b][i], m[POS_CLASS[i]], qbc, fc) for i in range(16)]
                             for b in range(4)])
            cbp_l = sum(1 << i for i in range(4) if any(any(lev[b]) for b in range(4 * i, 4 * i + 4)))
            any_cac = any(any(a) for k in range(2) for a in c_ac[k])
            any_cdc = any(any(d) for d in c_dc)
            cbp_c = 2 if any_cac else (1 if any_cdc else 0)
            allv = [v for lv in lev for v in lv] + [v for k in range(2) for v in c_dc[k]] + \
                [v for k in range(2) for a in c_ac[k] for v in a]
            pcm = max(abs(v) for v in allv) > LEVEL_MAX
            skip = (not pcm) and mv == skip_mv(fld, mbx, mby) and cbp_l == 0 and cbp_c == 0
            mi = {'mbx': mbx, 'mby': mby, 'mv': mv, 'pcm': pcm, 'skip': skip, 'cbp_l': cbp_l, 'cbp_c': cbp_c,
                  'nz4': [0] * 16, 'mvp': mvp, 'skip_mv': skip_mv(fld, mbx, mby)}
            if KEEP_PRED:
                mi['lp'], mi['cp'] = lp, cp
            if pcm:
                mi['syn'] = {'t': 'PCM', 'pcm': list(src) + list(srcC[0]) + list(srcC[1])}
            elif skip:
                mi['syn'] = {'t': 'SKIP'}
            else:
                mi['syn'] = {'t': 'P16', 'mvd': (mv[0] - mvp[0], mv[1] - mvp[1]), 'cbp_l': cbp_l, 'cbp_c': cbp_c,
                             'l4': [[lev[b][z] for z in ZIGZAG4x4] for b in range(16)],
                             'cdc': [list(c_dc[k]) for k in range(2)],
                             'cac': [[[c_ac[k][b][z] for z in ZIGZAG4x4[1:]] for b in range(4)] for k in range(2)]}
            if pcm:
                bw.ue(skip_run); skip_run = 0
                bw.ue(30)                       # I_PCM in a P slice (5 + 25)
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
                fld.ref[mby][mbx] = -1
                fld.mv[mby][mbx] = (0, 0)
                info.append(mi)
                continue
            fld.ref[mby][mbx] = 0
            fld.mv[mby][mbx] = mv
            # ---- reconstruction (decoder-exact)
            for b in range(16):
                bx, by = BLK_XY[b]
                r, _ = idct4x4(dequant_ac(lev[b], qp)) if not skip else ([0] * 16, None)
                for y in range(4):
                    for x in range(4):
                        RY[y0 + by + y][x0 + bx + x] = clip255(lp[(by + y) * 16 + bx + x] + r[4 * y + x])
            for k, R in enumerate((RU, RV)):
                c = c_dc[k]
                fc2 = [c[0] + c[1] + c[2] + c[3], c[0] - c[1] + c[2] - c[3], c[0] + c[1] - c[2] - c[3], c[0] - c[1] - c[2] + c[3]]
                dcC = [((v * 16 * V[qpc % 6][0]) << (qpc // 6)) >> 5 for v in fc2]
                for b in range(4):
                    bx, by = (b & 1) * 4, (b >> 1) * 4
                    d = dequant_ac(c_ac[k][b], qpc)
                    d[0] = dcC[b]
                    r, _ = idct4x4(d)
                    for y in range(4):
                        for x in range(4):
                            R[cy0 + by + y][cx0 + bx + x] = clip255(cp[k][(by + y) * 8 + bx + x] + r[4 * y + x])
            if skip:
                skip_run += 1
                for r in range(4):
                    for c in range(4):
                        tcY[mby * 4 + r][mbx * 4 + c] = 0
                for k in range(2):
                    for r in range(2):
                        for c in range(2):
                            tcC[k][mby * 2 + r][mbx * 2 + c] = 0
                info.append(mi)
                continue
            # ---- P_L0_16x16 syntax
            bw.ue(skip_run); skip_run = 0
            bw.ue(0)                            # mb_type P_L0_16x16 (ref_idx absent: one reference)
            bw.se(mv[0] - mvp[0]); bw.se(mv[1] - mvp[1])
            cbp = cbp_l | (cbp_c << 4)
            bw.ue(CBP_INTER_CBP2CODE[cbp])
            if cbp:
                bw.se(0)                        # mb_qp_delta
            for b in range(16):
                bx, by = BLK_XY[b]
                r, c = mby * 4 + by // 4, mbx * 4 + bx // 4
                if (cbp_l >> (b >> 2)) & 1:
                    nc = nc_of(tcY, r, c, c > 0, by > 0 or top_ok(mby))
                    codes, tc = cavlc_block([lev[b][z] for z in ZIGZAG4x4], nc, 16)
                    put_codes(bw, codes)
                else:
                    tc = 0
                tcY[r][c] = tc
                mi['nz4'][(by // 4) * 4 + bx // 4] = tc
            _chroma_residual(bw, tcC, mby, mbx, cbp_c, c_dc, c_ac)
            info.append(mi)
    if skip_run:
        bw.ue(skip_run)
    bw.trailing()
    cavlc += nal(2, 1, bw.tobytes())
    out = FrameResult()
    if cabac:
        import cabac as cb
        out.bytes_cavlc = cavlc
        rbsps, scs = [], []
        for si, row0 in enumerate(starts):
            row1 = starts[si + 1] if si + 1 < len(starts) else hm
            bw = BitWriter()
            p_slice_header(bw, qp, frame_num, deblock, cabac_init_idc, row0 * wm)
            scs.append(cb.slice_data(bw, [mi['syn'] for mi in info[row0 * wm:row1 * wm]], wm, hm, qp, False,
                                     cabac_init_idc, row0 * wm))
            rbsps.append(bw.tobytes())
        out.bytes, out.cabac_zero_words = cb.vcl_nals(2, 1, rbsps, sum(s.e.bins for s in scs), wm * hm)
        out.cabac, out.cabac_slices = scs[0], scs
    else:
        out.bytes = cavlc
    out.Yu, out.Cbu, out.Cru = RY, RU, RV
    out.mb_info = info
    if deblock:
        DY, DU, DV = [row[:] for row in RY], [row[:] for row in RU], [row[:] for row in RV]
        mbq = [[0 if info[my * wm + mx]['pcm'] else qp for mx in range(wm)] for my in range(hm)]
        deblock_frame_p(DY, DU, DV, wm, hm, mbq, info)
        out.Y, out.Cb, out.Cr = DY, DU, DV
    else:
        out.Y, out.Cb, out.Cr = RY, RU, RV
    return out


def bs_p(info, wm, mbx, mby, vertical, e, blk):
    """bS of the luma edge e (0, 4, 8, 12) of MB (mbx, mby), segment blk (0..3)."""
    q = info[mby * wm + mbx]
    if vertical:
        p = info[mby * wm + mbx - 1] if e == 0 else q
        qb, pb = blk * 4 + e // 4, blk * 4 + ((e // 4 - 1) % 4)
    else:
        p = info[(mby - 1) * wm + mbx] if e == 0 else q
        qb, pb = (e // 4) * 4 + blk, ((e // 4 - 1) % 4) * 4 + blk
    if p['pcm'] or q['pcm']:
        return 4 if e == 0 else 3
    if q['nz4'][qb] or p['nz4'][pb]:
        return 2
    if abs(p['mv'][0] - q['mv'][0]) >= 4 or abs(p['mv'][1] - q['mv'][1]) >= 4:
        return 1
    return 0


def deblock_frame_p(Y, U, V_, wm, hm, mb_qp, info):
    planes = ((Y, 16, 4, False), (U, 8, 2, True), (V_, 8, 2, True))
    for mby in range(hm):
        for mbx in range(wm):
            for P, n, ns, chroma in planes:
                x0, y0 = mbx * n, mby * n
                qq = mb_qp[mby][mbx]
                qcur = chroma_qp(qq) if chroma else qq
                for vertical in (True, False):
                    for e in range(0, n, 4):
                        if e == 0 and (mbx == 0 if vertical else mby == 0):
                            continue
                        if e == 0:
                            qo = mb_qp[mby][mbx - 1] if vertical else mb_qp[mby - 1][mbx]
                            qp_ = chroma_qp(qo) if chroma else qo
                        else:
                            qp_ = qcur
                        qpav = (qp_ + qcur + 1) >> 1
                        el = 2 * e if chroma else e
                        for r in range(n):
                            bS = bs_p(info, wm, mbx, mby, vertical, el, (2 * r) // 4 if chroma else r // 4)
                            if bS == 0:
                                continue
                            if vertical:
                                row = P[y0 + r]
                                x = x0 + e
                                pv = [row[x - 1 - k] for k in range(ns)]
                                qv = [row[x + k] for k in range(ns)]
                                pn, qn = dbk.filter_line(pv, qv, bS, qpav, chroma)
                                for k in range(ns):
                                    row[x - 1 - k] = pn[k]
                                    row[x + k] = qn[k]
                            else:
                                y, x = y0 + e, x0 + r
                                pv = [P[y - 1 - k][x] for k in range(ns)]
                                qv = [P[y + k][x] for k in range(ns)]
                                pn, qn = dbk.filter_line(pv, qv, bS, qpav, chroma)
                                for k in range(ns):
                                    P[y - 1 - k][x] = pn[k]
                                    P[y + k][x] = qn[k]


def encode_gop(frames, qp, gop=8, deblock=True, search=SEARCH_R, crop=None, cabac=False, cabac_init_idc=0, i4=False,
               slice_rows=0):
    """frames: list of padded (Y, Cb, Cr). IDR every `gop` pictures, P otherwise.
    returns list of FrameResult (bytes of IDR results include SPS/PPS)."""
    out = []
    ref = None
    for k, (Y, U, V_) in enumerate(frames):
        if k % gop == 0:
            r = encode_frame(Y, U, V_, qp, idr_pic_id=(k // gop) & 1, deblock=deblock, crop=crop, cabac=cabac, i4=i4,
                             slice_rows=slice_rows)
        else:
            r = encode_p_frame(Y, U, V_, ref, qp, k % gop, deblock, search, cabac, cabac_init_idc, slice_rows)
        ref = (r.Y, r.Cb, r.Cr)
        out.append(r)
    return out
