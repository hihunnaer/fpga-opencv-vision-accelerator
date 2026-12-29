"""v3 system golden: fbe_top_v3 = fbe_top_v2 (multi-scale ORB) + frame-to-frame cv2.BFMatcher-exact matcher
(docs/spec_v3.md section 2, rtl/fbe_top_v3.sv).

Output of one frame k (one TLAST, on the last beat):
  1. the v2 beats of the frame (golden_frame_v2: per-level records + NLEV footers, TLAST cleared),
  2. bfm_frame(train = valid descriptors of the previous frame k-1, query = valid descriptors of frame k,
     mode, ratio_en, num, den)  (model/bfm_golden.py): tag-3 records + footer, TLAST on the footer.
Descriptor index (query i / train j) = rank of a VALID record (header bit 59) in the v2 stream order of its
frame. Records of one level are in raster order; how the levels are interleaved is an implementation
choice of fbe_top_v2 (round-robin arbiter, timing dependent), so `expected_frame_v3` takes the level
sequence of the records as an argument (the testbench passes the RTL's; `None` = all of level 0, then
level 1, ...). Every record's content still comes from the golden.

Sequence state (train set of the next frame):
  * normal frame: its valid descriptors;
  * aborted v2 frame (E footers): its valid PREFIX (the records the RTL emitted, a prefix of the golden
    per level) -- unless the frame's ABORT_FLUSH is set, then the empty set;
  * ERR_CFG frame (E footers, no records): the empty set;
  * after rst_n, and for a frame with RESTART set: the frame itself is matched against the empty set.
The matcher config (mode, ratio_en, num, den, restart, abort_flush) is the one written before the frame's
SOF (captured at the SOF beat).
"""
import numpy as np

import bfm_golden as G
from fbe_golden_v2 import golden_frame_v2

HDR_TAG, FTR_TAGS = 0x2, (0xE, 0xF)


# ----------------------------------------------------------------------------- stream helpers
def split_v3(beats, nlev, strict=True):
    """Split one frame's v3 beats into (v2_beats, matcher_beats). The v2 part ends with the footer of
    level NLEV-1 (the NLEV-th footer). strict=False: return (v2 part, matcher part or []) for a
    truncated stream (reset), never raising."""
    beats = [int(b) for b in beats]
    i, nf, n = 0, 0, len(beats)
    while i < n:
        tag = beats[i] >> 60
        if tag == HDR_TAG:
            i += 5
        elif tag in FTR_TAGS:
            nf += 1
            i += 1
            if nf == nlev:
                return beats[:i], beats[i:]
        else:
            if strict:
                raise ValueError(f"unexpected v2 beat tag {tag:#x} at {i}")
            return beats[:i], []
    if strict:
        raise ValueError(f"only {nf} of {nlev} v2 footers")
    return beats, []


def records_v2(v2_beats):
    """Records of a v2 beat list in stream order: list of (level, x, y, score, valid, bin, words[4]).
    Incomplete trailing records are ignored."""
    out = []
    i = 0
    while i < len(v2_beats):
        b = int(v2_beats[i])
        if b >> 60 == HDR_TAG:
            if i + 5 > len(v2_beats):
                break
            out.append(((b >> 57) & 3, b & 0x7FF, (b >> 11) & 0x7FF, (b >> 22) & 0xFF, (b >> 59) & 1,
                        (b >> 52) & 0x1F, [int(w) for w in v2_beats[i + 1:i + 5]]))
            i += 5
        else:
            i += 1
    return out


def words_to_desc(words):
    """(n,4) 64-bit words -> (n,32) uint8 OpenCV descriptors (byte b = bits [8b+7:8b])."""
    w = np.asarray(words, dtype=np.uint64).reshape(-1, 4)
    return np.ascontiguousarray(w.astype("<u8")).view(np.uint8).reshape(-1, 32)


def valid_desc(v2_beats):
    """Valid descriptors of a v2 beat list in stream order: (desc (n,32) uint8, kps (n,3) level,x,y)."""
    r = [x for x in records_v2(v2_beats) if x[4]]
    desc = words_to_desc([x[6] for x in r]) if r else np.zeros((0, 32), np.uint8)
    kps = np.asarray([(x[0], x[1], x[2]) for x in r], np.int64).reshape(-1, 3)
    return desc, kps


def level_sequence(v2_beats):
    return [x[0] for x in records_v2(v2_beats)]


# ----------------------------------------------------------------------------- golden
def golden_v2_levels(img, nlev, t=20, nms=True, max_kp=(1 << 21) - 1, limit=1024):
    return golden_frame_v2(img, t=t, nms=nms, levels=nlev, max_kp=max_kp, limit=limit)


def merge_v2(gl, level_seq=None, counts=None):
    """Golden v2 beats (TLAST cleared) in the given record level order. gl = golden_frame_v2 output.
    counts: per-level record counts to use (prefix, aborted frame); footers are then NOT appended
    (the caller supplies the RTL's E footers)."""
    nlev = len(gl)
    recs = {L: [gl[L]["beats"][5 * k:5 * k + 5] for k in range(len(gl[L]["beats"]) // 5)] for L in range(nlev)}
    if counts is not None:
        recs = {L: recs[L][:counts.get(L, 0)] for L in range(nlev)}
    if level_seq is None:
        level_seq = [L for L in range(nlev) for _ in recs[L]]
    pos = {L: 0 for L in range(nlev)}
    out = []
    for L in level_seq:
        if L >= nlev or pos[L] >= len(recs[L]):
            raise ValueError(f"level sequence has more level-{L} records than the golden")
        out += recs[L][pos[L]]
        pos[L] += 1
    if any(pos[L] != len(recs[L]) for L in range(nlev)):
        raise ValueError(f"level sequence counts {pos} != golden {[len(recs[L]) for L in range(nlev)]}")
    if counts is None:
        out += [gl[L]["footer"] for L in range(nlev)]
    return out


def matcher_beats(train, query, cfg):
    """Expected matcher part (beats, tlast, mask) of one frame (bfm_frame)."""
    return G.bfm_frame(train, query, int(cfg.get("mode", 0)), int(bool(cfg.get("ratio_en", 0))),
                       int(cfg.get("num", 4)), int(cfg.get("den", 5)))


def expected_frame_v3(img, cfg, train, nlev=2, level_seq=None, gl=None):
    """Expected beats of one normal (non-aborted) frame.
    Returns dict(beats, tlast, mask, v2_beats, desc, kps, gl): beats = v2 part + matcher part,
    tlast = 1 on the last beat only, mask = per-beat compare mask (matcher footer cycle field masked)."""
    if gl is None:
        gl = golden_v2_levels(img, nlev, t=int(cfg.get("t", 20)), nms=bool(cfg.get("nms", True)),
                              max_kp=int(cfg.get("max_kp", (1 << 21) - 1)) & ((1 << 21) - 1),
                              limit=min(max(int(cfg.get("limit", 1024)) & 0xFFFFFFFF, 1), 1024))
    v2 = merge_v2(gl, level_seq)
    desc, kps = valid_desc(v2)
    mb, mt, mm = matcher_beats(train, desc, cfg)
    full = (1 << 64) - 1
    return dict(beats=v2 + mb, tlast=[0] * len(v2) + mt, mask=[full] * len(v2) + mm, v2_beats=v2,
                desc=desc, kps=kps, gl=gl)


def next_train(desc, aborted, cfg):
    """Train set the NEXT frame is matched against (before that frame's own RESTART)."""
    if aborted and cfg.get("abort_flush"):
        return np.zeros((0, 32), np.uint8)
    return desc


def golden_sequence_v3(frames, cfgs, nlev=2):
    """Pure-model expected stream of a sequence of normal frames (canonical level order: all level-0
    records, then level 1, ...; the RTL may interleave levels differently). Returns a list of per-frame
    expected_frame_v3 dicts."""
    train = np.zeros((0, 32), np.uint8)
    out = []
    for img, cfg in zip(frames, cfgs):
        if cfg.get("restart"):
            train = np.zeros((0, 32), np.uint8)
        e = expected_frame_v3(img, cfg, train, nlev)
        out.append(e)
        train = next_train(e["desc"], False, cfg)
    return out
