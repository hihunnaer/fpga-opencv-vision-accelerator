"""CABAC entropy coding (Main profile, frame pictures, 4:2:0, no 8x8 transform) for the golden model.

The MB decisions / reconstruction are made by h264_golden.encode_mb and pframe.encode_p_frame, which
record every syntax element in mb_info[i]['syn']; this module only turns those into slice data, so the
CAVLC and the CABAC stream of the same picture decode to identical samples by construction.

syn kinds (coefficients already in scan order):
  {'t': 'I16', 'lmode', 'cmode', 'cbp_l' (0 / 15), 'cbp_c', 'dc' [16], 'ac' [16][15], 'cdc' [2][4], 'cac' [2][4][15]}
  {'t': 'I4',  'flag' [16], 'rem' [16], 'cmode', 'cbp_l', 'cbp_c', 'l4' [16][16], 'cdc', 'cac'}
  {'t': 'PCM', 'pcm' [384]}
  {'t': 'SKIP'}
  {'t': 'P16', 'mvd' (x, y), 'cbp_l', 'cbp_c', 'l4' [16][16], 'cdc', 'cac'}
luma 4x4 blocks are indexed by luma4x4BlkIdx (h264_golden.BLK_XY).

References: 9.3.1.1 (context init), 9.3.2 (binarization), 9.3.3.1 (ctxIdxInc), 9.3.4.2-9.3.4.6 (encoder).
"""
from cabac_tables import INIT_I, INIT_PB, RANGE_LPS, TRANS_LPS, TRANS_MPS, NCTX

BLK_G = [((((b >> 2) & 1) * 2 + (b & 1)), (((b >> 3) & 1) * 2 + ((b >> 1) & 1))) for b in range(16)]  # (gx, gy)
G2BLK = {g: b for b, g in enumerate(BLK_G)}
RAW_MB_BITS = 256 * 8 + 2 * 64 * 8       # 4:2:0, 8 bit (7.4.2.? RawMbBits)

# ctxIdxOffsets (frame coded blocks)
CBF_BASE, SIG_BASE, LAST_BASE, ABS_BASE = 85, 105, 166, 227
CBF_CAT = [0, 4, 8, 12, 16]
SIG_CAT = [0, 15, 29, 44, 47]
ABS_CAT = [0, 10, 20, 30, 39]


def clip3(a, b, x):
    return a if x < a else (b if x > b else x)


class Contexts:
    def __init__(self, slice_qp, is_i, idc):
        tab = INIT_I if is_i else INIT_PB[idc]
        qp = clip3(0, 51, slice_qp)
        self.state = [0] * NCTX
        self.mps = [0] * NCTX
        for c in range(NCTX):
            m, n = tab[c]
            pre = clip3(1, 126, ((m * qp) >> 4) + n)
            if pre <= 63:
                self.state[c], self.mps[c] = 63 - pre, 0
            else:
                self.state[c], self.mps[c] = pre - 64, 1
        # ctxIdx 276 (end_of_slice_flag / terminate) is not a regular context
        self.state[276], self.mps[276] = 63, 0


class CabacEncoder:
    """9.3.4.2 arithmetic encoder. Output bits are appended to `bits` (list of 0/1).
    Statistics: bins (every decision / bypass / terminate call), ctx_use[ctxIdx] = [MPS, LPS]."""

    def __init__(self, ctx, bits):
        self.ctx, self.bits = ctx, bits
        self.bins = 0
        self.ctx_use = [[0, 0] for _ in range(NCTX)]
        self.max_outstanding = 0
        self.init_engine()

    def init_engine(self):                  # 9.3.4.1
        self.low, self.range, self.first, self.outstanding = 0, 510, True, 0

    def put_bit(self, b):                   # 9.3.4.2 PutBit
        if self.first:
            self.first = False
        else:
            self.bits.append(b)
        while self.outstanding > 0:
            self.bits.append(1 - b)
            self.outstanding -= 1

    def renorm(self):                       # RenormE
        while self.range < 256:
            if self.low < 256:
                self.put_bit(0)
            elif self.low >= 512:
                self.low -= 512
                self.put_bit(1)
            else:
                self.low -= 256
                self.outstanding += 1
                self.max_outstanding = max(self.max_outstanding, self.outstanding)
            self.range <<= 1
            self.low <<= 1

    def decision(self, c, b):               # EncodeDecision
        self.bins += 1
        st, mps = self.ctx.state[c], self.ctx.mps[c]
        r_lps = RANGE_LPS[st][(self.range >> 6) & 3]
        self.range -= r_lps
        if b != mps:
            self.ctx_use[c][1] += 1
            self.low += self.range
            self.range = r_lps
            if st == 0:
                self.ctx.mps[c] = 1 - mps
            self.ctx.state[c] = TRANS_LPS[st]
        else:
            self.ctx_use[c][0] += 1
            self.ctx.state[c] = TRANS_MPS[st]
        self.renorm()

    def bypass(self, b):                    # EncodeBypass
        self.bins += 1
        self.low <<= 1
        if b:
            self.low += self.range
        if self.low >= 1024:
            self.put_bit(1)
            self.low -= 1024
        elif self.low < 512:
            self.put_bit(0)
        else:
            self.low -= 512
            self.outstanding += 1
            self.max_outstanding = max(self.max_outstanding, self.outstanding)

    def terminate(self, b):                 # EncodeTerminate (+ EncodeFlush when b == 1)
        self.bins += 1
        self.ctx_use[276][b] += 1
        self.range -= 2
        if b:
            self.low += self.range
            self.flush()
        else:
            self.renorm()

    def flush(self):                        # EncodeFlush
        self.range = 2
        self.renorm()
        self.put_bit((self.low >> 9) & 1)
        v = ((self.low >> 7) & 3) | 1
        self.bits.append(v >> 1)
        self.bits.append(v & 1)


# ---------------------------------------------------------------------------------------------- slice
class SliceCoder:
    def __init__(self, bits, wm, hm, slice_qp, is_i, idc=0):
        self.wm, self.hm, self.is_i = wm, hm, is_i
        self.e = CabacEncoder(Contexts(slice_qp, is_i, idc), bits)
        self.bits = bits
        self.mb = {}                # (mbx, mby) -> per-MB neighbour state

    # ---------------------------------------------------------------- neighbour helpers
    def nb(self, mbx, mby, dx, dy):
        x, y = mbx + dx, mby + dy
        if x < 0 or y < 0 or x >= self.wm or y >= self.hm:
            return None
        return self.mb.get((x, y))

    def luma4_nb(self, mbx, mby, gx, gy, dx, dy):
        """(state of the MB holding the neighbouring 4x4 block, its blkIdx) or (None, None)."""
        x, y = gx + dx, gy + dy
        m = self.cur
        mx, my = mbx, mby
        if x < 0:
            m, x = self.nb(mbx, mby, -1, 0), 3
        elif y < 0:
            m, y = self.nb(mbx, mby, 0, -1), 3
        if m is None:
            return None, None
        return m, G2BLK[(x, y)]

    def chroma4_nb(self, mbx, mby, b, dx, dy):
        x, y = (b & 1) + dx, (b >> 1) + dy
        m = self.cur
        if x < 0:
            m, x = self.nb(mbx, mby, -1, 0), 1
        elif y < 0:
            m, y = self.nb(mbx, mby, 0, -1), 1
        if m is None:
            return None, None
        return m, y * 2 + x

    # ---------------------------------------------------------------- syntax elements
    def mb_skip_flag(self, mbx, mby, v):
        inc = 0
        for d in ((-1, 0), (0, -1)):
            n = self.nb(mbx, mby, *d)
            inc += 0 if (n is None or n['t'] == 'SKIP') else 1
        self.e.decision(11 + inc, v)

    def mb_type_i(self, mbx, mby, s, prefix_p):
        """I mb_type; in a P slice with the prefix '1' (ctx 14) and the suffix offset 17."""
        e = self.e
        if prefix_p:
            e.decision(14, 1)
            off, i0 = 17, 0
        else:
            off = 3
            i0 = 0
            for d in ((-1, 0), (0, -1)):
                n = self.nb(mbx, mby, *d)
                i0 += 0 if (n is None or n['t'] == 'I4') else 1
        if s['t'] == 'I4':
            e.decision(off + i0, 0)
            return
        e.decision(off + i0, 1)
        if s['t'] == 'PCM':
            e.terminate(1)
            return
        e.terminate(0)
        # I16: b2 cbp luma, b3 cbp chroma != 0, [b4 cbp chroma == 2], 2 bits pred mode
        b3 = 1 if s['cbp_c'] else 0
        if prefix_p:
            e.decision(off + 1, 1 if s['cbp_l'] else 0)
            e.decision(off + 2, b3)
            if b3:
                e.decision(off + 2, 1 if s['cbp_c'] == 2 else 0)
            e.decision(off + 3, s['lmode'] >> 1)
            e.decision(off + 3, s['lmode'] & 1)
        else:
            e.decision(off + 3, 1 if s['cbp_l'] else 0)
            e.decision(off + 4, b3)
            if b3:
                e.decision(off + 5, 1 if s['cbp_c'] == 2 else 0)
                e.decision(off + 6, s['lmode'] >> 1)
                e.decision(off + 7, s['lmode'] & 1)
            else:
                e.decision(off + 6, s['lmode'] >> 1)
                e.decision(off + 7, s['lmode'] & 1)

    def mb_type_p16(self):
        self.e.decision(14, 0)
        self.e.decision(15, 0)
        self.e.decision(16, 0)              # bin 2, b1 != 1 -> ctxIdxInc 2

    def intra_chroma_pred_mode(self, mbx, mby, v):
        inc = 0
        for d in ((-1, 0), (0, -1)):
            n = self.nb(mbx, mby, *d)
            inc += 1 if (n is not None and n['t'] in ('I16', 'I4') and n['cmode'] != 0) else 0
        e = self.e
        e.decision(64 + inc, 1 if v > 0 else 0)
        if v > 0:
            e.decision(67, 1 if v > 1 else 0)
            if v > 1:
                e.decision(67, 1 if v > 2 else 0)

    def coded_block_pattern(self, mbx, mby, cbp_l, cbp_c):
        e = self.e

        def lbit(n, b8):        # condTermFlagN of the luma prefix
            if n is None or n['t'] == 'PCM':
                return 0
            if n['t'] == 'SKIP':
                return 1
            return 0 if (n['cbp_l'] >> b8) & 1 else 1
        A = self.nb(mbx, mby, -1, 0)
        B = self.nb(mbx, mby, 0, -1)
        for b8 in range(4):
            if b8 == 0:
                a, b = lbit(A, 1), lbit(B, 2)
            elif b8 == 1:
                a, b = 0 if (cbp_l & 1) else 1, lbit(B, 3)
            elif b8 == 2:
                a, b = lbit(A, 3), 0 if (cbp_l & 1) else 1
            else:
                a, b = 0 if (cbp_l & 4) else 1, 0 if (cbp_l & 2) else 1
            e.decision(73 + a + 2 * b, (cbp_l >> b8) & 1)

        def cterm(n, bin_):
            if n is None:
                return 0
            if n['t'] == 'PCM':
                return 1
            if n['t'] == 'SKIP':
                return 0
            return 1 if (n['cbp_c'] != 0 if bin_ == 0 else n['cbp_c'] == 2) else 0
        e.decision(77 + cterm(A, 0) + 2 * cterm(B, 0), 1 if cbp_c else 0)
        if cbp_c:
            e.decision(77 + 4 + cterm(A, 1) + 2 * cterm(B, 1), 1 if cbp_c == 2 else 0)

    def mb_qp_delta(self):
        self.e.decision(60, 0)              # always 0; previous MB's mb_qp_delta is 0 -> ctxIdxInc 0

    def mvd(self, mbx, mby, comp, v):
        e = self.e
        base = 40 if comp == 0 else 47
        s = 0
        for d in ((-1, 0), (0, -1)):
            n = self.nb(mbx, mby, *d)
            if n is not None and n['t'] == 'P16':
                s += abs(n['mvd'][comp])
        inc = 0 if s < 3 else (2 if s > 32 else 1)
        a = abs(v)
        pre = min(a, 9)
        for i in range(pre):
            e.decision(base + (inc if i == 0 else min(3 + i - 1, 6)), 1)
        if a < 9:
            e.decision(base + (inc if pre == 0 else min(3 + pre - 1, 6)), 0)
        else:
            self.eg_bypass(a - 9, 3)
        if a:
            e.bypass(1 if v < 0 else 0)

    def eg_bypass(self, v, k):
        e = self.e
        while v >= (1 << k):
            e.bypass(1)
            v -= 1 << k
            k += 1
        e.bypass(0)
        while k > 0:
            k -= 1
            e.bypass((v >> k) & 1)

    def residual_block(self, coeffs, cat, cbf_inc):
        """coded_block_flag + significance map + levels; returns coded_block_flag."""
        e = self.e
        nz = [i for i, v in enumerate(coeffs) if v]
        cbf = 1 if nz else 0
        e.decision(CBF_BASE + CBF_CAT[cat] + cbf_inc, cbf)
        if not cbf:
            return 0
        n = len(coeffs)
        last = nz[-1]
        for i in range(n - 1):
            inc = min(i, 2) if cat == 3 else i
            sig = 1 if coeffs[i] else 0
            e.decision(SIG_BASE + SIG_CAT[cat] + inc, sig)
            if sig:
                e.decision(LAST_BASE + SIG_CAT[cat] + inc, 1 if i == last else 0)
                if i == last:
                    break
        gt1 = eq1 = 0
        for i in reversed(nz):
            v = coeffs[i]
            a = abs(v) - 1
            base = ABS_BASE + ABS_CAT[cat]
            inc0 = 0 if gt1 else min(4, 1 + eq1)
            incn = 5 + min(4 - (1 if cat == 3 else 0), gt1)
            e.decision(base + inc0, 1 if a > 0 else 0)
            if a > 0:
                pre = min(a, 14)
                for _ in range(1, pre):
                    e.decision(base + incn, 1)
                if a < 14:
                    e.decision(base + incn, 0)
                else:
                    self.eg_bypass(a - 14, 0)
            e.bypass(1 if v < 0 else 0)
            if a == 0:
                eq1 += 1
            else:
                gt1 += 1
        return 1

    def cbf_term(self, n, intra_cur, get):
        """condTermFlagN for coded_block_flag; get(n) -> cbf of transBlockN or None (not available)."""
        if n is None:
            return 1 if intra_cur else 0
        if n['t'] == 'PCM':
            return 1
        v = get(n)
        return 0 if v is None else v

    # ---------------------------------------------------------------- residual()
    def residual(self, mbx, mby, s):
        cur = self.cur
        intra = s['t'] in ('I16', 'I4')
        A = self.nb(mbx, mby, -1, 0)
        B = self.nb(mbx, mby, 0, -1)
        if s['t'] == 'I16':
            g = (lambda n: n['dc_cbf'] if n['t'] == 'I16' else None)
            inc = self.cbf_term(A, True, g) + 2 * self.cbf_term(B, True, g)
            cur['dc_cbf'] = self.residual_block(s['dc'], 0, inc)
        luma = s['ac'] if s['t'] == 'I16' else s['l4']
        cat = 1 if s['t'] == 'I16' else 2
        for b in range(16):
            if not (s['cbp_l'] >> (b >> 2)) & 1:
                continue
            gx, gy = BLK_G[b]
            incs = []
            for dx, dy in ((-1, 0), (0, -1)):
                m, nbk = self.luma4_nb(mbx, mby, gx, gy, dx, dy)

                def g(n, nbk=nbk):
                    if n['t'] == 'SKIP' or not (n['cbp_l'] >> (nbk >> 2)) & 1:
                        return None
                    return n['cbf4'][nbk]
                incs.append(self.cbf_term(m, intra, g))
            cur['cbf4'][b] = self.residual_block(luma[b], cat, incs[0] + 2 * incs[1])
        if s['cbp_c']:
            for k in range(2):
                def g(n, k=k):
                    if n['t'] == 'SKIP' or n['cbp_c'] == 0:
                        return None
                    return n['cdc_cbf'][k]
                inc = self.cbf_term(A, intra, g) + 2 * self.cbf_term(B, intra, g)
                cur['cdc_cbf'][k] = self.residual_block(s['cdc'][k], 3, inc)
        if s['cbp_c'] == 2:
            for k in range(2):
                for b in range(4):
                    incs = []
                    for dx, dy in ((-1, 0), (0, -1)):
                        m, nbk = self.chroma4_nb(mbx, mby, b, dx, dy)

                        def g(n, nbk=nbk, k=k):
                            if n['t'] == 'SKIP' or n['cbp_c'] != 2:
                                return None
                            return n['cac_cbf'][k][nbk]
                        incs.append(self.cbf_term(m, intra, g))
                    cur['cac_cbf'][k][b] = self.residual_block(s['cac'][k][b], 4, incs[0] + 2 * incs[1])

    # ---------------------------------------------------------------- macroblock
    def macroblock(self, mbx, mby, s, last):
        e = self.e
        cur = {'t': s['t'], 'cbp_l': s.get('cbp_l', 0), 'cbp_c': s.get('cbp_c', 0), 'cmode': s.get('cmode', 0),
               'mvd': s.get('mvd', (0, 0)), 'dc_cbf': 0, 'cbf4': [0] * 16, 'cdc_cbf': [0, 0],
               'cac_cbf': [[0] * 4, [0] * 4]}
        self.cur = cur
        if not self.is_i:
            self.mb_skip_flag(mbx, mby, 1 if s['t'] == 'SKIP' else 0)
        if s['t'] != 'SKIP':
            if s['t'] == 'P16':
                self.mb_type_p16()
            else:
                self.mb_type_i(mbx, mby, s, not self.is_i)
            if s['t'] == 'PCM':
                # EncodeFlush was done by the terminate bin; pcm_alignment_zero_bit, samples, re-init
                while len(self.bits) % 8:
                    self.bits.append(0)
                for v in s['pcm']:
                    for i in range(7, -1, -1):
                        self.bits.append((v >> i) & 1)
                e.init_engine()
            else:
                if s['t'] == 'I4':
                    for b in range(16):
                        e.decision(68, s['flag'][b])
                        if not s['flag'][b]:
                            for i in range(3):
                                e.decision(69, (s['rem'][b] >> i) & 1)
                if s['t'] in ('I4', 'I16'):
                    self.intra_chroma_pred_mode(mbx, mby, s['cmode'])
                if s['t'] == 'P16':
                    self.mvd(mbx, mby, 0, s['mvd'][0])
                    self.mvd(mbx, mby, 1, s['mvd'][1])
                if s['t'] != 'I16':
                    self.coded_block_pattern(mbx, mby, s['cbp_l'], s['cbp_c'])
                if s['t'] == 'I16' or s['cbp_l'] or s['cbp_c']:
                    self.mb_qp_delta()
                    self.residual(mbx, mby, s)
        self.mb[(mbx, mby)] = cur
        e.terminate(1 if last else 0)       # end_of_slice_flag (EncodeFlush on the last MB)


def slice_data(bw, syns, wm, hm, slice_qp, is_i, idc=0, first_mb=0):
    """append cabac_alignment_one_bits + slice_data() + rbsp_slice_trailing_bits alignment to bw.
    syns: the slice's MBs, starting at MB address first_mb.  A fresh SliceCoder per slice: MBs of
    other slices are not in its neighbour map, i.e. not available (6.4.x).
    returns the SliceCoder (bin / context statistics)."""
    while len(bw.bits) % 8:
        bw.bits.append(1)                   # cabac_alignment_one_bit
    sc = SliceCoder(bw.bits, wm, hm, slice_qp, is_i, idc)
    n = len(syns)
    for i, s in enumerate(syns):
        a = first_mb + i
        sc.macroblock(a % wm, a // wm, s, i == n - 1)
    # the last bit written by EncodeFlush is the rbsp_stop_one_bit; then rbsp_alignment_zero_bits
    while len(bw.bits) % 8:
        bw.bits.append(0)
    return sc


def zero_words_needed(bins, nal_bytes, pic_mbs):
    """number of cabac_zero_words (each adds 3 bytes 00 00 03 to the NAL unit) so that
    BinCountsInNALunits <= 32/3 * NumBytesInVclNALunits + RawMbBits * PicSizeInMbs / 32 (7.4.2.10)."""
    k = 0
    while 96 * bins > 1024 * (nal_bytes + 3 * k) + 3 * RAW_MB_BITS * pic_mbs:
        k += 1
    return k


def vcl_nals(nal_ref_idc, nal_type, rbsps, bins, pic_mbs):
    """NAL units of all CABAC slices of one picture.  7.4.2.10 bounds the bins of the whole picture by
    its VCL NAL bytes, so the cabac_zero_words needed are appended to the last slice."""
    from h264_golden import emulation_prevention
    if len(rbsps) == 1:
        return vcl_nal(nal_ref_idc, nal_type, rbsps[0], bins, pic_mbs)
    hdr = bytes([(nal_ref_idc << 5) | nal_type])
    bodies = [hdr + emulation_prevention(r) for r in rbsps]
    k = zero_words_needed(bins, sum(len(b) for b in bodies), pic_mbs)
    if k:
        bodies[-1] = hdr + emulation_prevention(rbsps[-1] + b'\x00\x00' * k) + b'\x03'
    return b''.join(b'\x00\x00\x00\x01' + b for b in bodies), k


def vcl_nal(nal_ref_idc, nal_type, rbsp, bins, pic_mbs):
    """NAL unit (with start code) of a CABAC slice, cabac_zero_words appended when needed."""
    from h264_golden import emulation_prevention
    body = bytes([(nal_ref_idc << 5) | nal_type]) + emulation_prevention(rbsp)
    k = zero_words_needed(bins, len(body), pic_mbs)
    if k:
        body = bytes([(nal_ref_idc << 5) | nal_type]) + emulation_prevention(rbsp + b'\x00\x00' * k) + b'\x03'
    return b'\x00\x00\x00\x01' + body, k
