"""jpeg_enc_prog.py - v4.1 golden: progressive JPEG encoder == libjpeg-turbo progressive_mode
(Pillow save(..., progressive=True), OpenCV IMWRITE_JPEG_PROGRESSIVE), whole file byte for byte.

Same coefficients as the baseline encoder (golden/jpeg_enc_opt.py mcus(): colour conversion,
downsampling, FDCT, quantization, dummy blocks); only the entropy coding differs:
  * scan script = jcparam.c jpeg_simple_progression (gray 6 scans, YCbCr 10 scans, Cr before Cb);
  * every scan gets its own optimized tables (counting pass with the same EOBRUN / correction-bit
    logic, golden/huff_opt.py), one DHT segment per table in front of its SOS; DC refinement
    scans have no tables; DRI once, before the first SOS;
  * interleaved scans (the 3-component DC scans) walk MCUs including dummy blocks; single-
    component scans walk the component's real blocks only (restart interval counted in blocks);
  * DC first: t = DC >> Al (arithmetic, floor); DC refine: bit (DC >> Al) & 1;
  * AC first: a = |coef| >> Al, EOBRUN up to 0x7FFF; AC refine: correction bits buffered,
    EOBRUN emitted early when the buffered bits exceed MAX_CORR_BITS - 64 + 1 = 937
    (jcphuff.c encode_mcu_AC_refine).
The rules were measured during development against libjpeg-turbo 3.2.0 and re-checked here
(scripts/prog_gate.py, gate P1/P2).
"""
import numpy as np

import huff_opt as HO
import jpeg_enc_opt as E
import jpeg_ref as jr

# (component indices, Ss, Se, Ah, Al)
SCRIPT_GRAY = [((0,), 0, 0, 0, 1), ((0,), 1, 5, 0, 2), ((0,), 6, 63, 0, 2), ((0,), 1, 63, 2, 1),
               ((0,), 0, 0, 1, 0), ((0,), 1, 63, 1, 0)]
SCRIPT_YCC = [((0, 1, 2), 0, 0, 0, 1), ((0,), 1, 5, 0, 2), ((2,), 1, 63, 0, 1), ((1,), 1, 63, 0, 1),
              ((0,), 6, 63, 0, 2), ((0,), 1, 63, 2, 1), ((0, 1, 2), 0, 0, 1, 0), ((2,), 1, 63, 1, 0),
              ((1,), 1, 63, 1, 0), ((0,), 1, 63, 1, 0)]
MAX_CORR_BITS = 1000


class Geo:
    def __init__(self, w, h, mode):
        hs, vs = E.SAMP[mode]
        self.n = 1 if mode == 'gray' else 3
        self.hv = [(hs, vs)] + [(1, 1)] * (self.n - 1)
        hmax, vmax = hs, vs
        if self.n == 1:
            self.hv = [(1, 1)]
            hmax = vmax = 1
        self.mx = (w + 8 * hmax - 1) // (8 * hmax)
        self.my = (h + 8 * vmax - 1) // (8 * vmax)
        # real blocks per component: ceil(ceil(X * h / hmax) / 8)
        self.wb = [((w * hh + hmax - 1) // hmax + 7) // 8 for hh, _ in self.hv]
        self.hb = [((h * vv + vmax - 1) // vmax + 7) // 8 for _, vv in self.hv]


def coef_arrays(mcu_list, geo):
    """G[ci][by, bx] = 64 zig-zag coefficients, including the dummy blocks of the MCU grid."""
    G = [np.zeros((geo.my * v, geo.mx * h, 64), np.int64) for h, v in geo.hv]
    if geo.n == 1:                          # gray: one block per MCU, raster order
        for i, m in enumerate(mcu_list):
            G[0][i // geo.mx, i % geo.mx] = m[0][1]
        return G
    for i, m in enumerate(mcu_list):
        my, mx = divmod(i, geo.mx)
        k = 0
        for ci, (h, v) in enumerate(geo.hv):
            for y in range(v):
                for x in range(h):
                    c, blk = m[k]
                    assert c == ci
                    G[ci][my * v + y, mx * h + x] = blk
                    k += 1
    return G


def order(geo, cis):
    if len(cis) == 1:
        ci, n = cis[0], 0
        for by in range(geo.hb[ci]):
            for bx in range(geo.wb[ci]):
                yield n, ci, by, bx
                n += 1
    else:
        n = 0
        for my in range(geo.my):
            for mx in range(geo.mx):
                for ci in cis:
                    h, v = geo.hv[ci]
                    for y in range(v):
                        for x in range(h):
                            yield n, ci, my * v + y, mx * h + x
                n += 1


class Enc:
    """Counting mode (codes is None) or emit mode (codes = {(class, id): {sym: (code, len)}})."""

    def __init__(self, codes=None):
        self.codes = codes
        self.counts = {}
        self.EOBRUN = 0
        self.BE = 0
        self.buf = []
        self.fields = []
        self.out = bytearray()
        self.early = 0                       # EOBRUN emitted early because of buffered bits
        self.forced = 0                      # EOBRUN emitted because it reached 0x7FFF

    def sym(self, key, v):
        if self.codes is None:
            self.counts.setdefault(key, [0] * 256)[v] += 1
        else:
            self.fields.append(self.codes[key][v])

    def bits(self, v, n):
        if self.codes is not None and n:
            self.fields.append((v & ((1 << n) - 1), n))

    def buffered(self, lst):
        for b in lst:
            self.bits(b, 1)

    def flush(self):
        if self.codes is not None:
            _, stuffed = jr.pack_bits(self.fields)
            self.out.extend(stuffed)
        self.fields = []

    def restart(self, i):
        self.flush()
        if self.codes is not None:
            self.out.extend(bytes([0xFF, 0xD0 + (i & 7)]))


def _eobrun(enc, key):
    if enc.EOBRUN > 0:
        t = enc.EOBRUN
        nb = t.bit_length() - 1
        enc.sym(key, nb << 4)
        if nb:
            enc.bits(t, nb)
        enc.EOBRUN = 0
        enc.buffered(enc.buf[:enc.BE])
        enc.buf = []
        enc.BE = 0


def encode_scan(geo, G, cis, td, ta, Ss, Se, Ah, Al, dri, enc):
    last = [0] * geo.n
    last_n = -1
    nrst = 0
    ackey = (1, ta[cis[0]]) if Ss else None
    for n, ci, by, bx in order(geo, cis):
        if dri and n != last_n and n and n % dri == 0:
            if ackey:
                _eobrun(enc, ackey)
            enc.restart(nrst)
            nrst += 1
            last = [0] * geo.n
        last_n = n
        blk = G[ci][by, bx]
        if Ss == 0:
            if Ah == 0:
                t = int(blk[0]) >> Al
                diff = t - last[ci]
                last[ci] = t
                nb = abs(diff).bit_length()
                enc.sym((0, td[ci]), nb)
                if nb:
                    enc.bits(diff if diff >= 0 else diff - 1, nb)
            else:
                enc.bits(int(blk[0]) >> Al, 1)
            continue
        key = (1, ta[ci])
        if Ah == 0:
            r = 0
            for k in range(Ss, Se + 1):
                t = int(blk[k])
                if t == 0:
                    r += 1
                    continue
                if t < 0:
                    a = (-t) >> Al
                    t2 = ~a
                else:
                    a = t >> Al
                    t2 = a
                if a == 0:
                    r += 1
                    continue
                if enc.EOBRUN > 0:
                    _eobrun(enc, key)
                while r > 15:
                    enc.sym(key, 0xF0)
                    r -= 16
                nb = a.bit_length()
                enc.sym(key, (r << 4) + nb)
                enc.bits(t2, nb)
                r = 0
            if r > 0:
                enc.EOBRUN += 1
                if enc.EOBRUN == 0x7FFF:
                    enc.forced += 1
                    _eobrun(enc, key)
            continue
        absv = {}
        EOB = 0
        for k in range(Ss, Se + 1):
            a = abs(int(blk[k])) >> Al
            absv[k] = a
            if a == 1:
                EOB = k
        r = 0
        br = []
        for k in range(Ss, Se + 1):
            a = absv[k]
            if a == 0:
                r += 1
                continue
            while r > 15 and k <= EOB:
                _eobrun(enc, key)
                enc.sym(key, 0xF0)
                r -= 16
                enc.buffered(br)
                br = []
            if a > 1:
                br.append(a & 1)
                continue
            _eobrun(enc, key)
            enc.sym(key, (r << 4) + 1)
            enc.bits(0 if blk[k] < 0 else 1, 1)
            enc.buffered(br)
            br = []
            r = 0
        if r > 0 or br:
            enc.EOBRUN += 1
            enc.buf += br
            enc.BE += len(br)
            if enc.EOBRUN == 0x7FFF or enc.BE > MAX_CORR_BITS - 64 + 1:
                if enc.EOBRUN != 0x7FFF:
                    enc.early += 1
                else:
                    enc.forced += 1
                _eobrun(enc, key)
    if ackey:
        _eobrun(enc, ackey)
    enc.flush()


def encode(img, qtables, mode, restart=0):
    """-> dict(jpeg=bytes, scans=[...], early / forced = EOBRUN flushes caused by the buffered
    correction bits / by EOBRUN reaching 0x7FFF)."""
    a = np.asarray(img)
    h, w = a.shape[:2]
    qt = [list(map(int, qtables[0])), list(map(int, qtables[1 if len(qtables) > 1 else 0]))]
    geo = Geo(w, h, mode)
    G = coef_arrays(E.mcus(a, qt, mode), geo)
    ncomp = geo.n
    tid = [0] + [1] * (ncomp - 1)            # Y table 0, chroma table 1
    hdr = b'\xFF\xD8' + jr.seg(0xE0, b'JFIF\x00' + bytes([1, 1, 0, 0, 1, 0, 1, 0, 0]))
    for t in range(1 if ncomp == 1 else 2):
        hdr += jr.seg(0xDB, bytes([t]) + bytes(qt[t][z] for z in jr.ZIGZAG))
    sof = bytes([8]) + h.to_bytes(2, 'big') + w.to_bytes(2, 'big') + bytes([ncomp])
    for c in range(ncomp):
        hh, vv = geo.hv[c]
        sof += bytes([c + 1, (hh << 4) | vv, tid[c]])
    out = bytearray(hdr + jr.seg(0xC2, sof))
    script = SCRIPT_GRAY if ncomp == 1 else SCRIPT_YCC
    early = forced = 0
    scans = []
    for si, (cis, Ss, Se, Ah, Al) in enumerate(script):
        tabs = {}
        if not (Ss == 0 and Ah == 1):        # DC refinement: raw bits only, no tables
            cnt = Enc()
            encode_scan(geo, G, cis, tid, tid, Ss, Se, Ah, Al, restart, cnt)
            for key in sorted(cnt.counts, key=lambda k: (cis.index(next(c for c in cis if tid[c] == k[1])), k[0])):
                tabs[key] = HO.gen_optimal_table(cnt.counts[key])
        # DHT order: components in scan order, DC (Ss = 0, Ah = 0) then AC (Se > 0), no repeats
        order_keys = []
        for c in cis:
            if Ss == 0 and Ah == 0 and (0, tid[c]) not in order_keys:
                order_keys.append((0, tid[c]))
            if Se > 0 and (1, tid[c]) not in order_keys:
                order_keys.append((1, tid[c]))
        for tc, th in order_keys:
            bits, vals = tabs[(tc, th)]
            out += jr.seg(0xC4, bytes([(tc << 4) | th]) + bytes(bits) + bytes(vals))
        if si == 0 and restart:
            out += jr.seg(0xDD, restart.to_bytes(2, 'big'))
        sos = bytes([len(cis)])
        for c in cis:
            tdv = tid[c] if (Ss == 0 and Ah == 0) else 0
            tav = tid[c] if Se > 0 else 0
            sos += bytes([c + 1, (tdv << 4) | tav])
        out += jr.seg(0xDA, sos + bytes([Ss, Se, (Ah << 4) | Al]))
        codes = {k: HO.derived_codes(*v) for k, v in tabs.items()}
        em = Enc(codes)
        encode_scan(geo, G, cis, tid, tid, Ss, Se, Ah, Al, restart, em)
        out += em.out
        early += em.early
        forced += em.forced
        scans.append(dict(comps=cis, Ss=Ss, Se=Se, Ah=Ah, Al=Al, bytes=len(em.out), early=em.early, forced=em.forced))
    out += b'\xFF\xD9'
    return dict(jpeg=bytes(out), scans=scans, early=early, forced=forced, G=G, geo=geo)
