"""Tiled NumPy executor of the *emitted binary images* (descriptors, WSRAM, PSRAM).

It decodes the same words the RTL receives and walks the RTL loop nest
(N-tile x M-chunk x K-tile x m, im2col with zero words, ACC clear on kt == 0,
HWC8 word addressing, ping-pong banks). This checks the compiler (packing,
addressing, bank planning) independently of the RTL.
"""
from __future__ import annotations

import numpy as np

from compiler.emit import ACC_DEPTH, ASRAM_DEPTH, COLS, cg, ntiles, out_geom, pack_taps_image, unpack_desc
from golden.int_ref import add, ppu


def _w_tile(wsram, addr):
    t = np.zeros((8, COLS), np.int64)
    for r in range(8):
        v = wsram[addr + r]
        for c in range(COLS):
            b = (v >> (8 * c)) & 0xFF
            t[r, c] = b - 256 if b >= 128 else b
    return t


def _params(psram, p):
    bias = psram[p] & 0xFFFFFFFF
    bias = bias - (1 << 32) if bias >= (1 << 31) else bias
    return bias, (psram[p] >> 32) & 0x7FFFFFFF, (psram[p] >> 63) & 0x1F


class Machine:
    def __init__(self, descs, wsram, psram):
        self.descs = [unpack_desc(v) for v in descs]
        self.wsram = list(wsram)
        self.psram = list(psram)
        self.bank = [np.zeros((ASRAM_DEPTH, 8), np.int64), np.zeros((ASRAM_DEPTH, 8), np.int64)]
        self.layer_dst = []

    def load_image(self, img):
        H, W = img.shape
        d0 = self.descs[0]
        if d0["op"] == "CONV" and d0["packed"]:   # image loader in packed-tap mode
            words = pack_taps_image(img, d0["pad"])
            self.bank[0][:len(words)] = words
            return
        self.bank[0][:H * W] = 0
        self.bank[0][:H * W, 0] = np.asarray(img, np.int64).reshape(-1)

    def run(self, num_layers=None):
        result = None
        for li, d in enumerate(self.descs[:num_layers]):
            # v1.4: base-address offsets (src_off / dst_off); the views below wrap nothing, the
            # compiler guarantees off + size <= ASRAM depth
            src = self.bank[d["src_bank"]][d["src_off"]:]
            Ho, Wo = out_geom(d)
            if d["op"] == "POOL":
                G = cg(d["Cin"])
                dst = self.bank[{"A": 0, "B": 1}[d["dst"]]][d["dst_off"]:]
                for oy in range(Ho):
                    for ox in range(Wo):
                        for g in range(G):
                            ws = [src[((2 * oy + dy) * d["W"] + 2 * ox + dx) * G + g]
                                  for dy in (0, 1) for dx in (0, 1)]
                            dst[(oy * Wo + ox) * G + g] = np.max(ws, axis=0)
                continue
            if d["op"] == "ADD":
                self._add(d, src)
                continue
            result = self._mac(d, src, Ho, Wo)
        return result

    def _add(self, d, src):
        n = d["H"] * d["W"] * cg(d["Cin"])
        src2 = self.bank[d["src2_bank"]][d["src2_off"]:]
        a1, a2 = src[:n].copy(), src2[:n].copy()
        p = [_params(self.psram, d["p_base"] + k) for k in range(16)]
        assert all(p[k] == p[0] for k in range(8)) and p[0][0] == 0
        P = dict(off1=p[8][0] + 128, M1=p[8][1], rs1=p[8][2], off2=p[9][0] + 128, M2=p[9][1], rs2=p[9][2],
                 Mo=p[0][1], rso=p[0][2], zp_out=d["zp_out"], act_min=d["act_min"])
        q = add(a1, a2, P, d["round_mode"])
        dst = self.bank[{"A": 0, "B": 1}[d["dst"]]][d["dst_off"]:]
        dst[:n] = q + 128

    def _mac(self, d, src, Ho, Wo):
        CGi = cg(d["Cin"])
        NT = ntiles(d["Cout"])                   # N-tiles of COLS output channels
        CGo = cg(d["Cout"])                      # HWC8 word stride per output pixel
        pk = d["op"] in ("CONV", "PW") and d["packed"]
        dw = d["op"] == "DW"
        KT = 9 if dw else (CGi if (d["op"] == "FC" or pk) else 9 * CGi)
        Mtot = Ho * Wo
        pad = d["pad"] if d["op"] in ("CONV", "DW") else 0
        res = np.zeros(NT * COLS, np.int64)
        for nt in range(NT):
            for m0 in range(0, Mtot, ACC_DEPTH):
                ms = np.arange(m0, min(Mtot, m0 + ACC_DEPTH))
                oy, ox = ms // Wo, ms % Wo
                acc = np.zeros((len(ms), COLS), np.int64)
                for kt in range(KT):
                    w = _w_tile(self.wsram, d["w_base"] + (nt * KT + kt) * 8)
                    if d["op"] == "FC":
                        act = np.repeat(src[kt][None, :], len(ms), 0)
                    elif pk:                         # 1x1 over the packed tap words
                        act = src[ms * CGi + kt]
                    else:
                        kk, g = (kt, nt) if dw else divmod(kt, CGi)
                        ky, kx = divmod(kk, 3)
                        y, x = oy + ky - pad, ox + kx - pad
                        ok = (y >= 0) & (y < d["H"]) & (x >= 0) & (x < d["W"])
                        addr = np.where(ok, (y * d["W"] + x) * CGi + g, 0)
                        act = np.where(ok[:, None], src[addr], 0)
                    psum = act @ w
                    assert np.abs(psum).max(initial=0) < (1 << 19), "partial sum exceeds s20"
                    acc = psum if kt == 0 else acc + psum
                assert np.abs(acc).max(initial=0) < (1 << 31)
                prm = [_params(self.psram, d["p_base"] + nt * COLS + c) for c in range(COLS)]
                bias = np.array([p[0] for p in prm]); M = np.array([p[1] for p in prm])  # noqa: E702
                rs = np.array([p[2] for p in prm])
                q = ppu(acc, bias[None], M[None], rs[None], d["round_mode"], d["zp_out"], d["act_min"])
                if d["dst"] == "RESULT":
                    res[nt * COLS:nt * COLS + COLS] = q[0]
                else:
                    # channel ch of tile nt -> word ms*CGo + ch//8, lane ch%8; channels beyond the
                    # last HWC8 group are not written (COLS 16: no second word; COLS 4: half words)
                    dst = self.bank[{"A": 0, "B": 1}[d["dst"]]][d["dst_off"]:]
                    for c in range(COLS):
                        ch = nt * COLS + c
                        if ch < CGo * 8:
                            dst[ms * CGo + ch // 8, ch % 8] = q[:, c] + 128
        return res[:d["Cout"]] if d["dst"] == "RESULT" else None
