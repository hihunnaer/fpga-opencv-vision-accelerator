"""Cycle-free model of the whole FPGA front-end: gray frame -> m_axis_cand beats.

It composes athresh -> contours (TRUCO) -> approx/quad filter exactly as the RTL
does, including the documented overflow behaviour (MAX_CONTOURS, MAX_PTS).
"""
from dataclasses import dataclass, field
import numpy as np
from .athresh import adaptive_threshold
from .contours import trace_all
from .approx import QuadParams, quad_from_contour


@dataclass
class FrontendCfg:
    W: int
    H: int
    windows: tuple = (3, 13, 23)
    C: float = 7.0
    win_en: int = 0b111
    min_perim_rate: float = 0.03
    max_perim_rate: float = 4.0
    accuracy_rate: float = 0.03
    min_corner_rate: float = 0.05
    min_dist_border: int = 3
    max_contours: int = 1 << 30      # RTL parameter MAX_CONTOURS
    max_pts: int = 1 << 30           # RTL parameter MAX_PTS
    min_pix: int = None              # override CSR value (None -> from rate)
    max_pix: int = None


@dataclass
class Cand:
    win: int
    seq: int
    npts: int
    quad: list          # 4 (x,y) ints, approxPolyDP order
    near_border: bool


@dataclass
class FrameResult:
    cands: list = field(default_factory=list)     # per window discovery order, windows concatenated
    contours: list = field(default_factory=lambda: [0, 0, 0])
    ovf_contours: list = field(default_factory=lambda: [0, 0, 0])
    ovf_points: list = field(default_factory=lambda: [0, 0, 0])
    binaries: list = field(default_factory=list)
    stats: list = field(default_factory=list)
    reasons: list = field(default_factory=list)


def near_border(q, W, H, d):
    return any(x < d or y < d or x > W - 1 - d or y > H - 1 - d for x, y in q)


def run_frontend(gray, cfg: FrontendCfg, keep_binaries=False):
    gray = np.asarray(gray, np.uint8)
    H, W = gray.shape
    assert (W, H) == (cfg.W, cfg.H)
    qp = QuadParams(W, H, cfg.min_perim_rate, cfg.max_perim_rate, cfg.accuracy_rate, cfg.min_corner_rate)
    if cfg.min_pix is not None:
        qp.min_pix = cfg.min_pix
    if cfg.max_pix is not None:
        qp.max_pix = cfg.max_pix
    res = FrameResult()
    for wi, k in enumerate(cfg.windows):
        if not (cfg.win_en >> wi) & 1:
            res.binaries.append(None)
            res.stats.append(dict(steps=0, probes=0, pts=0))
            res.reasons.append({})
            continue
        b = adaptive_threshold(gray, k, cfg.C)
        if keep_binaries:
            res.binaries.append(b)
        tr = trace_all(b)
        cs = tr["contours"]
        if len(cs) >= cfg.max_contours:
            # RTL stops scanning as soon as the counter reaches MAX_CONTOURS (sticky flag).
            # Contract: flag=1 -> result MAY be incomplete (exactly MAX_CONTOURS contours also
            # sets it); flag=0 -> nothing was lost.
            res.ovf_contours[wi] = 1
            cs = cs[:cfg.max_contours]
        res.contours[wi] = len(cs)
        reasons = {}
        st = {}
        for seq, c in enumerate(cs):
            n = len(c)
            if n > cfg.max_pts:
                # points were dropped; the frame flag is only raised if the contour would
                # have passed the size filter (otherwise OpenCV rejects it anyway)
                if qp.min_pix <= n <= qp.max_pix:
                    res.ovf_points[wi] = 1
                reasons["ovf_pts"] = reasons.get("ovf_pts", 0) + 1
                continue
            status, q = quad_from_contour(c, qp, st)
            reasons[status] = reasons.get(status, 0) + 1
            if status == "ok":
                res.cands.append(Cand(wi, seq, n, q, near_border(q, W, H, cfg.min_dist_border)))
        res.stats.append(dict(steps=tr["steps"], probes=tr["probes"], pts=sum(len(c) for c in cs), **st))
        res.reasons.append(reasons)
    return res
