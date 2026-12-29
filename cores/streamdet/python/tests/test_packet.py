"""Packet format v1 / v2 (docs/contract.md §4.4): old-decoder rejection, new-decoder round trip.

  PYTHONPATH=python python3 -m pytest -q python/tests          (or: make test-py)

`legacy_decode_beat_v21` below is the decoder of v2.1 (golden.decode_beat at git tag v2.1, copied
verbatim) -- what a consumer written against the v1 contract does with v2 beats.
"""
from __future__ import annotations

import numpy as np
import pytest

from streamdet import golden as G


# ----------------------------------------------------------------------------- the v2.1 decoder, verbatim
def legacy_decode_beat_v21(v: int) -> dict:
    t = (v >> 62) & 3
    if t == 1:
        sc = (v >> 20) & 0xFFFF
        return dict(type="det", frame_id=(v >> 52) & 0x3FF, cell_y=(v >> 46) & 0x3F,
                    cell_x=(v >> 40) & 0x3F, cls=(v >> 36) & 0xF,
                    score=sc - 65536 if sc & 0x8000 else sc, w=(v >> 10) & 0x3FF, h=v & 0x3FF)
    if t == 2:
        return dict(type="footer", frame_id=(v >> 52) & 0x3FF, det_count=(v >> 36) & 0xFFFF,
                    dropped=bool((v >> 32) & 1))
    return dict(type="bad", raw=v)


def rand_det(rng, pkt):
    d = dict(cell_y=int(rng.integers(0, 64)), cell_x=int(rng.integers(0, 64)), cls=int(rng.integers(0, 16)),
             score=int(rng.integers(-32768, 32768)),
             w=int(rng.integers(0, G.WH_MAX[pkt] + 1)), h=int(rng.integers(0, G.WH_MAX[pkt] + 1)))
    if pkt == G.PKT_V2:
        d["dx"], d["dy"] = int(rng.integers(0, 8)), int(rng.integers(0, 8))
    return d


EDGE_DETS = [dict(cell_y=0, cell_x=0, cls=0, score=-32768, w=0, h=0, dx=0, dy=0),
             dict(cell_y=63, cell_x=63, cls=15, score=32767, w=511, h=511, dx=7, dy=7),
             dict(cell_y=63, cell_x=0, cls=9, score=-1, w=1, h=510, dx=4, dy=4)]
FIELDS = ("cell_y", "cell_x", "cls", "score", "w", "h")


# ----------------------------------------------------------------------------- old decoder rejects v2
def v2_stream(rng, n_frames=50):
    words = []
    for fid in range(n_frames):
        k = int(rng.integers(0, 6))
        for _ in range(k):
            words.append(G.det_beat(fid, rand_det(rng, G.PKT_V2), G.PKT_V2))
        words.append(G.footer_beat(fid, k, bool(rng.integers(0, 2)), G.PKT_V2))
    return words


def test_strict_v1_decoder_raises_on_every_v2_beat():
    rng = np.random.default_rng(1)
    words = v2_stream(rng) + [G.det_beat(0, d, G.PKT_V2) for d in EDGE_DETS] + \
        [G.footer_beat(f, c, dr, G.PKT_V2) for f in (0, 1023) for c in (0, 65535) for dr in (False, True)]
    for w in words:
        with pytest.raises(G.PacketError):
            G.decode_beat(w, pkt=G.PKT_V1)
        with pytest.raises(G.PacketError):
            G.decode_beat_v1(w)


def test_legacy_v21_decoder_never_misreads_a_v2_detection():
    """The decoder shipped up to v2.1 returns {"type": "bad"} for every v2 detection beat (type 11): it cannot
    silently produce a wrong detection. A v2 footer has the v1 footer layout (frame_id, det_count, DROPPED in the
    same bits; the version sits in bits v1 defines as 0) and decodes to the same values."""
    rng = np.random.default_rng(2)
    n_det = 0
    for w in v2_stream(rng, 200):
        old, new = legacy_decode_beat_v21(w), G.decode_beat(w)
        if new["type"] == "det":
            n_det += 1
            assert old["type"] == "bad"
        else:
            assert old["type"] == "footer"
            assert {k: old[k] for k in ("frame_id", "det_count", "dropped")} == \
                   {k: new[k] for k in ("frame_id", "det_count", "dropped")}
    assert n_det > 100


def test_strict_v2_decoder_raises_on_v1_beats():
    rng = np.random.default_rng(3)
    for _ in range(200):
        for w in (G.det_beat(int(rng.integers(0, 1024)), rand_det(rng, G.PKT_V1), G.PKT_V1),
                  G.footer_beat(int(rng.integers(0, 1024)), int(rng.integers(0, 100)), False, G.PKT_V1)):
            with pytest.raises(G.PacketError):
                G.decode_beat(w, pkt=G.PKT_V2)


# ----------------------------------------------------------------------------- new decoder round trips
@pytest.mark.parametrize("pkt", [G.PKT_V1, G.PKT_V2])
def test_round_trip(pkt):
    rng = np.random.default_rng(10 + pkt)
    dets = [rand_det(rng, pkt) for _ in range(3000)]
    if pkt == G.PKT_V2:
        dets += EDGE_DETS
    for d in dets:
        fid = int(rng.integers(0, 1024))
        w = G.det_beat(fid, d, pkt)
        assert 0 <= w < (1 << 64)
        for dec in (G.decode_beat(w), G.decode_beat(w, pkt)):     # auto-detect and strict
            assert dec["type"] == "det" and dec["pkt"] == pkt
            assert all(dec[k] == d[k] for k in FIELDS)
            if pkt == G.PKT_V2:
                assert (dec["dx"], dec["dy"]) == (d["dx"], d["dy"]) and dec["ftag"] == fid & 0xF
            else:
                assert dec["frame_id"] == fid
    for fid in (0, 1, 15, 16, 1023):
        for cnt in (0, 1, 65535):
            for dr in (False, True):
                w = G.footer_beat(fid, cnt, dr, pkt)
                dec = G.decode_beat(w)
                assert (dec["type"], dec["pkt"], dec["frame_id"], dec["det_count"], dec["dropped"]) == \
                       ("footer", pkt, fid, cnt, dr)


def test_v2_layout_bits():
    """Bit positions of contract §4.4 (v2)."""
    d = dict(cell_y=0b101010, cell_x=0b010101, cls=0b1001, score=-2, w=0b100000001, h=0b011111110, dx=5, dy=2)
    w = G.det_beat(0x3A7, d, G.PKT_V2)
    assert w >> 62 == 0b11 and (w >> 60) & 3 == 2 and (w >> 56) & 0xF == 0x7
    assert (w >> 50) & 0x3F == d["cell_y"] and (w >> 44) & 0x3F == d["cell_x"] and (w >> 40) & 0xF == d["cls"]
    assert (w >> 24) & 0xFFFF == 0xFFFE and (w >> 21) & 7 == 5 and (w >> 18) & 7 == 2
    assert (w >> 9) & 0x1FF == d["w"] and w & 0x1FF == d["h"]
    f = G.footer_beat(0x3A7, 12, True, G.PKT_V2)
    assert f == (0b10 << 62) | (0x3A7 << 52) | (12 << 36) | (1 << 32) | (2 << 28)
    assert G.footer_beat(0x3A7, 12, True, G.PKT_V1) == f & ~(0xF << 28)


def test_unknown_versions_and_types_rejected():
    d = G.det_beat(5, EDGE_DETS[1], G.PKT_V2)
    for ver in (0, 1, 3):
        bad = (d & ~(3 << 60)) | (ver << 60)
        for pkt in (None, G.PKT_V2, G.PKT_V1):
            with pytest.raises(G.PacketError):
                G.decode_beat(bad, pkt)
    f = G.footer_beat(5, 3, False, G.PKT_V2)
    for ver in [1] + list(range(3, 16)):
        bad = (f & ~(0xF << 28)) | (ver << 28)
        for pkt in (None, G.PKT_V2, G.PKT_V1):
            with pytest.raises(G.PacketError):
                G.decode_beat(bad, pkt)
    for bad in (f | 1, f | (1 << 27), f | (1 << 33)):            # reserved footer bits
        for pkt in (None, G.PKT_V2):
            with pytest.raises(G.PacketError):
                G.decode_beat(bad, pkt)
    for bad in (0, 0x3FFF_FFFF_FFFF_FFFF):                       # type 00
        for pkt in (None, G.PKT_V1, G.PKT_V2):
            with pytest.raises(G.PacketError):
                G.decode_beat(bad, pkt)
    with pytest.raises(AssertionError):
        G.decode_beat(d, pkt=3)


def test_random_words_canonical():
    """Every 64-bit word the auto-detecting decoder accepts re-encodes to itself (no two encodings of one
    detection, nothing ignored)."""
    rng = np.random.default_rng(7)
    acc = 0
    for _ in range(20000):
        w = int(rng.integers(0, 1 << 63)) * 2 + int(rng.integers(0, 2))
        if rng.random() < 0.3:          # make footers with valid version/reserved bits likely
            w = (w & ~((1 << 62) - 1) & ~0xFFFFFFFF) | (0b10 << 62) | (w & (0x3FF << 52)) | (w & (0xFFFF << 36)) \
                | (w & (1 << 32)) | (int(rng.choice([0, 2])) << 28)
            w &= ~(3 << 62)
            w |= 0b10 << 62
        try:
            b = G.decode_beat(w)
        except G.PacketError:
            continue
        acc += 1
        if b["type"] == "det" and b["pkt"] == G.PKT_V2:
            assert G.det_beat(b["ftag"], b, G.PKT_V2) == w
        elif b["type"] == "det":
            assert G.det_beat(b["frame_id"], b, G.PKT_V1) == w
        else:
            assert G.footer_beat(b["frame_id"], b["det_count"], b["dropped"], b["pkt"]) == w
    assert acc > 1000


def test_decoders_never_assert_on_any_word():
    """Unvalidated input must give PacketError (or a decode), never an AssertionError or a crash."""
    rng = np.random.default_rng(8)
    for _ in range(5000):
        w = int(rng.integers(0, 1 << 63)) * 2 + int(rng.integers(0, 2))
        for pkt in (None, G.PKT_V1, G.PKT_V2):
            try:
                G.decode_beat(w, pkt)
            except G.PacketError:
                pass


# ----------------------------------------------------------------------------- stream level
def test_decode_stream_and_checks():
    rng = np.random.default_rng(4)
    for pkt in (G.PKT_V1, G.PKT_V2):
        frames, beats = [], []
        for fid in range(40):
            ds = [rand_det(rng, pkt) for _ in range(int(rng.integers(0, 5)))]
            dr = bool(rng.integers(0, 2))
            beats += [(G.det_beat(fid, d, pkt), 0) for d in ds] + [(G.footer_beat(fid, len(ds), dr, pkt), 1)]
            frames.append((fid, dr, ds))
        got = G.decode_stream(beats)
        assert [(f["frame_id"], f["dropped"], f["pkt"]) for f in got] == [(f, dr, pkt) for f, dr, _ in frames]
        for f, (fid, _dr, ds) in zip(got, frames):
            assert [{k: x[k] for k in FIELDS} for x in f["dets"]] == [{k: x[k] for k in FIELDS} for x in ds]
            assert all(x["frame_id"] == fid for x in f["dets"])
        flat = G.decode_beats([w for w, _ in beats])
        assert [b.get("frame_id") for b in flat] == \
               [fid for fid, _dr, ds in frames for _ in range(len(ds) + 1)]
    # frame tag mismatch (v2), det_count mismatch, TLAST misuse, version mixing
    d = G.det_beat(3, EDGE_DETS[0], G.PKT_V2)
    with pytest.raises(G.PacketError):
        G.decode_stream([(d, 0), (G.footer_beat(4, 1, False, G.PKT_V2), 1)])
    with pytest.raises(G.PacketError):
        G.decode_stream([(d, 0), (G.footer_beat(3, 2, False, G.PKT_V2), 1)])
    with pytest.raises(G.PacketError):
        G.decode_stream([(d, 1)])
    with pytest.raises(G.PacketError):
        G.decode_stream([(d, 0), (G.footer_beat(3, 1, False, G.PKT_V1), 1)])
    with pytest.raises(G.PacketError):
        G.decode_stream([(G.footer_beat(3, 0, False, G.PKT_V1), 1), (G.footer_beat(4, 0, False, G.PKT_V2), 1)])


# ----------------------------------------------------------------------------- peaks / centre / overlay
def test_offset_code_and_centre():
    assert [G.offset_code(v) for v in (-32768, -5, -4, -3, -1, 0, 1, 3, 4, 32767)] == [0, 0, 0, 1, 3, 4, 5, 7, 7, 7]
    assert G.det_centre(dict(cell_x=2, cell_y=3)) == (20, 28)                  # v1: cell centre
    assert G.det_centre(dict(cell_x=2, cell_y=3, dx=0, dy=7)) == (16, 31)


def test_peaks_v2_fields():
    rng = np.random.default_rng(5)
    head = rng.integers(-3000, 3000, size=(G.HEAD_V2, 6, 7)).astype(np.int64)
    head[10:12] = rng.integers(-50, 1500, size=(2, 6, 7))
    head[12:14] = rng.integers(-9, 9, size=(2, 6, 7))
    d2 = G.peaks(head, -32768)
    d1 = G.peaks(head[:G.HEAD_V1], -32768)
    d21 = G.peaks(head[:G.HEAD_V1], -32768, G.PKT_V2)
    assert [(a["cell_y"], a["cell_x"], a["cls"], a["score"]) for a in d2] == \
           [(a["cell_y"], a["cell_x"], a["cls"], a["score"]) for a in d1]
    for a, b, c in zip(d2, d1, d21):
        r, cc = a["cell_y"], a["cell_x"]
        assert a["w"] == min(max(int(head[10, r, cc]), 0), 511) and b["w"] == min(max(int(head[10, r, cc]), 0), 1023)
        assert (a["dx"], a["dy"]) == (G.offset_code(head[12, r, cc]), G.offset_code(head[13, r, cc]))
        assert "dx" not in b and (c["dx"], c["dy"]) == (4, 4)
    beats = G.frame_beats(9, head, -32768)
    assert all((w >> 62) == 0b11 for w, last in beats if not last)
    assert G.decode_stream(beats)[0]["frame_id"] == 9


def test_overlay_uses_offset_centre():
    img = np.zeros((32, 32), np.uint8)
    d = dict(cell_x=1, cell_y=1, cls=0, score=1, w=6, h=4, dx=1, dy=6)       # centre (9, 14)
    rgb = G.overlay_frame(img, [d])
    ys, xs = np.nonzero(rgb.any(axis=2))
    assert (xs.min(), xs.max(), ys.min(), ys.max()) == (9 - 3, 9 + 3, 14 - 2, 14 + 2)
    d1 = {k: v for k, v in d.items() if k not in ("dx", "dy")}                 # v1 record: cell centre (12, 12)
    ys, xs = np.nonzero(G.overlay_frame(img, [d1]).any(axis=2))
    assert (xs.min(), xs.max(), ys.min(), ys.max()) == (12 - 3, 12 + 3, 12 - 2, 12 + 2)
