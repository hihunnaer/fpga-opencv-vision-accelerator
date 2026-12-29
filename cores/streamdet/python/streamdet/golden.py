"""Bit-exact integer reference model of the streamdet hardware (see docs/contract.md).

Everything here is plain NumPy integer arithmetic. It is cross-checked against
onnxruntime ConvInteger / MaxPool (python/streamdet/onnx_check.py).

Integer model format (dict, saved as model/streamdet_int.npz):
  w1..w5 : int8  (COUT, CIN, k, k), values in [-7, 7]
  b1..b5 : int32 (COUT,)
  m1..m5 : int64/uint16 (COUT,)  M0 in [1, 65535]
  s1..s5 : int64 (COUT,)  shift in [1, 47]
"""
from __future__ import annotations

import numpy as np

NUM_CLASSES = 10
STRIDE = 8
HEAD_V1 = NUM_CLASSES + 2   # 12 head channels: 10 logits + w + h
HEAD_V2 = NUM_CLASSES + 4   # 14 head channels (v2.2): + centre offset dx (ch12), dy (ch13)

# Detection packet formats (contract §4.4). PKT_V2 (v2.2) carries the sub-cell centre offset and an explicit
# version field; PKT_V1 is the legacy format (nano). The packet version is a property of the generated top
# (gen_rtl.py --pkt, recorded in params.json as "pkt"), not of the model: a 12-channel model in a v2 top sends
# the cell-centre offset code OFS_CENTRE.
PKT_V1, PKT_V2 = 1, 2
OFS_CENTRE = 4              # v2 dx/dy code of the cell centre: centre = 8*cell + d, d in 0..7
WH_MAX = {PKT_V1: 1023, PKT_V2: 511}   # w/h clamp per packet version (10 / 9 bit fields)

LAYERS = [  # (name, cin, cout, k, pool, out_kind)
    ("L1", 1, 8, 3, True, "u8"),
    ("L2", 8, 16, 3, True, "u8"),
    ("L3", 16, 32, 3, True, "u8"),
    ("L4", 32, 32, 3, False, "u8"),
    ("L5", 32, HEAD_V2, 1, False, "s16"),
]
# the network before v2.2 (and the committed shapes / PCB models of v2.1): 12-channel head, no offset
LAYERS_V1 = LAYERS[:-1] + [("L5", 32, HEAD_V1, 1, False, "s16")]

# iCE40 UP5K "nano" variant (docs/nano.md): same contract semantics (stride 8, 12-channel int16 head),
# fewer / narrower layers. A model with a different architecture carries it in the integer model
# file as `arch` (int array, one row per layer: cin, cout, k, pool, out_kind 0=u8 1=s16); models
# without `arch` are the default network above. `pool` is the NUMBER of 2x2/stride-2 max pools
# after the layer (0, 1 or 2; True/False in LAYERS = 1/0).
NANO_LAYERS = [
    ("L1", 1, 8, 3, 2, "u8"),
    ("L2", 8, 16, 3, 1, "u8"),
    ("L3", 16, 16, 3, 0, "u8"),
    ("L4", 16, 12, 1, 0, "s16"),
]
NANO2_LAYERS = NANO_LAYERS[:-1] + [("L4", 16, HEAD_V2, 1, 0, "s16")]   # v2.2 offset head (packet v2)

# PCB defect-inspection variant (stretch 6, docs/pcb.md): the default network with a 2-channel input
# (channel 0 = reference image, channel 1 = test image). On the AXI4-Stream input one beat carries both
# pixels of a position: TDATA[7:0] = reference, TDATA[15:8] = test (pack_px16 / unpack_px16).
PCB_LAYERS = [("L1", 2, 8, 3, True, "u8")] + LAYERS[1:]


def pack_px16(ref: np.ndarray, test: np.ndarray) -> np.ndarray:
    """(H,W) uint8 reference + test -> (H,W) uint16 stream pixels {test, ref} (docs/pcb.md §2)."""
    return (test.astype(np.uint16) << 8) | ref.astype(np.uint16)


def unpack_px16(img16: np.ndarray) -> np.ndarray:
    """(H,W) uint16 stream pixels -> (2,H,W) uint8 network input [reference, test]."""
    img16 = np.asarray(img16).astype(np.uint16)
    return np.stack([img16 & 0xFF, img16 >> 8]).astype(np.uint8)


def arch_array(layers) -> np.ndarray:
    return np.array([[cin, cout, k, int(pool), 0 if kind == "u8" else 1]
                     for (_n, cin, cout, k, pool, kind) in layers], np.int64)


def layers_of(model: dict):
    """Layer list (same tuple format as LAYERS) of an integer model: `arch` if present, else LAYERS
    (14-channel head) or LAYERS_V1 (12-channel head, models exported before v2.2), chosen by the head
    weight shape. Checked against the weight shapes; the head (last layer) must be the 12- or 14-channel
    int16 1x1 conv and the network must have stride 8 (three pools), so contract §3/§4 apply unchanged."""
    if "arch" not in model:
        nh = int(np.asarray(model["w5"]).shape[0]) if "w5" in model else HEAD_V2
        assert nh in (HEAD_V1, HEAD_V2), f"head has {nh} channels"
        return LAYERS if nh == HEAD_V2 else LAYERS_V1
    a = np.asarray(model["arch"])
    layers = [(f"L{i}", int(r[0]), int(r[1]), int(r[2]), int(r[3]), "u8" if int(r[4]) == 0 else "s16")
              for i, r in enumerate(a, start=1)]
    for i, (_n, cin, cout, k, _p, _kd) in enumerate(layers, start=1):
        if f"w{i}" in model:
            assert tuple(model[f"w{i}"].shape) == (cout, cin, k, k), (i, model[f"w{i}"].shape)
    assert 2 ** sum(int(L[4]) for L in layers) == STRIDE, "network stride must be 8"
    assert layers[-1][2] in (HEAD_V1, HEAD_V2) and layers[-1][5] == "s16"
    return layers


# ----------------------------------------------------------------------------- ops
def conv_acc(x: np.ndarray, w: np.ndarray) -> np.ndarray:
    """Integer conv accumulator. x: (CIN,H,W) uint8, w: (COUT,CIN,k,k) int. 'same' zero padding.
    Returns int64 (COUT,H,W) (values fit int32)."""
    cin, h, wd = x.shape
    cout, cin2, k, _ = w.shape
    assert cin == cin2
    p = k // 2
    xp = np.zeros((cin, h + 2 * p, wd + 2 * p), np.int64)
    xp[:, p:p + h, p:p + wd] = x
    acc = np.zeros((cout, h, wd), np.int64)
    w64 = w.astype(np.int64)
    for ky in range(k):
        for kx in range(k):
            patch = xp[:, ky:ky + h, kx:kx + wd].reshape(cin, -1)  # (CIN, H*W)
            acc += (w64[:, :, ky, kx] @ patch).reshape(cout, h, wd)
    return acc


def requant(acc: np.ndarray, bias, m0, sh, kind: str) -> np.ndarray:
    """y = (((acc+bias)*M0 + 2^(s-1)) >> s), then clamp. Per output channel (axis 0)."""
    acc = np.asarray(acc, np.int64)
    shp = (-1,) + (1,) * (acc.ndim - 1)
    b = np.asarray(bias, np.int64).reshape(shp)
    m = np.asarray(m0, np.int64).reshape(shp)
    s = np.asarray(sh, np.int64).reshape(shp)
    assert np.all((m >= 1) & (m <= 65535)) and np.all((s >= 1) & (s <= 47))
    t = (acc + b) * m
    assert np.all(np.abs(acc + b) < (1 << 31)), "acc+bias exceeds int32"
    y = (t + (np.int64(1) << (s - 1))) >> s  # numpy >> on int64 is arithmetic (floor)
    if kind == "u8":
        return np.clip(y, 0, 255).astype(np.int64)
    if kind == "s16":
        return np.clip(y, -32768, 32767).astype(np.int64)
    raise ValueError(kind)


def maxpool2(x: np.ndarray) -> np.ndarray:
    c, h, w = x.shape
    assert h % 2 == 0 and w % 2 == 0
    return x.reshape(c, h // 2, 2, w // 2, 2).max(axis=(2, 4))


# ----------------------------------------------------------------------------- network
def run_network(img: np.ndarray, model: dict, trace: bool = False):
    """img: (H,W) uint8, or (C,H,W) uint8 for a C-channel input layer (PCB: C = 2, docs/pcb.md).
    Returns head (12 or 14,H/8,W/8) int64, and optionally per-layer trace dict
    with 'acc{i}' (int32 accumulators), 'act{i}' (post requant/ReLU), 'pool{i}'."""
    assert img.ndim in (2, 3) and img.shape[-2] % 8 == 0 and img.shape[-1] % 8 == 0
    x = img.astype(np.int64)[None] if img.ndim == 2 else img.astype(np.int64)
    tr = {}
    for i, (name, cin, cout, k, pool, kind) in enumerate(layers_of(model), start=1):
        acc = conv_acc(x, model[f"w{i}"])
        y = requant(acc, model[f"b{i}"], model[f"m{i}"], model[f"s{i}"], kind)
        if trace:
            tr[f"in{i}"] = x
            tr[f"acc{i}"] = acc
            tr[f"act{i}"] = y
        if pool:
            for _ in range(int(pool)):   # True/1 = one 2x2 pool (default network), 2 = two (nano)
                y = maxpool2(y)
            if trace:
                tr[f"pool{i}"] = y
        x = y
    return (x, tr) if trace else x


def default_pkt(head) -> int:
    """Packet version used when a caller does not name one: v2 for a 14-channel head, v1 for 12.
    (A generated top states its version explicitly in params.json; the v2 shapes/PCB tops of v2.2
    run 12-channel models with pkt = 2.)"""
    return PKT_V2 if np.asarray(head).shape[0] >= HEAD_V2 else PKT_V1


def offset_code(v) -> int:
    """Contract §3 (v2): head offset channel (int16, centre offset from the cell centre in px) ->
    3-bit packet code d = clamp(v, -4, 3) + 4, decoded centre = 8*cell + d."""
    return int(np.clip(int(v), -OFS_CENTRE, 7 - OFS_CENTRE)) + OFS_CENTRE


def peaks(head: np.ndarray, thresh: int, pkt: int | None = None):
    """Contract §3. head: (12|14,Hg,Wg). Returns list of dicts in raster order.
    pkt (packet version, default default_pkt(head)) sets the w/h clamp (v1 0..1023, v2 0..511) and, for v2,
    adds dx, dy (offset codes 0..7, OFS_CENTRE for a 12-channel head)."""
    pkt = default_pkt(head) if pkt is None else pkt
    assert pkt in (PKT_V1, PKT_V2)
    whmax = WH_MAX[pkt]
    has_ofs = head.shape[0] >= HEAD_V2
    logits = head[:NUM_CLASSES]
    cls = np.argmax(logits, axis=0)  # numpy argmax returns first max -> smallest index on ties
    score = np.take_along_axis(logits, cls[None], axis=0)[0]
    hg, wg = score.shape
    dets = []
    for r in range(hg):
        for c in range(wg):
            s = score[r, c]
            if not s > thresh:
                continue
            ok = True
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    if dr == 0 and dc == 0:
                        continue
                    rr, cc = r + dr, c + dc
                    if not (0 <= rr < hg and 0 <= cc < wg):
                        continue
                    earlier = (dr < 0) or (dr == 0 and dc < 0)
                    n = score[rr, cc]
                    if (earlier and not n < s) or ((not earlier) and not n <= s):
                        ok = False
            if ok:
                d = dict(cell_y=r, cell_x=c, cls=int(cls[r, c]), score=int(s),
                         w=int(np.clip(head[10, r, c], 0, whmax)),
                         h=int(np.clip(head[11, r, c], 0, whmax)))
                if pkt == PKT_V2:
                    d["dx"] = offset_code(head[12, r, c]) if has_ofs else OFS_CENTRE
                    d["dy"] = offset_code(head[13, r, c]) if has_ofs else OFS_CENTRE
                dets.append(d)
    return dets


def det_centre(d: dict):
    """Decoded box centre in input pixels (continuous coordinates, pixel i covers [i, i+1)):
    v2 (dx/dy present): (8*cell_x + dx, 8*cell_y + dy); v1: cell centre (8c+4, 8r+4)."""
    return 8 * d["cell_x"] + d.get("dx", OFS_CENTRE), 8 * d["cell_y"] + d.get("dy", OFS_CENTRE)


# ----------------------------------------------------------------------------- packets
# contract §4.4. v1 (legacy, nano):  det    [63:62]=01 | frame_id 10 | cell_y 6 | cell_x 6 | class 4 | score 16 | w 10 | h 10
#                                    footer [63:62]=10 | frame_id 10 | det_count 16 | flags 4 | [31:0] = 0
#                v2 (v2.2):          det    [63:62]=11 | ver 2 (=2) | ftag 4 (frame_id[3:0]) | cell_y 6 | cell_x 6 | class 4 |
#                                           score 16 | dx 3 | dy 3 | w 9 | h 9
#                                    footer [63:62]=10 | frame_id 10 | det_count 16 | flags 4 | ver 4 (=2) | [27:0] = 0
# A v1 decoder rejects every v2 detection beat (type 11 is not a v1 type) and every v2 footer (reserved bits
# [31:0] must be 0 in v1). decode_beat(v, pkt=None) accepts both versions and rejects unknown ones.
TYPE_DET_V1, TYPE_FOOTER, TYPE_DET_V2 = 0b01, 0b10, 0b11


class PacketError(ValueError):
    """A 64-bit m_axis_det beat that the selected decoder does not accept."""


def det_beat(frame_id: int, d: dict, pkt: int = PKT_V1) -> int:
    """Pack one detection beat (contract §4.4). frame_id is mod 1024 by definition (v2: only its low 4 bits,
    the frame tag, are sent; the footer carries the full id); every other field must fit its width -- a value
    that does not fit is a contract violation (e.g. an image taller than 512 rows would need cell_y >= 64),
    never silently truncated."""
    assert 0 <= d["cell_y"] < 64, f"cell_y {d['cell_y']} does not fit 6 bits (H <= 512, contract §4.1)"
    assert 0 <= d["cell_x"] < 64, f"cell_x {d['cell_x']} does not fit 6 bits"
    assert 0 <= d["cls"] < 16, f"class {d['cls']} does not fit 4 bits"
    assert -32768 <= d["score"] <= 32767, f"score {d['score']} is not int16"
    if pkt == PKT_V1:
        assert 0 <= d["w"] <= 1023 and 0 <= d["h"] <= 1023, "w/h must be clamped to 0..1023"
        assert "dx" not in d and "dy" not in d, "a v1 packet cannot carry a centre offset"
        return ((TYPE_DET_V1 << 62) | ((frame_id & 0x3FF) << 52) | (d["cell_y"] << 46)
                | (d["cell_x"] << 40) | (d["cls"] << 36)
                | ((d["score"] & 0xFFFF) << 20) | (d["w"] << 10) | d["h"])
    assert pkt == PKT_V2, f"unknown packet version {pkt}"
    assert 0 <= d["w"] <= 511 and 0 <= d["h"] <= 511, "v2: w/h must be clamped to 0..511"
    dx, dy = d.get("dx", OFS_CENTRE), d.get("dy", OFS_CENTRE)
    assert 0 <= dx <= 7 and 0 <= dy <= 7, "v2: dx/dy are 3-bit codes"
    return ((TYPE_DET_V2 << 62) | (PKT_V2 << 60) | ((frame_id & 0xF) << 56) | (d["cell_y"] << 50)
            | (d["cell_x"] << 44) | (d["cls"] << 40) | ((d["score"] & 0xFFFF) << 24)
            | (dx << 21) | (dy << 18) | (d["w"] << 9) | d["h"])


def footer_beat(frame_id: int, det_count: int, dropped: bool, pkt: int = PKT_V1) -> int:
    assert 0 <= det_count < (1 << 16), f"det_count {det_count} does not fit 16 bits"
    assert pkt in (PKT_V1, PKT_V2), f"unknown packet version {pkt}"
    return ((TYPE_FOOTER << 62) | ((frame_id & 0x3FF) << 52) | (det_count << 36)
            | ((1 if dropped else 0) << 32) | ((pkt if pkt != PKT_V1 else 0) << 28))


def _s16(v):
    return v - 65536 if v & 0x8000 else v


def decode_beat_v1(v: int) -> dict:
    """The legacy (v1) decoder, strict: every beat that is not a v1 detection or a v1 footer raises
    PacketError -- in particular every v2 beat (detection type 11; footer with a non-zero version in the
    reserved bits [31:0]). (Up to v2.1 this function returned {"type": "bad"} for an unknown type and ignored
    the reserved footer bits; see reports/packet_v2_changes.md.)"""
    t = (v >> 62) & 3
    if t == TYPE_DET_V1:
        return dict(type="det", pkt=PKT_V1, frame_id=(v >> 52) & 0x3FF, cell_y=(v >> 46) & 0x3F,
                    cell_x=(v >> 40) & 0x3F, cls=(v >> 36) & 0xF,
                    score=_s16((v >> 20) & 0xFFFF), w=(v >> 10) & 0x3FF, h=v & 0x3FF)
    if t == TYPE_FOOTER:
        if v & 0xFFFFFFFF:
            raise PacketError(f"v1 decoder: footer 0x{v:016x} has non-zero reserved bits [31:0] "
                              f"(packet format version {(v >> 28) & 0xF}?)")
        if (v >> 33) & 7:
            raise PacketError(f"v1 decoder: footer 0x{v:016x} has non-zero reserved flag bits")
        return dict(type="footer", pkt=PKT_V1, frame_id=(v >> 52) & 0x3FF, det_count=(v >> 36) & 0xFFFF,
                    dropped=bool((v >> 32) & 1))
    raise PacketError(f"v1 decoder: beat 0x{v:016x} has type {t:02b}, not a v1 detection (01) or footer (10)"
                      + (" -- this is a v2 detection beat" if t == TYPE_DET_V2 else ""))


def decode_beat_v2(v: int) -> dict:
    """v2 decoder: v2 detection beats and v2 footers only (strict)."""
    t = (v >> 62) & 3
    if t == TYPE_DET_V2:
        ver = (v >> 60) & 3
        if ver != PKT_V2:
            raise PacketError(f"detection beat 0x{v:016x}: unknown packet version {ver}")
        return dict(type="det", pkt=PKT_V2, ftag=(v >> 56) & 0xF, cell_y=(v >> 50) & 0x3F,
                    cell_x=(v >> 44) & 0x3F, cls=(v >> 40) & 0xF, score=_s16((v >> 24) & 0xFFFF),
                    dx=(v >> 21) & 7, dy=(v >> 18) & 7, w=(v >> 9) & 0x1FF, h=v & 0x1FF)
    if t == TYPE_FOOTER:
        ver = (v >> 28) & 0xF
        if ver != PKT_V2 or (v & 0x0FFFFFFF) or ((v >> 33) & 7):
            raise PacketError(f"v2 decoder: footer 0x{v:016x} has version {ver} / non-zero reserved bits")
        return dict(type="footer", pkt=PKT_V2, frame_id=(v >> 52) & 0x3FF, det_count=(v >> 36) & 0xFFFF,
                    dropped=bool((v >> 32) & 1))
    raise PacketError(f"v2 decoder: beat 0x{v:016x} has type {t:02b}, not a v2 detection (11) or footer (10)")


def decode_beat(v: int, pkt: int | None = None) -> dict:
    """Decode one m_axis_det beat. pkt = 1 or 2: that version only (strict); pkt = None: either version,
    told apart by the type code (detections) / version field (footers); unknown types or versions raise
    PacketError. The returned dict has key pkt."""
    if pkt == PKT_V1:
        return decode_beat_v1(v)
    if pkt == PKT_V2:
        return decode_beat_v2(v)
    assert pkt is None, f"unknown packet version {pkt}"
    t = (v >> 62) & 3
    if t == TYPE_DET_V1:
        return decode_beat_v1(v)
    if t == TYPE_DET_V2:
        return decode_beat_v2(v)
    if t == TYPE_FOOTER:
        ver = (v >> 28) & 0xF
        if ver == 0:
            return decode_beat_v1(v)
        if ver == PKT_V2:
            return decode_beat_v2(v)
        raise PacketError(f"footer 0x{v:016x}: unknown packet version {ver}")
    raise PacketError(f"beat 0x{v:016x}: type 00 is not a packet type")


def decode_stream(beats, pkt: int | None = None):
    """Decode a whole m_axis_det stream [(tdata, tlast), ...] into frames
    [dict(frame_id, dropped, dets=[...])]. Checks: TLAST exactly on footers, det_count, one packet version
    for the whole stream (pkt: required version, None = the first beat's), v2 frame tag = footer
    frame_id[3:0]. Raises PacketError on any violation."""
    frames, cur, ver = [], [], pkt
    for tdata, tlast in beats:
        b = decode_beat(int(tdata), ver)
        ver = b["pkt"] if ver is None else ver
        if (b["type"] == "footer") != bool(tlast):
            raise PacketError(f"TLAST={int(tlast)} on a {b['type']} beat 0x{int(tdata):016x}")
        if b["type"] == "det":
            cur.append(b)
            continue
        if b["det_count"] != len(cur):
            raise PacketError(f"frame {b['frame_id']}: footer det_count {b['det_count']} != {len(cur)} beats")
        for d in cur:
            if d["pkt"] == PKT_V2 and d["ftag"] != (b["frame_id"] & 0xF):
                raise PacketError(f"frame {b['frame_id']}: detection frame tag {d['ftag']} does not match")
            d["frame_id"] = b["frame_id"]
        frames.append(dict(frame_id=b["frame_id"], dropped=b["dropped"], pkt=b["pkt"], dets=cur))
        cur = []
    return frames


def decode_beats(words, pkt: int | None = None):
    """Decode a list of m_axis_det tdata words (one dict per beat, same order). Detection beats get the
    frame_id of the footer that follows them (v2 beats carry only the 4-bit frame tag; it is checked against
    that footer, a v1 frame_id must equal it). Beats after the last footer keep frame_id None (v2)."""
    out, ver = [], pkt
    for w in words:
        b = decode_beat(int(w), ver)
        ver = b["pkt"] if ver is None else ver
        out.append(b)
    fid = None
    for b in reversed(out):
        if b["type"] == "footer":
            fid = b["frame_id"]
        elif b["pkt"] == PKT_V2:
            if fid is not None and (fid & 0xF) != b["ftag"]:
                raise PacketError(f"detection frame tag {b['ftag']} does not match the next footer {fid}")
            b["frame_id"] = fid
        elif fid is not None and fid != b["frame_id"]:
            raise PacketError(f"detection frame_id {b['frame_id']} does not match the next footer {fid}")
    return out


def frame_beats(frame_id: int, head: np.ndarray, thresh: int, dropped: bool = False, pkt: int | None = None):
    """Expected (tdata, tlast) list for one frame (pkt: packet version, default default_pkt(head))."""
    pkt = default_pkt(head) if pkt is None else pkt
    ds = peaks(head, thresh, pkt)
    out = [(det_beat(frame_id, d, pkt), 0) for d in ds]
    out.append((footer_beat(frame_id, len(ds), dropped, pkt), 1))
    return out


# ----------------------------------------------------------------------------- video overlay (§4.6)
HMAX_HALF = 32  # default drawing clamp of the box half-size (generator --hmax-half)
# fixed class palette (R, G, B); class indices >= 10 cannot occur (argmax of 10 logits) -> white
PALETTE = [(230, 25, 75), (60, 180, 75), (255, 225, 25), (0, 130, 200), (245, 130, 48),
           (145, 30, 180), (70, 240, 240), (240, 50, 230), (210, 245, 60), (250, 190, 212)]


def overlay_box(d: dict, hmax_half: int = HMAX_HALF):
    """Drawn rectangle of one detection (contract §4.6): (x0, y0, x1, y1) inclusive, unclipped. Centre =
    the decoded packet centre det_centre(d): (8c + dx, 8r + dy) for v2, the cell centre (8c+4, 8r+4) for v1."""
    cx, cy = det_centre(d)
    hw, hh = min(d["w"] // 2, hmax_half), min(d["h"] // 2, hmax_half)
    return cx - hw, cy - hh, cx + hw, cy + hh


def overlay_frame(img: np.ndarray, dets, hmax_half: int = HMAX_HALF) -> np.ndarray:
    """Contract §4.6: annotated RGB frame (H, W, 3) uint8 of the grey frame `img` (H, W) with the
    1-px outlines of `dets` (list of dicts with cell_x, cell_y, cls, w, h [, dx, dy], in raster order as
    emitted by peaks()). Detections are painted in list order, so where outlines overlap the
    later detection wins. Outline pixels outside the frame are not drawn (no edge at the border)."""
    H, W = img.shape
    out = np.repeat(img.astype(np.uint8)[:, :, None], 3, axis=2)
    for d in dets:
        col = PALETTE[d["cls"]] if 0 <= d["cls"] < len(PALETTE) else (255, 255, 255)
        x0, y0, x1, y1 = overlay_box(d, hmax_half)
        xa, xb = max(x0, 0), min(x1, W - 1)
        ya, yb = max(y0, 0), min(y1, H - 1)
        for y in (y0, y1):
            if 0 <= y < H and xa <= xb:
                out[y, xa:xb + 1] = col
        for x in (x0, x1):
            if 0 <= x < W and ya <= yb:
                out[ya:yb + 1, x] = col
    return out


def overlay_tdata(rgb: np.ndarray) -> np.ndarray:
    """Pack an (H, W, 3) RGB frame into UG934 24-bit TDATA words: [7:0]=G, [15:8]=B, [23:16]=R."""
    r, g, b = (rgb[..., i].astype(np.uint32) for i in range(3))
    return (r << 16) | (b << 8) | g


# ----------------------------------------------------------------------------- stream-level model
def frames_from_stream(beats, W: int, H: int, pxbits: int = 8):
    """Model of sd_in_stage (contract §4.2).
    beats: iterable of (pixel, sof, eol). Returns (frames, n_err) where frames is a list of
    (img uint8 (H,W), dropped_flag). pxbits = 16 (PCB top, docs/pcb.md): pixels are 16-bit stream
    words {test, ref} and the images are uint16 (unpack_px16 splits them)."""
    pdt = np.uint8 if pxbits == 8 else np.uint16
    assert W % 8 == 0 and H % 8 == 0 and 16 <= W <= 512 and 16 <= H <= 512, \
        f"illegal frame size {W}x{H} (contract §4.1: multiples of 8, 16..MAX_W x 16..512)"
    frames = []
    n_err = 0
    img = None
    r = c = 0
    in_junk = False      # currently discarding pixels outside a frame (counted once per run)
    dropping = False     # after an error: discard until next SOF (no extra error counts)
    dropped = False

    def close(dr):
        nonlocal img
        frames.append((img, dr))
        img = None

    for (p, sof, eol) in beats:
        if img is not None:
            if sof and not (r == 0 and c == 0):
                # mid-frame SOF: zero-fill (already zero) and close, then start a new frame
                n_err += 1
                close(True)
            else:
                img[r, c] = p
                bad = (eol and c != W - 1) or ((not eol) and c == W - 1)
                if bad:
                    n_err += 1
                    close(True)
                    dropping = True
                    continue
                c += 1
                if c == W:
                    c = 0
                    r += 1
                    if r == H:
                        close(False)
                continue
        # no open frame
        if sof:
            img = np.zeros((H, W), pdt)
            r = c = 0
            in_junk = False
            dropping = False
            img[r, c] = p
            bad = (eol and c != W - 1) or ((not eol) and c == W - 1)
            if bad:
                n_err += 1
                close(True)
                dropping = True
                continue
            c += 1
            if c == W:
                c = 0; r += 1
                if r == H:
                    close(False)
            continue
        if dropping:
            continue
        if not in_junk:
            n_err += 1
            in_junk = True
    return frames, n_err


def expected_output(beats, model, W, H, thresh, pxbits: int = 8, pkt: int | None = None):
    """Full expected m_axis_det stream for an input beat stream (frames still open at the end
    of the stream are not included). pkt: packet version of the top (default: default_pkt of the head)."""
    frames, n_err = frames_from_stream(beats, W, H, pxbits)
    out = []
    heads = []
    for fid, (img, dropped) in enumerate(frames):
        head = run_network(img if pxbits == 8 else unpack_px16(img), model)
        heads.append(head)
        out += frame_beats(fid, head, thresh, dropped, pkt)
    return out, heads, n_err


# ----------------------------------------------------------------------------- random models
def random_model(seed: int, cout_scale: float = 1.0, layers=None) -> dict:
    """Random but 'well-behaved' integer model for hardware tests (activations neither all 0 nor
    all saturated). Not a trained network. `layers` (default LAYERS) selects the architecture;
    a non-default one is stored as `arch`."""
    rng = np.random.default_rng(seed)
    m = {}
    if layers is not None and layers != LAYERS:
        m["arch"] = arch_array(layers)
    for i, (name, cin, cout, k, pool, kind) in enumerate(layers or LAYERS, start=1):
        w = rng.integers(-7, 8, size=(cout, cin, k, k)).astype(np.int8)
        m[f"w{i}"] = w
        m[f"b{i}"] = rng.integers(-2000, 2000, size=cout).astype(np.int32)
        m[f"m{i}"] = rng.integers(16384, 65536, size=cout).astype(np.int64)
        # choose shift so typical outputs are O(64): acc std ~ sqrt(cin*k*k)*4*64
        fan = cin * k * k
        std = np.sqrt(fan) * 4.3 * (90 if i == 1 else 40)
        target = 60 if kind == "u8" else 2000
        s = int(np.clip(np.round(np.log2(std * 40000 / target)), 1, 47))
        m[f"s{i}"] = np.full(cout, s, np.int64)
        if kind == "s16" and cout >= HEAD_V2:
            # offset channels (v2.2): outputs O(4) instead of O(2000), so the packet codes 0..7 are all
            # exercised (not only the clamped 0 / 7)
            # and the weights are antisymmetric over the input channels (w[c, cin/2:] = -w[c, :cin/2]) so the
            # output is centred near 0
            m[f"s{i}"][NUM_CLASSES + 2:] = min(47, s + 9)
            m[f"b{i}"][NUM_CLASSES + 2:] //= 64
            w[NUM_CLASSES + 2:, cin // 2:] = -w[NUM_CLASSES + 2:, :cin - cin // 2][:, :cin // 2]
    return m


def save_model(path, model):
    np.savez(path, **{k: np.asarray(v) for k, v in model.items()})


def load_model(path):
    z = np.load(path)
    return {k: z[k] for k in z.files}
