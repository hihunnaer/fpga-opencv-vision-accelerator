"""Intra 4x4 luma prediction (H.264 8.3.1) + the encoder's I4 path for one MB.

Modes: 0 V, 1 H, 2 DC, 3 Diagonal_Down_Left, 4 Diagonal_Down_Right, 5 Vertical_Right,
       6 Horizontal_Down, 7 Vertical_Left, 8 Horizontal_Up.
Mode decision per 4x4 block (in luma4x4BlkIdx order, each block predicted from the already
reconstructed samples): cost = SAD + LAMBDA[qp] * mode_bits (1 if the mode equals the
predicted mode, else 4); ties -> lowest mode number.
MB decision I16 vs I4: I4 if sum of block costs < SAD16 + LAMBDA[qp] * I4_MB_PENALTY.
Everything integer; the RTL mirrors it.
"""
from h264_golden import (BLK_XY, fwd4x4, quant_ac_block, dequant_ac, idct4x4, clip255, top_ok)

# SAD-domain lambda ~ 2^((qp-12)/6) (x264's lambda table), integer
LAMBDA = [max(1, int(round(2 ** ((q - 12) / 6.0)))) for q in range(52)]
I4_MB_PENALTY = 6          # extra header bits of I_NxN over I16x16 (roughly), times lambda

# me(v) mapping for coded_block_pattern, Intra_4x4 column of Table 9-4 (chroma_format_idc 1/2)
CBP_INTRA_CODE2CBP = [47, 31, 15, 0, 23, 27, 29, 30, 7, 11, 13, 14, 39, 43, 45, 46, 16, 3, 5, 10,
                      12, 19, 21, 26, 28, 35, 37, 42, 44, 1, 2, 4, 8, 17, 18, 20, 24, 6, 9, 22,
                      25, 32, 33, 34, 36, 40, 38, 41]
CBP_INTRA_CBP2CODE = [CBP_INTRA_CODE2CBP.index(c) for c in range(48)]

BLK_OF_XY = {(BLK_XY[b][0] // 4, BLK_XY[b][1] // 4): b for b in range(16)}


def pred4x4(mode, T, L, Q, at, al, aq):
    """T: 8 top samples (T[4..7] already substituted if top-right unavailable),
    L: 4 left samples, Q: top-left. at/al/aq: availability. returns 16 samples (raster)
    or None if the mode is not available."""
    need_t = mode in (0, 3, 7) or mode in (4, 5, 6)
    need_l = mode in (1, 8) or mode in (4, 5, 6)
    need_q = mode in (4, 5, 6)
    if (need_t and not at) or (need_l and not al) or (need_q and not aq):
        return None

    def P(x, y):
        if y == -1:
            return Q if x == -1 else T[x]
        return L[y]
    out = [0] * 16
    for y in range(4):
        for x in range(4):
            if mode == 0:
                v = T[x]
            elif mode == 1:
                v = L[y]
            elif mode == 2:
                if at and al:
                    v = (sum(T[:4]) + sum(L) + 4) >> 3
                elif al:
                    v = (sum(L) + 2) >> 2
                elif at:
                    v = (sum(T[:4]) + 2) >> 2
                else:
                    v = 128
            elif mode == 3:
                if x == 3 and y == 3:
                    v = (T[6] + 3 * T[7] + 2) >> 2
                else:
                    v = (T[x + y] + 2 * T[x + y + 1] + T[x + y + 2] + 2) >> 2
            elif mode == 4:
                if x > y:
                    v = (P(x - y - 2, -1) + 2 * P(x - y - 1, -1) + P(x - y, -1) + 2) >> 2
                elif x < y:
                    v = (P(-1, y - x - 2) + 2 * P(-1, y - x - 1) + P(-1, y - x) + 2) >> 2
                else:
                    v = (P(0, -1) + 2 * P(-1, -1) + P(-1, 0) + 2) >> 2
            elif mode == 5:
                z = 2 * x - y
                if z >= 0 and z % 2 == 0:
                    v = (P(x - (y >> 1) - 1, -1) + P(x - (y >> 1), -1) + 1) >> 1
                elif z >= 0:
                    v = (P(x - (y >> 1) - 2, -1) + 2 * P(x - (y >> 1) - 1, -1) + P(x - (y >> 1), -1) + 2) >> 2
                elif z == -1:
                    v = (P(-1, 0) + 2 * P(-1, -1) + P(0, -1) + 2) >> 2
                else:
                    v = (P(-1, y - 1) + 2 * P(-1, y - 2) + P(-1, y - 3) + 2) >> 2
            elif mode == 6:
                z = 2 * y - x
                if z >= 0 and z % 2 == 0:
                    v = (P(-1, y - (x >> 1) - 1) + P(-1, y - (x >> 1)) + 1) >> 1
                elif z >= 0:
                    v = (P(-1, y - (x >> 1) - 2) + 2 * P(-1, y - (x >> 1) - 1) + P(-1, y - (x >> 1)) + 2) >> 2
                elif z == -1:
                    v = (P(-1, 0) + 2 * P(-1, -1) + P(0, -1) + 2) >> 2
                else:
                    v = (P(x - 1, -1) + 2 * P(x - 2, -1) + P(x - 3, -1) + 2) >> 2
            elif mode == 7:
                if y % 2 == 0:
                    v = (P(x + (y >> 1), -1) + P(x + (y >> 1) + 1, -1) + 1) >> 1
                else:
                    v = (P(x + (y >> 1), -1) + 2 * P(x + (y >> 1) + 1, -1) + P(x + (y >> 1) + 2, -1) + 2) >> 2
            else:  # 8 horizontal up
                z = x + 2 * y
                if z < 5 and z % 2 == 0:
                    v = (P(-1, y + (x >> 1)) + P(-1, y + (x >> 1) + 1) + 1) >> 1
                elif z < 5:
                    v = (P(-1, y + (x >> 1)) + 2 * P(-1, y + (x >> 1) + 1) + P(-1, y + (x >> 1) + 2) + 2) >> 2
                elif z == 5:
                    v = (P(-1, 2) + 3 * P(-1, 3) + 2) >> 2
                else:
                    v = P(-1, 3)
            out[4 * y + x] = v
    return out


def i4_path(src, RY, mbx, mby, wm, qp, m4):
    """Encode the MB's luma with Intra4x4 on local copies.
    src: 256 source samples (raster). RY: frame recon (read for neighbours outside the MB).
    m4: frame array of 4x4 intra modes (2 for non-I4 / not-yet-coded MBs), [row][col].
    returns dict(cost, modes[16], prev_flag[16], rem[16], lev[16][16] raster, rec[256], big)."""
    x0, y0 = mbx * 16, mby * 16
    rec = [None] * 256                     # local reconstruction of this MB
    lam = LAMBDA[qp]
    res = {'modes': [0] * 16, 'flag': [0] * 16, 'rem': [0] * 16, 'lev': [None] * 16, 'cost': 0}
    lmodes = {}                            # modes of this MB's blocks (by 4x4 grid position)

    def sample(x, y):                      # x, y relative to the MB; inside -> local recon
        if 0 <= x < 16 and 0 <= y < 16:
            return rec[y * 16 + x]
        return RY[y0 + y][x0 + x]

    for b in range(16):
        bx, by = BLK_XY[b]
        gx, gy = bx // 4, by // 4
        at = by > 0 or top_ok(mby)
        al = bx > 0 or mbx > 0
        aq = at and al
        # top-right availability (block containing (bx+4, by-1))
        if by == 0:
            atr = top_ok(mby) and (bx < 12 or mbx < wm - 1)
        elif bx == 12:
            atr = False
        else:
            atr = BLK_OF_XY[(gx + 1, gy - 1)] < b
        T = [sample(bx + i, by - 1) for i in range(4)] if at else [0] * 4
        if at:
            T += [sample(bx + 4 + i, by - 1) for i in range(4)] if atr else [T[3]] * 4
        else:
            T += [0] * 4
        L = [sample(bx - 1, by + i) for i in range(4)] if al else [0] * 4
        Q = sample(bx - 1, by - 1) if aq else 0
        # predicted mode (8.3.1.1)
        if not (at and al):
            pm = 2
        else:
            ma = lmodes[(gx - 1, gy)] if gx > 0 else m4[mby * 4 + gy][mbx * 4 - 1]
            mb_ = lmodes[(gx, gy - 1)] if gy > 0 else m4[mby * 4 - 1][mbx * 4 + gx]
            pm = min(ma, mb_)
        blk_src = [src[(by + y) * 16 + bx + x] for y in range(4) for x in range(4)]
        best = None
        for m in range(9):
            p = pred4x4(m, T, L, Q, at, al, aq)
            if p is None:
                continue
            c = sum(abs(a - q) for a, q in zip(blk_src, p)) + lam * (1 if m == pm else 4)
            if best is None or c < best[0]:
                best = (c, m, p)
        c, m, p = best
        res['cost'] += c
        res['modes'][b] = m
        lmodes[(gx, gy)] = m
        res['flag'][b] = 1 if m == pm else 0
        res['rem'][b] = m if m < pm else m - 1
        resid = [s - q for s, q in zip(blk_src, p)]
        lev = quant_ac_block(fwd4x4(resid), qp, 0)
        res['lev'][b] = lev
        r, _ = idct4x4(dequant_ac(lev, qp))
        for y in range(4):
            for x in range(4):
                rec[(by + y) * 16 + bx + x] = clip255(p[4 * y + x] + r[4 * y + x])
    res['rec'] = rec
    res['big'] = max(abs(v) for lv in res['lev'] for v in lv)
    return res
