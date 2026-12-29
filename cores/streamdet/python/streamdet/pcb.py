"""Procedural PCB defect-inspection scenes: reference + test image pairs (stretch 6, docs/pcb.md).

No downloads. A random board layout (copper pour, SMD footprints, through-hole pads and vias with
drill holes, traces with 45/90 degree bends, parallel buses) is drawn on a 4x super-sampled canvas.
The **reference** is the golden board; the **test** image is the same layout with injected defects
(classes inspired by the public DeepPCB taxonomy, all generated here):

  0 open            trace cut through (gap 2..5 px)
  1 short           thin copper bridge from a trace to neighbouring copper of another net
  2 mousebite       2..4 small bites (radius 0.7..1.4 px, traces >= 2.4 px; variant "small") out of a trace edge
  3 spur            thin copper protrusion from a trace edge (does not reach other copper)
  4 copper          spurious isolated copper blob on bare substrate
  5 pinhole         small hole in a copper area (substrate visible)
  6 missing_hole    a via / THT pad whose drill hole is absent (copper filled)

Nuisance differences that are NOT defects (the detector must ignore them): misregistration of the
test image (sub-pixel shift, U[-1.5, 1.5] px per axis in 0.25 px steps), independent illumination
(gain / offset / gradient), sensor noise, blur and low-contrast dust specks on either image.

Image rendering (both images): substrate grey level U[25, 80] with a smooth texture, copper
+U[80, 150] above it with a smooth +-10 % variation, drill holes near black, anti-aliased edges
(area downsampling of the 4x canvas), Gaussian blur sigma U[0.3, 0.9], noise sigma U[1.5, 4.5].

GT box: bounding box of the changed copper (or of the missing drill hole) grown by MARGIN = 3 px per
side, at least MIN_BOX = 8 px wide/high (centred), in test-image coordinates; the centre is the box
centre. Defects are >= 24 px apart (no two in 3x3-neighbouring cells of the stride-8 grid, so the
class-agnostic NMS of contract §3 cannot merge them) and lie >= 3 px inside the image.

Data format (same keys as streamdet.data, build/data/pcb_*.npz):
  images (N, 2, H, W) uint8   channel 0 = reference, channel 1 = test
  cls (N, MAX_OBJ) int16 (-1 = none), box (N, MAX_OBJ, 4) int16 inclusive (x0, y0, x1, y1),
  ctr (N, MAX_OBJ, 2) float32 (cx, cy)

Sets (v2.1 clean protocol, reports/pcb.md "v2.1 clean protocol"): every pair i of a split is generated
from its own generator np.random.default_rng(SEED_BASE[split] + i); the seed ranges are disjoint by
construction (train 1,000,000.., val 2,000,000.., test 3,000,000.., hw 4,000,000..; every split has
< 1,000,000 pairs), so no pair can appear in two splits; `main` additionally checks that no image pair
(SHA-1 of the bytes) occurs twice within or across the generated splits and writes the seeds, sizes,
class counts and digests to build/data/<prefix>manifest.json.
  pcb_train  8000 pairs 128x128, 1..4 defects (the network is fully convolutional)
  pcb_val    1000 pairs 256x256, 0..8 defects (ALL model selection: generator variant, epochs /
                                              checkpoint, THRESH, baseline levels)
  pcb_test   1000 pairs 256x256, 0..8 defects (evaluated once, eval_pcb --final)
  pcb_hw       48 pairs 256x256, 0..8 defects (own seed range; RTL regression / demo only)

Generator variant (MOUSEBITE): 'large' (bite radius 0.9..1.6 px on traces >= 2.6 px, v2.0) or 'small'
(0.7..1.4 px on traces >= 2.4 px, the first S6 generator). The choice was re-made on pcb_val
(reports/pcb.md, decision log): "small" (the enlargement did not pass the pre-registered val rule).

  PYTHONPATH=python python3 -m streamdet.pcb [--variant small] [--prefix pcb_] [--splits train,val,test,hw]
"""
from __future__ import annotations

import argparse
import math
import os
import time

import cv2
import numpy as np

from . import data as D

CLASS_NAMES = ["open", "short", "mousebite", "spur", "copper", "pinhole", "missing_hole"]
NCLS = len(CLASS_NAMES)
MAX_OBJ = 10
MIN_DIST = 24.0
MARGIN = 3.0
MIN_BOX = 8.0
SS = 4            # super-sampling factor
PAD = 4           # layout margin (px) around the visible image (room for the misregistration shift)
GEN_VERSION = "v2.1"
# split -> (pairs, H, W, min defects, max defects); pair i uses default_rng(SEED_BASE[split] + i)
SETS = dict(train=(8000, 128, 128, 1, 4), val=(1000, 256, 256, 0, 8),
            test=(1000, 256, 256, 0, 8), hw=(48, 256, 256, 0, 8))
SEED_BASE = dict(train=1_000_000, val=2_000_000, test=3_000_000, hw=4_000_000)
SEED_RANGE = 1_000_000
# mousebite generator variants: (bite radius min, max, minimum trace width) in px
MOUSEBITE = dict(large=(0.9, 1.6, 2.6), small=(0.7, 1.4, 2.4))
DEFAULT_VARIANT = "small"


# --------------------------------------------------------------------------- drawing helpers
def _pt(p):
    return (int(round(p[0] * SS * 16)), int(round(p[1] * SS * 16)))


def _line(canvas, p0, p1, w, val):
    """Thick line with round caps on the super-sampled canvas (coordinates in layout px)."""
    a, b = _pt(p0), _pt(p1)
    t = max(1, int(round(w * SS)))
    cv2.line(canvas, a, b, val, t, cv2.LINE_8, shift=4)
    r = int(round(w * SS * 16 / 2))
    cv2.circle(canvas, a, r, val, -1, cv2.LINE_8, shift=4)
    cv2.circle(canvas, b, r, val, -1, cv2.LINE_8, shift=4)


def _disk(canvas, c, r, val):
    cv2.circle(canvas, _pt(c), max(1, int(round(r * SS * 16))), val, -1, cv2.LINE_8, shift=4)


def _poly(canvas, pts, val):
    p = np.round(np.asarray(pts, np.float64) * SS * 16).astype(np.int32)
    cv2.fillPoly(canvas, [p], val, cv2.LINE_8, shift=4)


def _rect_pts(c, hw, hh, ang=0.0):
    ca, sa = math.cos(ang), math.sin(ang)
    out = []
    for x, y in ((-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)):
        out.append((c[0] + x * ca - y * sa, c[1] + x * sa + y * ca))
    return out


# --------------------------------------------------------------------------- layout
class Board:
    """Layout in layout coordinates (visible image + PAD on every side)."""

    def __init__(self, rng, h, w):
        self.rng = rng
        self.H, self.W = h + 2 * PAD, w + 2 * PAD
        self.cu = np.zeros((self.H * SS, self.W * SS), np.float32)      # copper coverage (super-sampled)
        self.hole = np.zeros_like(self.cu)                               # drill holes
        self.lab = np.zeros((self.H, self.W), np.int32)                  # net id raster (1x, approximate)
        self.segs = []      # (p0, p1, width, net) straight trace segments
        self.drills = []    # (centre, pad radius, hole radius, net)
        self.net = 1
        self.clear = float(rng.uniform(2.5, 4.0))   # copper-copper clearance between nets (px)

    # ---- occupancy ----------------------------------------------------------------
    def _free(self, mask, net):
        """mask: bool (H, W) footprint of a new feature grown by the clearance."""
        v = self.lab[mask]
        return not np.any((v != 0) & (v != net))

    def _footprint(self, draw, grow):
        m = np.zeros((self.H, self.W), np.uint8)
        draw(m, grow)
        return m.astype(bool)

    def _commit_lab(self, draw, net):
        m = np.zeros((self.H, self.W), np.uint8)
        draw(m, 0.0)
        self.lab[m.astype(bool)] = net

    # ---- features -------------------------------------------------------------------
    def add_pour(self):
        rng = self.rng
        side = int(rng.integers(0, 4))
        d = float(rng.uniform(0.18, 0.35)) * (self.W if side in (0, 1) else self.H)
        if side == 0:
            pts = [(0, 0), (d, 0), (d, self.H), (0, self.H)]
        elif side == 1:
            pts = [(self.W - d, 0), (self.W, 0), (self.W, self.H), (self.W - d, self.H)]
        elif side == 2:
            pts = [(0, 0), (self.W, 0), (self.W, d), (0, d)]
        else:
            pts = [(0, self.H - d), (self.W, self.H - d), (self.W, self.H), (0, self.H)]
        net = self._new_net()
        _poly(self.cu, pts, 1.0)
        m = np.zeros((self.H, self.W), np.uint8)
        cv2.fillPoly(m, [np.round(np.array(pts)).astype(np.int32)], 1)
        self.lab[m.astype(bool)] = net
        # a few vias stitched into the pour
        for _ in range(int(rng.integers(0, 4))):
            c = (rng.uniform(4, self.W - 4), rng.uniform(4, self.H - 4))
            if self.lab[int(c[1]), int(c[0])] == net:
                ci = (int(c[0]), int(c[1]))
                if np.all(self.lab[max(0, ci[1] - 6):ci[1] + 7, max(0, ci[0] - 6):ci[0] + 7] == net):
                    hr = float(rng.uniform(1.4, 2.4))
                    self.drills.append((c, hr + 2.5, hr, net))

    def _new_net(self):
        self.net += 1
        return self.net

    def add_pad(self, c, kind, size, net=None):
        """kind 'rect' (size = (hw, hh)) or 'round' (size = radius, with drill)."""
        net = net or self._new_net()
        if kind == "rect":
            hw, hh = size
            fp = self._footprint(lambda m, g: cv2.fillPoly(
                m, [np.round(np.array(_rect_pts(c, hw + g, hh + g))).astype(np.int32)], 1), self.clear + 1)
            if not self._free(fp, net):
                return None
            _poly(self.cu, _rect_pts(c, hw, hh), 1.0)
            self._commit_lab(lambda m, g: cv2.fillPoly(
                m, [np.round(np.array(_rect_pts(c, hw, hh))).astype(np.int32)], 1), net)
        else:
            r = size
            fp = self._footprint(lambda m, g: cv2.circle(m, (int(round(c[0])), int(round(c[1]))),
                                                         int(round(r + g)), 1, -1), self.clear + 1)
            if not self._free(fp, net):
                return None
            _disk(self.cu, c, r, 1.0)
            self._commit_lab(lambda m, g: cv2.circle(m, (int(round(c[0])), int(round(c[1]))),
                                                     int(round(r)), 1, -1), net)
            hr = float(self.rng.uniform(0.35, 0.55)) * r
            self.drills.append((c, r, hr, net))
        return net

    def add_trace(self, start, ang, w, net, max_len, bends=2):
        """Trace from `start` heading `ang` (multiple of 45 deg); truncated at the first clearance
        violation / border. Returns the number of committed segments."""
        rng = self.rng
        p = np.array(start, np.float64)
        nseg = 0
        for k in range(bends + 1):
            L = float(rng.uniform(10, max_len))
            d = np.array([math.cos(ang), math.sin(ang)])
            step, got = 1.0, 0.0
            r = w / 2 + self.clear
            ri = int(math.ceil(r))
            first_free = (nseg == 0)
            while got < L:
                q = p + d * (got + step)
                if not (2 <= q[0] < self.W - 2 and 2 <= q[1] < self.H - 2):
                    break
                x, y = int(round(q[0])), int(round(q[1]))
                y0, y1, x0, x1 = max(0, y - ri), min(self.H, y + ri + 1), max(0, x - ri), min(self.W, x + ri + 1)
                yy, xx = np.mgrid[y0:y1, x0:x1]
                disk = (yy - q[1]) ** 2 + (xx - q[0]) ** 2 <= r * r
                v = self.lab[y0:y1, x0:x1][disk]
                if np.any((v != 0) & (v != net)):
                    break
                got += step
            if got < 6 or (got < 10 and not first_free):
                break
            got = max(0.0, got - 1.0)
            q = p + d * got
            _line(self.cu, p, q, w, 1.0)
            pc, qc = p.copy(), q.copy()
            self._commit_lab(lambda m, g: cv2.line(m, (int(round(pc[0])), int(round(pc[1]))),
                                                   (int(round(qc[0])), int(round(qc[1]))), 1,
                                                   max(1, int(round(w)))), net)
            self.segs.append((pc, qc, w, net))
            nseg += 1
            p = q
            ang += float(rng.choice([-1, 1])) * (math.pi / 4 if rng.random() < 0.6 else math.pi / 2)
        if nseg and self.rng.random() < 0.35:    # end in a via
            hr = float(rng.uniform(1.3, 2.2))
            pr = hr + float(rng.uniform(1.8, 3.0))
            if pr >= w / 2 + 0.5:
                fp = self._footprint(lambda m, g: cv2.circle(m, (int(round(p[0])), int(round(p[1]))),
                                                             int(round(pr + g)), 1, -1), self.clear)
                if self._free(fp, net):
                    _disk(self.cu, p, pr, 1.0)
                    self._commit_lab(lambda m, g: cv2.circle(m, (int(round(p[0])), int(round(p[1]))),
                                                             int(round(pr)), 1, -1), net)
                    self.drills.append((tuple(p), pr, hr, net))
        return nseg


def make_layout(rng, h, w):
    b = Board(rng, h, w)
    area = h * w / (128 * 128)
    if rng.random() < 0.45:
        b.add_pour()
    # SMD footprints: two facing rows of rectangular pads, each pad with an outgoing trace
    for _ in range(int(rng.integers(1, int(round(2 * area)) + 2))):
        vert = rng.random() < 0.5
        n = int(rng.integers(2, 7))
        pitch = float(rng.uniform(7, 11))
        hw, hh = float(rng.uniform(1.6, 2.6)), float(rng.uniform(3, 5))
        gap = float(rng.uniform(10, 22))
        cx, cy = rng.uniform(10, b.W - 10), rng.uniform(10, b.H - 10)
        for row in (-1, 1):
            for k in range(n):
                off = (k - (n - 1) / 2) * pitch
                if vert:
                    c, sz, out = (cx + row * gap / 2, cy + off), (hh, hw), (0.0 if row > 0 else math.pi)
                else:
                    c, sz, out = (cx + off, cy + row * gap / 2), (hw, hh), (math.pi / 2 if row > 0 else -math.pi / 2)
                net = b.add_pad(c, "rect", sz)
                if net and rng.random() < 0.85:
                    d = np.array([math.cos(out), math.sin(out)])
                    st = np.array(c) + d * (sz[1] if not vert else sz[0])
                    b.add_trace(st, out, float(rng.uniform(1.8, min(3.2, 2 * min(sz)))), net, 40 * math.sqrt(area))
    # through-hole pads with traces
    for _ in range(int(rng.integers(2, int(round(5 * area)) + 3))):
        c = (rng.uniform(6, b.W - 6), rng.uniform(6, b.H - 6))
        r = float(rng.uniform(3.5, 6.0))
        net = b.add_pad(c, "round", r)
        if net:
            for _k in range(int(rng.integers(0, 3))):
                ang = float(rng.integers(0, 8)) * math.pi / 4
                st = np.array(c) + r * np.array([math.cos(ang), math.sin(ang)])
                b.add_trace(st, ang, float(rng.uniform(1.8, 3.5)), net, 45 * math.sqrt(area))
    # parallel buses (dense neighbouring traces: where shorts happen)
    for _ in range(int(rng.integers(1, int(round(3 * area)) + 2))):
        n = int(rng.integers(2, 6))
        w = float(rng.uniform(1.8, 3.2))
        sp = w + b.clear + float(rng.uniform(1.0, 4.0))
        ang = float(rng.integers(0, 4)) * math.pi / 2
        nrm = np.array([-math.sin(ang), math.cos(ang)])
        s0 = np.array([rng.uniform(4, b.W - 4), rng.uniform(4, b.H - 4)])
        for k in range(n):
            st = s0 + nrm * k * sp
            if 2 <= st[0] < b.W - 2 and 2 <= st[1] < b.H - 2:
                b.add_trace(st, ang, w, b._new_net(), 60 * math.sqrt(area), bends=int(rng.integers(0, 3)))
    # loose traces
    for _ in range(int(rng.integers(2, int(round(6 * area)) + 3))):
        st = (rng.uniform(4, b.W - 4), rng.uniform(4, b.H - 4))
        b.add_trace(st, float(rng.integers(0, 8)) * math.pi / 4, float(rng.uniform(1.8, 3.6)), b._new_net(),
                    50 * math.sqrt(area))
    for (c, pr, hr, net) in b.drills:
        _disk(b.hole, c, hr, 1.0)
    return b


# --------------------------------------------------------------------------- defects
def _cu1x(cu):
    h, w = cu.shape[0] // SS, cu.shape[1] // SS
    return cv2.resize(cu, (w, h), interpolation=cv2.INTER_AREA)


def _diff_box(before, after):
    """Continuous bbox (layout px) of the super-sampled pixels that differ (> 0.5 change)."""
    ys, xs = np.nonzero(np.abs(after - before) > 0.5)
    if len(ys) == 0:
        return None
    return (xs.min() / SS, ys.min() / SS, (xs.max() + 1) / SS, (ys.max() + 1) / SS)


def _local(canvas, cx, cy, r):
    """Super-sampled window (slice tuple) around (cx, cy) +- r px."""
    H, W = canvas.shape
    y0, y1 = max(0, int((cy - r) * SS)), min(H, int((cy + r) * SS))
    x0, x1 = max(0, int((cx - r) * SS)), min(W, int((cx + r) * SS))
    return (slice(y0, y1), slice(x0, x1))


def _seg_point(rng, segs, wmin=0.0, lmin=8.0):
    cand = [s for s in segs if s[2] >= wmin and np.hypot(*(s[1] - s[0])) >= lmin]
    if not cand:
        return None
    p0, p1, w, net = cand[int(rng.integers(0, len(cand)))]
    t = float(rng.uniform(0.25, 0.75))
    d = (p1 - p0) / np.hypot(*(p1 - p0))
    return p0 + (p1 - p0) * t, d, np.array([-d[1], d[0]]), w, net


def inject(rng, b, cu, hole, cls, cu_ref1x, dist_cu, dist_bg, skip_drill, mb=MOUSEBITE[DEFAULT_VARIANT]):
    """Try to place one defect of class `cls` on the test canvases (in place).
    Returns (bbox layout px, centre) or None. skip_drill: set of drill indices (missing hole)."""
    if cls in (0, 1, 2, 3):
        sp = _seg_point(rng, b.segs, wmin=mb[2] if cls == 2 else 0.0)
        if sp is None:
            return None
        P, d, n, w, net = sp
        sl = _local(cu, P[0], P[1], 20)
        before = cu[sl].copy()
        if cls == 0:                                    # open: gap across the trace
            g = float(rng.uniform(2.0, 5.0))
            ang = math.atan2(d[1], d[0])
            _poly(cu, _rect_pts(P, g / 2, w / 2 + 0.75, ang), 0.0)
        elif cls == 1:                                  # short: bridge to the nearest other-net copper
            side = float(rng.choice([-1, 1]))
            hit = None
            for dd in np.arange(w / 2 + 1.0, w / 2 + 14.0, 0.5):
                q = P + n * side * dd
                x, y = int(round(q[0])), int(round(q[1]))
                if not (0 <= x < b.W and 0 <= y < b.H):
                    break
                v = b.lab[y, x]
                if v == net:
                    if dd > w / 2 + 1.5:
                        break
                    continue
                if v != 0:
                    hit = dd
                    break
            if hit is None or hit - w / 2 < 2.0:
                return None
            bw = float(rng.uniform(1.2, 2.6))
            _line(cu, P + n * side * (w / 2 - 0.5), P + n * side * (hit + 1.0), bw, 1.0)
        elif cls == 2:                                  # mousebite: bites out of one edge
            side = float(rng.choice([-1, 1]))
            nb = int(rng.integers(2, 5))
            rb = float(rng.uniform(mb[0], min(mb[1], w / 2 - 0.2)))
            sp2 = float(rng.uniform(1.6, 2.6)) * rb
            for k in range(nb):
                c = P + d * (k - (nb - 1) / 2) * sp2 + n * side * (w / 2)
                _disk(cu, c, rb, 0.0)
        else:                                           # spur: protrusion that stays clear of others
            side = float(rng.choice([-1, 1]))
            L = float(rng.uniform(3.0, 7.0))
            tip = P + n * side * (w / 2 + L)
            x, y = int(round(tip[0])), int(round(tip[1]))
            if not (0 <= x < b.W and 0 <= y < b.H) or dist_bg[y, x] < 2.5:
                return None
            bw = float(rng.uniform(1.2, 2.4))
            base = P + n * side * (w / 2 - 0.5)
            pts = [base + d * bw, base - d * bw, tip + d * bw * 0.25, tip - d * bw * 0.25]
            _poly(cu, [pts[0], pts[2], pts[3], pts[1]], 1.0)
        bb = _diff_box(before, cu[sl])
        if bb is None:
            return None
        oy, ox = sl[0].start / SS, sl[1].start / SS
        return (bb[0] + ox, bb[1] + oy, bb[2] + ox, bb[3] + oy)
    if cls in (4, 5):
        r = float(rng.uniform(2.0, 5.0)) if cls == 4 else float(rng.uniform(1.0, 2.2))
        dm = dist_bg if cls == 4 else dist_cu
        ok = np.argwhere(dm >= (r + 3.0 if cls == 4 else r + 1.5))
        if len(ok) == 0:
            return None
        y, x = ok[int(rng.integers(0, len(ok)))]
        c = (x + 0.5 + rng.uniform(-0.5, 0.5), y + 0.5 + rng.uniform(-0.5, 0.5))
        sl = _local(cu, c[0], c[1], r + 4)
        before = cu[sl].copy()
        if cls == 4:
            k = int(rng.integers(5, 9))
            a0 = rng.uniform(0, 2 * math.pi)
            pts = [(c[0] + r * rng.uniform(0.55, 1.0) * math.cos(a0 + 2 * math.pi * i / k),
                    c[1] + r * rng.uniform(0.55, 1.0) * math.sin(a0 + 2 * math.pi * i / k)) for i in range(k)]
            _poly(cu, pts, 1.0)
        else:
            _disk(cu, c, r, 0.0)
        bb = _diff_box(before, cu[sl])
        if bb is None:
            return None
        oy, ox = sl[0].start / SS, sl[1].start / SS
        return (bb[0] + ox, bb[1] + oy, bb[2] + ox, bb[3] + oy)
    if cls == 6:
        cand = [i for i in range(len(b.drills)) if i not in skip_drill]
        if not cand:
            return None
        i = cand[int(rng.integers(0, len(cand)))]
        c, pr, hr, net = b.drills[i]
        skip_drill.add(i)
        return (c[0] - hr, c[1] - hr, c[0] + hr, c[1] + hr)
    raise ValueError(cls)


# --------------------------------------------------------------------------- rendering
def _smooth(rng, h, w, g, amp):
    low = rng.normal(0, 1, (g, g)).astype(np.float32)
    return cv2.resize(low, (w, h), interpolation=cv2.INTER_CUBIC) * amp


def render(rng, cu, hole, h, w, off_ss, look):
    """Grey image (h, w) uint8 of a board (super-sampled canvases), cropped at super-sample offset
    off_ss = (dy, dx) (PAD*SS = no shift)."""
    dy, dx = off_ss
    c = cu[dy:dy + h * SS, dx:dx + w * SS]
    o = hole[dy:dy + h * SS, dx:dx + w * SS]
    a_cu = cv2.resize(c, (w, h), interpolation=cv2.INTER_AREA)
    a_ho = cv2.resize(o, (w, h), interpolation=cv2.INTER_AREA)
    sub = look["sub"] + _smooth(rng, h, w, int(rng.integers(4, 12)), look["sub_tex"])
    cop = sub + look["cu"] * (1 + _smooth(rng, h, w, int(rng.integers(3, 8)), 0.10))
    img = sub * (1 - a_cu) + cop * a_cu
    img = img * (1 - a_ho) + look["hole"] * a_ho
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    ang = rng.uniform(0, 2 * np.pi)
    grad = 1 + look["grad"] * ((xx - w / 2) * np.cos(ang) + (yy - h / 2) * np.sin(ang)) / max(h, w)
    img = img * grad * look["gain"] + look["off"]
    for _ in range(int(rng.integers(0, int(round(3 * h * w / 128 / 128)) + 1))):   # dust (nuisance)
        cx, cy, s = rng.uniform(0, w), rng.uniform(0, h), rng.uniform(0.8, 2.0)
        img += float(rng.choice([-1, 1]) * rng.uniform(8, 28)) * np.exp(-((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * s * s))
    sig = rng.uniform(0.3, 0.9)
    img = cv2.GaussianBlur(img, (0, 0), sig)
    img = img + rng.normal(0, rng.uniform(1.5, 4.5), img.shape).astype(np.float32)
    return np.clip(np.round(img), 0, 255).astype(np.uint8)


def make_pair(rng, h=256, w=256, nmin=0, nmax=8, variant=DEFAULT_VARIANT):
    """Returns ref (h,w) uint8, test (h,w) uint8, objs list of (cls, x0, y0, x1, y1, cx, cy) in test
    coordinates (inclusive pixel box)."""
    b = make_layout(rng, h, w)
    cu_t, ho_t = b.cu.copy(), b.hole.copy()
    cu1 = _cu1x(b.cu)
    cmask = (cu1 >= 0.5).astype(np.uint8)
    dist_cu = cv2.distanceTransform(cmask, cv2.DIST_L2, 5)            # inside copper: distance to edge
    dist_bg = cv2.distanceTransform(1 - cmask, cv2.DIST_L2, 5)        # on substrate: distance to copper
    hm = (_cu1x(b.hole) > 0.05).astype(np.uint8)
    dist_ho = cv2.distanceTransform(1 - hm, cv2.DIST_L2, 5)
    dist_cu = np.minimum(dist_cu, dist_ho - 2.0)
    # misregistration of the test image (super-sample steps of 0.25 px)
    sh = (PAD * SS + int(rng.integers(-6, 7)), PAD * SS + int(rng.integers(-6, 7)))
    oy, ox = sh[0] / SS, sh[1] / SS
    n = int(rng.integers(nmin, nmax + 1))
    objs, tries, skip = [], 0, set()
    while len(objs) < n and tries < 40 * max(1, n):
        tries += 1
        c = int(rng.integers(0, NCLS))
        snap, skip_snap = cu_t.copy(), set(skip)
        bb = inject(rng, b, cu_t, ho_t, c, cu1, dist_cu, dist_bg, skip, MOUSEBITE[variant])
        if bb is None:
            cu_t[:] = snap
            skip = skip_snap
            continue
        x0, y0, x1, y1 = bb[0] - ox, bb[1] - oy, bb[2] - ox, bb[3] - oy      # -> test image coordinates
        x0, y0, x1, y1 = x0 - MARGIN, y0 - MARGIN, x1 + MARGIN, y1 + MARGIN
        if x1 - x0 < MIN_BOX:
            m = (x0 + x1) / 2; x0, x1 = m - MIN_BOX / 2, m + MIN_BOX / 2
        if y1 - y0 < MIN_BOX:
            m = (y0 + y1) / 2; y0, y1 = m - MIN_BOX / 2, m + MIN_BOX / 2
        ix0, iy0 = int(math.floor(x0)), int(math.floor(y0))
        ix1, iy1 = int(math.ceil(x1)) - 1, int(math.ceil(y1)) - 1
        cx, cy = (ix0 + ix1 + 1) / 2.0, (iy0 + iy1 + 1) / 2.0
        bad = (ix0 < 0 or iy0 < 0 or ix1 > w - 1 or iy1 > h - 1 or
               (ix0 + MARGIN < 3) or (iy0 + MARGIN < 3) or (ix1 - MARGIN > w - 4) or (iy1 - MARGIN > h - 4) or
               any((cx - o[5]) ** 2 + (cy - o[6]) ** 2 < MIN_DIST ** 2 for o in objs))
        if bad:
            cu_t[:] = snap
            skip = skip_snap
            continue
        objs.append((c, ix0, iy0, ix1, iy1, cx, cy))
    # missing holes: drop the drill in the test canvas
    if any(o[0] == 6 for o in objs):
        ho_t = np.zeros_like(b.hole)
        for i, (c, pr, hr, net) in enumerate(b.drills):
            if i not in skip:
                _disk(ho_t, c, hr, 1.0)
    look_r = dict(sub=rng.uniform(25, 80), sub_tex=rng.uniform(2, 8), cu=rng.uniform(80, 150),
                  hole=rng.uniform(0, 15), grad=rng.uniform(-0.3, 0.3), gain=1.0, off=0.0)
    look_t = dict(look_r, grad=look_r["grad"] + rng.uniform(-0.15, 0.15), gain=rng.uniform(0.9, 1.1),
                  off=rng.uniform(-10, 10), sub_tex=rng.uniform(2, 8))
    ref = render(rng, b.cu, b.hole, h, w, (PAD * SS, PAD * SS), look_r)
    test = render(rng, cu_t, ho_t, h, w, sh, look_t)
    return ref, test, objs


def pack(objs_list, max_obj=MAX_OBJ):
    n = len(objs_list)
    cls = np.full((n, max_obj), -1, np.int16)
    box = np.zeros((n, max_obj, 4), np.int16)
    ctr = np.zeros((n, max_obj, 2), np.float32)
    for i, objs in enumerate(objs_list):
        for j, o in enumerate(objs):
            cls[i, j] = o[0]
            box[i, j] = o[1:5]
            ctr[i, j] = o[5:7]
    return cls, box, ctr


def gen_set(seeds, h, w, nmin, nmax, variant=DEFAULT_VARIANT):
    """One pair per seed: pair k = make_pair(default_rng(seeds[k]))."""
    imgs = np.zeros((len(seeds), 2, h, w), np.uint8)
    ol = []
    for i, sd in enumerate(seeds):
        r, t, o = make_pair(np.random.default_rng(int(sd)), h, w, nmin, nmax, variant)
        imgs[i, 0], imgs[i, 1] = r, t
        ol.append(o)
    cls, box, ctr = pack(ol)
    return dict(images=imgs, cls=cls, box=box, ctr=ctr)


def _gen_chunk(args):
    return gen_set(*args)


def split_seeds(split, count=None):
    count = count or SETS[split][0]
    assert count < SEED_RANGE
    return np.arange(SEED_BASE[split], SEED_BASE[split] + count, dtype=np.int64)


def gen_split_parallel(split, count=None, variant=DEFAULT_VARIANT, chunk=100, procs=4):
    """Deterministic: every pair has its own seed, independent of chunking / worker count."""
    from multiprocessing import Pool
    _, h, w, nmin, nmax = SETS[split]
    seeds = split_seeds(split, count)
    jobs = [(seeds[s:s + chunk], h, w, nmin, nmax, variant) for s in range(0, len(seeds), chunk)]
    with Pool(procs) as p:
        parts = p.map(_gen_chunk, jobs)
    d = {k: np.concatenate([x[k] for x in parts]) for k in parts[0]}
    d["seeds"] = seeds
    return d


def pair_digests(images):
    import hashlib
    return [hashlib.sha1(np.ascontiguousarray(p).tobytes()).hexdigest() for p in images]


def main():
    import hashlib
    import json
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=D.OUT_DIR)
    ap.add_argument("--prefix", default="pcb_", help="file prefix in --out (pcb_ = the canonical sets)")
    ap.add_argument("--variant", choices=sorted(MOUSEBITE), default=DEFAULT_VARIANT)
    ap.add_argument("--splits", default="train,val,test,hw")
    ap.add_argument("--train", type=int, default=SETS["train"][0])
    ap.add_argument("--procs", type=int, default=4)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    t0 = time.time()
    man = dict(generator=f"streamdet.pcb {GEN_VERSION}", variant=a.variant, mousebite=MOUSEBITE[a.variant],
               seed_rule="pair i of split s = np.random.default_rng(SEED_BASE[s] + i)", splits={})
    digests = {}
    for split in a.splits.split(","):
        d = gen_split_parallel(split, a.train if split == "train" else None, a.variant, procs=a.procs)
        name = f"{a.prefix}{split}"
        np.savez(os.path.join(a.out, f"{name}.npz"), **d)
        nobj = int((d["cls"] >= 0).sum())
        counts = np.bincount(d["cls"][d["cls"] >= 0], minlength=NCLS).tolist()
        digests[split] = pair_digests(d["images"])
        man["splits"][split] = dict(file=f"{name}.npz", pairs=len(d["images"]), size=list(d["images"].shape[2:]),
                                    defects_per_pair=[SETS[split][3], SETS[split][4]],
                                    seeds=[int(d["seeds"][0]), int(d["seeds"][-1])], defects=nobj,
                                    class_counts=counts,
                                    sha1=hashlib.sha1(d["images"].tobytes()).hexdigest())
        print(f"wrote {name} {d['images'].shape} seeds {int(d['seeds'][0])}..{int(d['seeds'][-1])} objs={nobj} "
              f"({nobj / len(d['images']):.2f}/pair) class counts={counts} t={time.time() - t0:.1f}s", flush=True)
    allh = [h for v in digests.values() for h in v]
    dup_within = {k: len(v) - len(set(v)) for k, v in digests.items()}
    ks = list(digests)
    dup_across = {f"{x}&{y}": len(set(digests[x]) & set(digests[y])) for i, x in enumerate(ks) for y in ks[i + 1:]}
    man["duplicate_pairs_within_split"] = dup_within
    man["duplicate_pairs_across_splits"] = dup_across
    assert len(allh) == len(set(allh)), (dup_within, dup_across)
    with open(os.path.join(a.out, f"{a.prefix}manifest.json"), "w") as f:
        json.dump(man, f, indent=1)
    print(f"no duplicate pairs within/across {ks}; manifest {a.prefix}manifest.json; total {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
