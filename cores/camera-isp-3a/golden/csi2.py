"""MIPI CSI-2 (D-PHY) transmit model + packet-level receive reference (v2.0).

Transmit side (what a sensor puts on the wire), bit exact:
  * packets: short (FS with frame number, FE, LS/LE, generic) and long
    (RAW8 0x2A / RAW10 0x2B / RAW12 0x2C: header + payload + CRC-16);
  * header: DI = {VC[1:0], DT[5:0]}, WC (16 bit, LSB first), ECC (6 bit
    Hamming SEC-DED over the 24 header bits, [7:6] = 0);
  * CRC-16: x^16 + x^12 + x^5 + 1, LSB first (reflected 0x8408), seed 0xFFFF,
    no final XOR (== CRC-16/MCRF4XX; check("123456789") = 0x6F91), sent LSB byte
    first;
  * lanes: packet bytes distributed round robin over 1, 2 or 4 lanes;
  * D-PHY HS burst per lane: HS-zero (random length), sync byte 0xB8, the lane's
    bytes, HS-trail (the inverse of the last bit, random length); bits are sent
    LSB first; each lane's deserializer has a random bit phase (0..7) and the
    lanes a random skew;
  * one packet per HS burst (SoT ... EoT); LP time between bursts.
Error injection: header 1-bit / 2-bit flips, payload bit flips, truncated
bursts, unknown DT, wrong WC.

Receive reference (`rx_reference`): the beats (pixel, sof, eol) and counters the
RTL receiver (rtl/csi2_rx.sv) must produce for any burst sequence, including
corrupted ones.  Rules (docs/design-decisions.md section 12):
  * header: ECC syndrome 0 -> ok; a single-bit error (data or ECC bit) ->
    corrected (ecc_corr++); otherwise uncorrectable (ecc_bad++), burst ignored;
  * VC != CSR VC -> ignored (vc_skip++); counted packets = accepted headers;
  * FS -> start-of-frame pending (frame number latched); FE -> frames++;
    LS / LE / generic short (0x04..0x0F) -> ignored;
  * long packet with DT == CSR DT: WC must equal the expected line length in
    bytes, else wc_err++ and the packet is dropped; payload pixels are emitted
    in groups of up to 4, the first pixel of the line carries SOF if pending,
    the last emitted pixel carries EOL; CRC mismatch -> crc_err++ (pixels are
    still forwarded: they cannot be recalled); a burst that ends before
    WC + 2 bytes -> truncated++, the complete 4-pixel groups received so far are
    emitted, the last with EOL, the CRC is not checked;
  * any other DT -> unknown_dt++, ignored.
"""
from __future__ import annotations

import numpy as np

DT_FS, DT_FE, DT_LS, DT_LE = 0x00, 0x01, 0x02, 0x03
DT_EMBED = 0x12
DT_RAW8, DT_RAW10, DT_RAW12 = 0x2A, 0x2B, 0x2C
DT_YUV422_8 = 0x1E
# "bits" 16 = YUV422 8-bit (v2.2): a pixel is the 16-bit value {C, Y} (C = Cb on even, Cr on odd
# pixels), packed as the bytes C, Y -> the UYVY wire order U0 Y0 V0 Y1 (V4L2 V4L2_PIX_FMT_UYVY;
# CSI-2 YUV422 8-bit transmits U1 Y1 V1 Y2 ...)
RAW_DT = {8: DT_RAW8, 10: DT_RAW10, 12: DT_RAW12, 16: DT_YUV422_8}
DT_BITS = {v: k for k, v in RAW_DT.items()}
SYNC = 0xB8

# ---------------------------------------------------------------------------
# CRC-16 (payload)
# ---------------------------------------------------------------------------


def crc16_bitwise(data, crc=0xFFFF):
    """Serial definition: one bit at a time, LSB first, reflected polynomial 0x8408."""
    for byte in data:
        for i in range(8):
            b = ((byte >> i) & 1) ^ (crc & 1)
            crc >>= 1
            if b:
                crc ^= 0x8408
    return crc


_CRC_TAB = []
for _b in range(256):
    _CRC_TAB.append(crc16_bitwise([_b], 0) )


def crc16(data, crc=0xFFFF):
    """Table-driven, equal to crc16_bitwise (checked in self_check)."""
    for byte in data:
        crc = (crc >> 8) ^ _CRC_TAB[(crc ^ byte) & 0xFF]
    return crc


# ---------------------------------------------------------------------------
# header ECC (CSI-2 v1.x, 24-bit header: D[7:0] = DI, D[15:8] = WC LSB, D[23:16] = WC MSB)
# ---------------------------------------------------------------------------
ECC_EQ = [
    [0, 1, 2, 4, 5, 7, 10, 11, 13, 16, 20, 21, 22, 23],
    [0, 1, 3, 4, 6, 8, 10, 12, 14, 17, 20, 21, 22, 23],
    [0, 2, 3, 5, 6, 9, 11, 12, 15, 18, 20, 21, 22],
    [1, 2, 3, 7, 8, 9, 13, 14, 15, 19, 20, 21, 23],
    [4, 5, 6, 7, 8, 9, 16, 17, 18, 19, 20, 22, 23],
    [10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 21, 22, 23],
]
# syndrome column of data bit i
ECC_COL = [sum(1 << p for p in range(6) if i in ECC_EQ[p]) for i in range(24)]


# VCX (virtual channel extension, CSI-2 v2.x; v2.6 of this repo): 26-bit header D[25:0], D25:D24 =
# VC[3:2], sent in bits [7:6] of the ECC byte.
# *** UNVERIFIED ***: the D24 / D25 columns are INFERRED, not from the specification or any public
# source.  ECC_COL uses 24 of the 26 six-bit columns of weight 3 / 5, so {0x3D, 0x3E} are the only two
# left for a SEC-DED code of this kind; which bit gets which is a guess (docs/csi2.md, "VCX").
ECC_COL_VCX = ECC_COL + [0x3D, 0x3E]


def ecc6(h):
    return sum((bin(h & sum(1 << i for i in ECC_EQ[p])).count("1") & 1) << p for p in range(6))


def ecc6_vcx(h, cols=(0x3D, 0x3E)):
    """ECC of a 26-bit header (cols: columns of D24, D25; UNVERIFIED)."""
    return ecc6(h & 0xFFFFFF) ^ (cols[0] if (h >> 24) & 1 else 0) ^ (cols[1] if (h >> 25) & 1 else 0)


def ecc_decode(h, ecc, vcx=False):
    """-> (status, header): status 0 ok, 1 corrected, 2 uncorrectable.  vcx: 26-bit header."""
    cols = ECC_COL_VCX if vcx else ECC_COL
    s = (ecc ^ (ecc6_vcx(h) if vcx else ecc6(h))) & 0x3F
    if s == 0:
        return 0, h
    if s in cols:
        return 1, h ^ (1 << cols.index(s))
    if bin(s).count("1") == 1:          # error in an ECC bit: data intact
        return 1, h
    return 2, h


def header_bytes(vc, dt, wc, vcx=False, cols=(0x3D, 0x3E)):
    """4 header bytes.  vcx: vc is 4 bits, VC[3:2] in bits [7:6] of the ECC byte (UNVERIFIED ECC)."""
    h = ((vc & 3) << 6) | (dt & 0x3F) | ((wc & 0xFFFF) << 8)
    if vcx:
        x = (vc >> 2) & 3
        return [h & 0xFF, (h >> 8) & 0xFF, (h >> 16) & 0xFF, ecc6_vcx(h | (x << 24), cols) | (x << 6)]
    return [h & 0xFF, (h >> 8) & 0xFF, (h >> 16) & 0xFF, ecc6(h)]


# ---------------------------------------------------------------------------
# RAW packing (V4L2 SRGGB10P / SRGGB12P layout)
# ---------------------------------------------------------------------------
def bytes_per_line(w, bits):
    if bits == 8:
        return w
    if bits == 10:
        assert w % 4 == 0, "RAW10 lines must be a multiple of 4 pixels"
        return w * 5 // 4
    if bits == 12:
        assert w % 2 == 0, "RAW12 lines must be a multiple of 2 pixels"
        return w * 3 // 2
    if bits == 16:
        assert w % 2 == 0, "YUV422 lines must be a multiple of 2 pixels"
        return 2 * w
    raise ValueError(bits)


def pack_line(px, bits):
    px = [int(v) for v in px]
    out = []
    if bits == 8:
        out = [v & 0xFF for v in px]
    elif bits == 10:
        for i in range(0, len(px), 4):
            p = px[i:i + 4]
            out += [(v >> 2) & 0xFF for v in p]
            out.append(sum((p[k] & 3) << (2 * k) for k in range(4)))
    elif bits == 12:
        for i in range(0, len(px), 2):
            p1, p2 = px[i], px[i + 1]
            out += [(p1 >> 4) & 0xFF, (p2 >> 4) & 0xFF, ((p2 & 0xF) << 4) | (p1 & 0xF)]
    elif bits == 16:
        for v in px:
            out += [(v >> 8) & 0xFF, v & 0xFF]              # C then Y
    return out


def unpack_line(b, bits):
    """Inverse of pack_line for complete units; incomplete trailing bytes are ignored."""
    px = []
    if bits == 8:
        px = list(b)
    elif bits == 10:
        for i in range(0, len(b) - 4, 5):
            px += [(b[i + k] << 2) | ((b[i + 4] >> (2 * k)) & 3) for k in range(4)]
    elif bits == 12:
        for i in range(0, len(b) - 2, 3):
            px += [(b[i] << 4) | (b[i + 2] & 0xF), (b[i + 1] << 4) | (b[i + 2] >> 4)]
    elif bits == 16:
        px = [(b[i] << 8) | b[i + 1] for i in range(0, len(b) - 1, 2)]
    return px


GROUP_BYTES = {8: 4, 10: 5, 12: 6, 16: 4}      # bytes of one receiver group (YUV422: 2 pixels)


# ---------------------------------------------------------------------------
# packets
# ---------------------------------------------------------------------------
def short_packet(vc, dt, value=0, vcx=False):
    return header_bytes(vc, dt, value, vcx)


def long_packet(vc, dt, payload, vcx=False):
    c = crc16(payload)
    return header_bytes(vc, dt, len(payload), vcx) + list(payload) + [c & 0xFF, c >> 8]


def frame_packets(raw, bits, vc=0, frame_no=1, ls_le=False, emb=(), vcx=False):
    """List of packets (lists of bytes) for one frame.  emb: payloads of embedded-data lines
    (DT 0x12), sent after FS and before the first pixel line, as sensors do.  vcx: 4-bit vc (UNVERIFIED)."""
    h, w = raw.shape
    dt = RAW_DT[bits]
    pk = [short_packet(vc, DT_FS, frame_no, vcx)]
    for e in emb:
        pk.append(long_packet(vc, DT_EMBED, list(e), vcx))
    for y in range(h):
        if ls_le:
            pk.append(short_packet(vc, DT_LS, y + 1, vcx))
        pk.append(long_packet(vc, dt, pack_line(raw[y], bits), vcx))
        if ls_le:
            pk.append(short_packet(vc, DT_LE, y + 1, vcx))
    pk.append(short_packet(vc, DT_FE, frame_no, vcx))
    return pk


# ---------------------------------------------------------------------------
# lanes, D-PHY bursts, deserializer words
# ---------------------------------------------------------------------------
def split_lanes(pkt, n):
    return [pkt[i::n] for i in range(n)]


def lane_bits(lane_bytes, rng, hs_zero=(2, 5), trail=(1, 3), info=None):
    """HS burst of one lane as a bit list (LSB first): HS-zero, 0xB8, data, HS-trail.
    info (dict, optional) receives the HS-trail as the bytes the receiver will see after the data
    ('trail': k bytes of 0x00 / 0xFF)."""
    bits = [0] * (8 * int(rng.integers(hs_zero[0], hs_zero[1] + 1)) + int(rng.integers(0, 8)))
    for b in [SYNC] + list(lane_bytes):
        bits += [(b >> i) & 1 for i in range(8)]
    last = bits[-1] if lane_bytes else 1
    k = int(rng.integers(trail[0], trail[1] + 1))
    bits += [1 - last] * (8 * k)
    if info is not None:
        info["trail"] = [0xFF * (1 - last)] * k
    return bits


class LaneStream:
    """Per-lane deserializer output: one 8-bit word per byte clock (bit j = j-th bit received)
    plus hs_active.  The bit phase (where word boundaries fall in the serial stream) is fixed
    per lane for the whole stream; LP periods are random words with hs_active = 0."""

    def __init__(self, rng, phase):
        self.rng = rng
        self.phase = phase            # 0..7: number of bits of the first HS word that precede the burst
        self.words, self.hs = [], []

    def lp(self, n):
        self.words += [int(v) for v in self.rng.integers(0, 256, n)]
        self.hs += [0] * n

    def burst(self, bits):
        bits = [0] * self.phase + bits
        bits += [bits[-1]] * ((-len(bits)) % 8)
        for i in range(0, len(bits), 8):
            self.words.append(sum(bits[i + j] << j for j in range(8)))
            self.hs.append(1)


def build_stream(packets, lanes, rng, skew_max=3, lp_gap=(4, 12), line_gap=None, hs_zero=(2, 5),
                 trail=(1, 3), truncate=None, trail_out=None):
    """Byte-clock cycle stream for a list of packets.
    lp_gap: LP cycles between bursts (all lanes aligned to the slowest lane before each gap);
    line_gap(i, pkt) -> extra LP cycles after packet i (sensor line / frame blanking);
    truncate: dict packet index -> number of lane-0 bytes after which that burst stops (hs drops);
    trail_out (dict, optional): packet index -> per-lane HS-trail bytes as the receiver sees them.
    Returns (data uint32 per cycle: lane l in bits [8l+7:8l], hs uint8 mask)."""
    phases = [int(rng.integers(0, 8)) for _ in range(lanes)]
    ls = [LaneStream(rng, phases[i]) for i in range(lanes)]
    lp0 = int(rng.integers(lp_gap[0], lp_gap[1] + 1))       # D-PHY lanes leave LP together (skew below)
    for s in ls:
        s.lp(lp0)
    for k, pkt in enumerate(packets):
        per = split_lanes(pkt, lanes)
        if truncate and k in truncate:
            cut = truncate[k]
            per = [p[:cut] for p in per]
        for i, s in enumerate(ls):
            s.lp(int(rng.integers(0, skew_max + 1)))                 # lane skew
            cut = bool(truncate and k in truncate)
            inf = {}
            b = lane_bits(per[i], rng, hs_zero, (0, 0) if cut else trail, inf)   # a cut burst has no HS-trail
            if trail_out is not None:
                trail_out.setdefault(k, []).append(inf["trail"])
            s.burst(b)
        end = max(len(s.words) for s in ls)
        gap = int(rng.integers(lp_gap[0], lp_gap[1] + 1)) + (line_gap(k, pkt) if line_gap else 0)
        for s in ls:
            s.lp(end - len(s.words) + gap)
    n = len(ls[0].words)
    data = np.zeros(n, np.uint32)
    hs = np.zeros(n, np.uint8)
    for i, s in enumerate(ls):
        data |= np.asarray(s.words, np.uint32) << np.uint32(8 * i)
        hs |= (np.asarray(s.hs, np.uint8) << np.uint8(i))
    return data, hs, phases


# ---------------------------------------------------------------------------
# error injection (on packets, before the PHY model)
# ---------------------------------------------------------------------------
def flip_bits(pkt, positions):
    p = list(pkt)
    for b in positions:
        p[b // 8] ^= 1 << (b % 8)
    return p


def inject(pkt, kind, rng, vcx=False):
    """kind: 'hdr1' (1 header bit, data or ECC), 'hdr2' (2 header bits), 'payload' (1 payload/CRC bit
    of a long packet), 'dt' (unknown DT, ECC recomputed), 'wc' (WC +- k, ECC recomputed, payload kept).
    vcx: the header has 32 protected bits (VCX in bits 30, 31) instead of 30."""
    nb = 32 if vcx else 30
    if kind == "hdr1":
        return flip_bits(pkt, [int(rng.integers(0, nb))])
    if kind == "hdr2":
        a, b = rng.choice(nb, 2, replace=False)
        return flip_bits(pkt, [int(a), int(b)])
    if kind == "payload":
        assert len(pkt) > 6
        return flip_bits(pkt, [32 + int(rng.integers(0, 8 * (len(pkt) - 4)))])
    h = pkt[0] | (pkt[1] << 8) | (pkt[2] << 16)
    vc, dt, wc = (h >> 6) & 3, h & 0x3F, h >> 8
    if vcx:
        vc |= (pkt[3] >> 6) << 2
    if kind == "dt":
        dt = int(rng.choice([0x10, 0x18, 0x24, 0x2F, 0x30, 0x37]))
    elif kind == "wc":
        wc = (wc + int(rng.choice([-5, -3, -2, -1, 1, 2, 3, 6]))) & 0xFFFF
    else:
        raise ValueError(kind)
    return header_bytes(vc, dt, wc, vcx) + list(pkt[4:])


# ---------------------------------------------------------------------------
# receive reference (packet level, one packet per burst)
# ---------------------------------------------------------------------------
CNT_NAMES = ["packets", "ecc_corr", "ecc_bad", "crc_err", "unknown_dt", "wc_err", "truncated", "frames",
             "vc_skip", "fifo_ovf", "line_err", "emb"]
EMB_BYTES = 32          # bytes of the first embedded-data packet per frame kept in the CSR window


def rx_reference(bursts, cfg, emb_out=None):
    """bursts: list of byte lists as received (packet bytes, possibly truncated).
    cfg: dict(vc, dt, width, height[, vcx: 4-bit VC / 26-bit ECC, UNVERIFIED]).  Returns (beats [(pixel, sof, eol)], counters dict, last frame number).
    Embedded data (DT 0x12, any WC): CRC checked, never in the pixel stream, not a line; the first one
    after each FS is captured: emb_out gets dict(data = first 32 payload bytes (zero padded), wc,
    crc_ok, trunc) per capture (the CSR shows the last one)."""
    bits = DT_BITS.get(cfg["dt"])
    exp_wc = bytes_per_line(cfg["width"], bits) if bits else -1
    cnt = {k: 0 for k in CNT_NAMES}
    beats = []
    sof_pend = False
    fno = 0
    lines = 0
    armed = False
    for b in bursts:
        if len(b) < 4:
            continue                                   # no complete header
        h = b[0] | (b[1] << 8) | (b[2] << 16)
        vcx = bool(cfg.get("vcx"))
        if vcx:
            h |= (b[3] >> 6) << 24
        st, h = ecc_decode(h, b[3] & 0x3F, vcx)
        if st == 2:
            cnt["ecc_bad"] += 1
            continue
        if st == 1:
            cnt["ecc_corr"] += 1
        cnt["packets"] += 1
        vc, dt, wc = ((h >> 6) & 3) | ((h >> 24) << 2), h & 0x3F, (h >> 8) & 0xFFFF
        if vc != cfg["vc"]:
            cnt["vc_skip"] += 1
            continue
        if dt == DT_FS:
            sof_pend, fno, lines, armed = True, wc, 0, True
            continue
        if dt == DT_FE:
            cnt["frames"] += 1
            cnt["line_err"] += int(lines != cfg.get("height", lines))
            continue
        if dt <= 0x0F:
            continue                                    # LS / LE / generic short packets
        if dt == DT_EMBED and cfg["dt"] != DT_EMBED:
            cnt["emb"] += 1
            body = b[4:]
            full = len(body) >= wc + 2
            pay = body[:wc]
            ok = full and crc16(pay) == (body[wc] | (body[wc + 1] << 8))
            if not full:
                cnt["truncated"] += 1
            elif not ok:
                cnt["crc_err"] += 1
            if armed:
                armed = False
                if emb_out is not None:
                    d = list(pay[:EMB_BYTES]) + [0] * (EMB_BYTES - min(len(pay), EMB_BYTES))
                    emb_out.append(dict(data=d, wc=wc, crc_ok=int(ok), trunc=int(not full)))
            continue
        if dt != cfg["dt"]:
            cnt["unknown_dt"] += 1
            continue
        if wc != exp_wc:
            cnt["wc_err"] += 1
            continue
        body = b[4:]
        lines += 1
        full = len(body) >= wc + 2
        pay = body[:wc]
        if not full:
            cnt["truncated"] += 1
            gb = GROUP_BYTES[bits]
            pay = pay[:(len(pay) // gb) * gb]           # complete 4-pixel groups only
        elif crc16(pay) != (body[wc] | (body[wc + 1] << 8)):
            cnt["crc_err"] += 1
        px = unpack_line(pay, bits) if full else unpack_line(pay, bits)
        if full:
            px = px[:cfg["width"]]
        for i, v in enumerate(px):
            beats.append((v, int(i == 0 and sof_pend), int(i == len(px) - 1)))
        if px:
            sof_pend = False
    return beats, cnt, fno


def bursts_from_packets(packets, truncate=None, lanes=1, trails=None):
    """The bytes the receiver sees per burst (truncation as in build_stream: lane-0 byte count;
    trails: build_stream's trail_out, the HS-trail bytes after the data on each lane - they matter
    only when a WC points past the packet, e.g. embedded data with a corrupted WC)."""
    out = []
    for k, p in enumerate(packets):
        if (truncate and k in truncate) or (trails and k in trails):
            per = [p[i::lanes] for i in range(lanes)]
            if truncate and k in truncate:
                per = [x[:truncate[k]] for x in per]
            if trails and k in trails:
                per = [x + list(t) for x, t in zip(per, trails[k])]
            # re-interleave: the merger stops at the shortest lane
            n = min(len(x) for x in per)
            q = []
            for j in range(n):
                for i in range(lanes):
                    q.append(per[i][j])
            # bytes beyond the shortest lane on earlier lanes are also delivered (partial last word)
            for i in range(lanes):
                if len(per[i]) > n:
                    q.append(per[i][n])
                else:
                    break
            out.append(q)
        else:
            out.append(list(p))
    return out


# ---------------------------------------------------------------------------
def self_check():
    """Spec examples + internal consistency (used by gate csi2_units)."""
    r = {}
    r["crc_check_123456789"] = crc16(b"123456789") == 0x6F91
    ex1 = bytes.fromhex("FF000002B9DCF372BBD4B85AC875C27C81F805DFFF000001")
    ex2 = bytes.fromhex("FF0000001EF01EC74F8278C582E08C70D23C78E9FF000001")
    r["crc_spec_example_1"] = crc16(ex1) == 0x00F0 and crc16_bitwise(ex1) == 0x00F0
    r["crc_spec_example_2"] = crc16(ex2) == 0xE569 and crc16_bitwise(ex2) == 0xE569
    r["ecc_columns_distinct"] = len(set(ECC_COL)) == 24 and all(bin(c).count("1") in (3, 5) for c in ECC_COL)
    # VCX (UNVERIFIED columns): the two added columns are exactly what v1.x leaves of the 26 odd-weight
    # (>= 3) six-bit columns, and the 32-bit code word has minimum distance 4 (linear code: all single
    # syndromes distinct and non-zero, no double syndrome zero or equal to a single one)
    odd = {c for c in range(64) if bin(c).count("1") in (3, 5)}
    r["vcx_columns_are_the_two_left"] = len(odd) == 26 and odd - set(ECC_COL) == set(ECC_COL_VCX[24:])
    one = ECC_COL_VCX + [1 << i for i in range(6)]
    two = {a ^ b for i, a in enumerate(one) for b in one[:i]}
    # stronger: with D0..D23 fixed, no other column of ANY weight keeps the minimum distance at 4
    v1 = ECC_COL + [1 << i for i in range(6)]
    d1 = {a ^ b for i, a in enumerate(v1) for b in v1[:i]}
    r["vcx_columns_forced_by_sec_ded"] = {c for c in range(1, 64) if c not in v1 and c not in d1} == {0x3D, 0x3E}
    r["vcx_sec_ded_distance_4"] = len(set(one)) == 32 and 0 not in two and not (two & set(one))
    r["ecc_columns_not_single_bit"] = all(bin(c).count("1") > 1 for c in ECC_COL)
    return r
