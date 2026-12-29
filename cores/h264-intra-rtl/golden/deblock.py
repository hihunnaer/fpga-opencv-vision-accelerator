"""H.264 in-loop deblocking filter (ITU-T H.264 8.7) for this encoder's streams:
all macroblocks intra, frame pictures, one slice, filterOffsetA = filterOffsetB = 0,
disable_deblocking_filter_idc = 0, 4:2:0, 8-bit.

bS (8.7.2.1) for intra MBs: 4 on MB edges, 3 on internal 4x4 edges (never 0 here).
qP of an I_PCM macroblock is 0 (8.7.2.2); chroma uses QPc of each MB's qP.
Order (8.7): MBs in raster order; per MB: luma vertical edges left->right, then luma
horizontal edges top->bottom; chroma (Cb, Cr) the same. Every sample read is the value
after all previously applied filtering.

The alpha'/beta'/tC0 tables (Tables 8-16, 8-17) are typed from the standard; the FFmpeg
oracle checks them at every QP that can filter (indexA >= 16).
"""

ALPHA = [0] * 16 + [4, 4, 5, 6, 7, 8, 9, 10, 12, 13, 15, 17, 20, 22, 25, 28, 32, 36, 40, 45, 50, 56, 63,
                    71, 80, 90, 101, 113, 127, 144, 162, 182, 203, 226, 255, 255]
BETA = [0] * 16 + [2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13,
                   13, 14, 14, 15, 15, 16, 16, 17, 17, 18, 18]
# TC0[indexA] = (bS=1, bS=2, bS=3)
TC0 = [(0, 0, 0)] * 17 + [
    (0, 0, 1), (0, 0, 1), (0, 0, 1), (0, 0, 1), (0, 1, 1), (0, 1, 1), (1, 1, 1), (1, 1, 1), (1, 1, 1),
    (1, 1, 1), (1, 1, 2), (1, 1, 2), (1, 1, 2), (1, 1, 2), (1, 2, 3), (1, 2, 3), (2, 2, 3), (2, 2, 4),
    (2, 3, 4), (2, 3, 4), (3, 3, 5), (3, 4, 6), (3, 4, 6), (4, 5, 7), (4, 5, 8), (4, 6, 9), (5, 7, 10),
    (6, 8, 11), (6, 8, 13), (7, 10, 14), (8, 11, 16), (9, 12, 18), (10, 13, 20), (11, 15, 23), (13, 17, 25)]
assert len(ALPHA) == 52 and len(BETA) == 52 and len(TC0) == 52


def clip3(lo, hi, v):
    return lo if v < lo else (hi if v > hi else v)


def clip1(v):
    return clip3(0, 255, v)


def filter_line(p, q, bS, qpav, chroma):
    """p = [p0, p1, p2, p3], q = [q0, q1, q2, q3] (luma) or 2 samples each (chroma).
    returns (p', q') of the same length. Bit-exact 8.7.2.3 / 8.7.2.4."""
    idx = clip3(0, 51, qpav)
    alpha, beta = ALPHA[idx], BETA[idx]
    p0, p1, q0, q1 = p[0], p[1], q[0], q[1]
    if not (bS and abs(p0 - q0) < alpha and abs(p1 - p0) < beta and abs(q1 - q0) < beta):
        return list(p), list(q)
    pn, qn = list(p), list(q)
    if not chroma:
        p2, q2 = p[2], q[2]
        ap, aq = abs(p2 - p0), abs(q2 - q0)
    if bS < 4:
        tc0 = TC0[idx][bS - 1]
        if chroma:
            tc = tc0 + 1
        else:
            tc = tc0 + (1 if ap < beta else 0) + (1 if aq < beta else 0)
        delta = clip3(-tc, tc, (((q0 - p0) << 2) + (p1 - q1) + 4) >> 3)
        pn[0] = clip1(p0 + delta)
        qn[0] = clip1(q0 - delta)
        if not chroma:
            if ap < beta:
                pn[1] = p1 + clip3(-tc0, tc0, (p2 + ((p0 + q0 + 1) >> 1) - (p1 << 1)) >> 1)
            if aq < beta:
                qn[1] = q1 + clip3(-tc0, tc0, (q2 + ((p0 + q0 + 1) >> 1) - (q1 << 1)) >> 1)
    else:
        if chroma:
            pn[0] = (2 * p1 + p0 + q1 + 2) >> 2
            qn[0] = (2 * q1 + q0 + p1 + 2) >> 2
        else:
            p3, q3 = p[3], q[3]
            if ap < beta and abs(p0 - q0) < ((alpha >> 2) + 2):
                pn[0] = (p2 + 2 * p1 + 2 * p0 + 2 * q0 + q1 + 4) >> 3
                pn[1] = (p2 + p1 + p0 + q0 + 2) >> 2
                pn[2] = (2 * p3 + 3 * p2 + p1 + p0 + q0 + 4) >> 3
            else:
                pn[0] = (2 * p1 + p0 + q1 + 2) >> 2
            if aq < beta and abs(p0 - q0) < ((alpha >> 2) + 2):
                qn[0] = (p1 + 2 * p0 + 2 * q0 + 2 * q1 + q2 + 4) >> 3
                qn[1] = (p0 + q0 + q1 + q2 + 2) >> 2
                qn[2] = (2 * q3 + 3 * q2 + q1 + q0 + p0 + 4) >> 3
            else:
                qn[0] = (2 * q1 + q0 + p1 + 2) >> 2
    return pn, qn


def deblock_frame(Y, U, V, wm, hm, mb_qp, chroma_qp):
    """In-place deblocking. mb_qp[mby][mbx] = luma qP of the MB (0 for I_PCM).
    chroma_qp: function qp -> QPc."""
    planes = ((Y, 16, 4, False), (U, 8, 2, True), (V, 8, 2, True))
    for mby in range(hm):
        for mbx in range(wm):
            for P, n, ns, chroma in planes:
                x0, y0 = mbx * n, mby * n
                qq = mb_qp[mby][mbx]
                qcur = chroma_qp(qq) if chroma else qq
                # vertical edges (left -> right); chroma edges at 0 and 4 (n=8)
                for e in range(0, n, 4):
                    if e == 0 and mbx == 0:
                        continue
                    if e == 0:
                        qo = mb_qp[mby][mbx - 1]
                        qp_ = chroma_qp(qo) if chroma else qo
                        bS = 4
                    else:
                        qp_ = qcur
                        bS = 3
                    qpav = (qp_ + qcur + 1) >> 1
                    for r in range(n):
                        row = P[y0 + r]
                        x = x0 + e
                        p = [row[x - 1 - k] for k in range(ns)]
                        q = [row[x + k] for k in range(ns)]
                        pn, qn = filter_line(p, q, bS, qpav, chroma)
                        for k in range(ns):
                            row[x - 1 - k] = pn[k]
                            row[x + k] = qn[k]
                # horizontal edges (top -> bottom)
                for e in range(0, n, 4):
                    if e == 0 and mby == 0:
                        continue
                    if e == 0:
                        qo = mb_qp[mby - 1][mbx]
                        qp_ = chroma_qp(qo) if chroma else qo
                        bS = 4
                    else:
                        qp_ = qcur
                        bS = 3
                    qpav = (qp_ + qcur + 1) >> 1
                    y = y0 + e
                    for c in range(n):
                        x = x0 + c
                        p = [P[y - 1 - k][x] for k in range(ns)]
                        q = [P[y + k][x] for k in range(ns)]
                        pn, qn = filter_line(p, q, bS, qpav, chroma)
                        for k in range(ns):
                            P[y - 1 - k][x] = pn[k]
                            P[y + k][x] = qn[k]
