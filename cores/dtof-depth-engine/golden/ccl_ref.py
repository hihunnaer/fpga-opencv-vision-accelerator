#!/usr/bin/env python3
"""Integer golden model of the CCL chain demo (stretch 5): depth_threshold + ccl_blob.

Stream-level model of rtl/depth_threshold.sv + rtl/ccl_blob.sv (normative spec: docs/spec.md §9):
beats (tdata32, tuser, tlast) + per-frame config -> list of output records (tdata64, tuser, tlast). Python ints only (no floats). The labelling is plain union-find over all
four causal 8-neighbours (min label kept as root) -- deliberately not the RTL's decision tree --
and the box order is increasing root label = raster order of each component's first pixel.

`label_frame(mask, ...)` is the frame-level core; `scipy_boxes(mask)` is an independent cross-check
(scipy.ndimage.label + find_objects) used for frames without label overflow / truncation.
"""
import numpy as np

REC_BOX, REC_TRL = 0, 1


def threshold(word, conf_th, depth_th):
    return int(((word >> 31) & 1) == 1 and ((word >> 16) & 0xFF) >= conf_th and (word & 0xFFFF) <= depth_th)


class CclModel:
    def __init__(self, max_w=64, max_h=64, max_labels=255):
        self.W, self.H, self.L = max_w, max_h, max_labels
        self.out = []
        self.in_frame = False
        self.x = self.y = 0

    # ------------------------------------------------------------------ frame state
    def _open(self, cfg_h, min_area):
        self.in_frame = True
        self.h = self.H if (cfg_h == 0 or cfg_h > self.H) else cfg_h
        self.tall = int(cfg_h > self.H)
        self.mina = min_area
        self.x = self.y = 0
        self.prev = []          # labels of the previous line (len = its width, capped at W)
        self.cur = []
        self.parent = [0]
        self.box = [None]       # [xmin, xmax, ymin, ymax, cnt] per label (valid at roots)
        self.ovf = self.trunc = self.wide = 0

    def _find(self, a):
        while self.parent[a] != a:
            a = self.parent[a]
        return a

    def _close(self, trunc):
        self.in_frame = False
        self.trunc = trunc
        recs, ncomp = [], 0
        for l in range(1, len(self.parent)):
            if self.parent[l] == l:
                ncomp += 1
                xn, xx, yn, yx, c = self.box[l]
                if c >= self.mina:
                    recs.append((min(c, 0x7FFF) << 48) | (yx << 36) | (yn << 24) | (xx << 12) | xn)
        nl = len(self.parent) - 1
        trl = (1 << 63) | (self.ovf << 62) | (self.trunc << 61) | (self.wide << 60) | (self.tall << 59) | (len(recs) << 32) \
            | (ncomp << 16) | nl
        words = recs + [trl]
        for i, w in enumerate(words):
            self.out.append((w, int(i == 0), int(i == len(words) - 1)))

    def _pixel(self, m, last):
        x, y = self.x, self.y
        lab = 0
        if x >= self.W:
            self.wide = 1
        elif m:
            nbrs = []
            if x >= 1:
                nbrs.append(self.cur[x - 1])
            for dx in (-1, 0, 1):
                xx = x + dx
                if xx < 0:
                    continue
                if xx < len(self.prev):
                    nbrs.append(self.prev[xx])
            roots = sorted({self._find(n) for n in nbrs if n})
            if not roots:
                if len(self.parent) - 1 == self.L:
                    self.ovf = 1
                else:
                    lab = len(self.parent)
                    self.parent.append(lab)
                    self.box.append([x, x, y, y, 1])
            else:
                lab = roots[0]
                b = self.box[lab]
                for r in roots[1:]:
                    o = self.box[r]
                    b[0], b[1], b[2], b[3], b[4] = min(b[0], o[0]), max(b[1], o[1]), min(b[2], o[2]), \
                        max(b[3], o[3]), b[4] + o[4]
                    self.parent[r] = lab
                b[0], b[1], b[2], b[3], b[4] = min(b[0], x), max(b[1], x), min(b[2], y), max(b[3], y), b[4] + 1
        if x < self.W:
            self.cur.append(lab)
        if last:
            self.prev, self.cur = self.cur, []
            self.x, self.y = 0, y + 1
            if self.y == self.h:
                self._close(0)
        else:
            self.x = min(x + 1, self.W)

    def beat(self, m, sof, eol, cfg_h, min_area):
        """One input mask beat; cfg is what the RTL would see at a SOF acceptance."""
        if sof and self.in_frame:
            self._close(1)
        if sof:
            self._open(cfg_h, min_area)
        if self.in_frame:
            self._pixel(m, eol)


def run_stream(beats, frame_cfg, max_w=64, max_h=64, max_labels=255):
    """beats: iterable of (tdata32, tuser, tlast); frame_cfg[k] = (cfg_h, min_area, conf_th, depth_th)
    applied from the k-th SOF beat on (k = 0 before the first SOF too). Returns output records."""
    md = CclModel(max_w, max_h, max_labels)
    k = -1
    for w, u, l in beats:
        if u:
            k += 1
        h, mina, cth, dth = frame_cfg[max(k, 0)]
        md.beat(threshold(int(w), cth, dth), int(u), int(l), h, mina)
    return md.out


def mask_beats(mask, valid_word=0x80FF0000):
    """Raster beats for a 0/1 mask: foreground = valid, conf 255, depth 0 (passes any threshold)."""
    H, W = mask.shape
    out = []
    for y in range(H):
        for x in range(W):
            out.append((valid_word if mask[y, x] else 0, int(x == 0 and y == 0), int(x == W - 1)))
    return out


def decode(rec):
    w = rec[0]
    if w >> 63:
        return dict(kind="trailer", ovf=(w >> 62) & 1, trunc=(w >> 61) & 1, wide=(w >> 60) & 1, tall=(w >> 59) & 1,
                    nbox=(w >> 32) & 0xFFFF, ncomp=(w >> 16) & 0xFFFF, nlab=w & 0xFFFF)
    return dict(kind="box", xmin=w & 0xFFF, xmax=(w >> 12) & 0xFFF, ymin=(w >> 24) & 0xFFF,
                ymax=(w >> 36) & 0xFFF, count=(w >> 48) & 0x7FFF)


def label_frame(mask, max_labels=255, min_area=1, max_w=None):
    """Frame-level convenience: boxes [(xmin,xmax,ymin,ymax,count)] + trailer dict."""
    H, W = mask.shape
    recs = run_stream(mask_beats(mask), [(H, min_area, 0, 0xFFFF)], max_w or max(W, 2), max(H, 1), max_labels)
    d = [decode(r) for r in recs]
    return [(b["xmin"], b["xmax"], b["ymin"], b["ymax"], b["count"]) for b in d[:-1]], d[-1]


def scipy_boxes(mask, min_area=1):
    """Independent cross-check: scipy 8-connected labelling (labels in raster order of first pixel)."""
    from scipy import ndimage
    lab, n = ndimage.label(np.asarray(mask, dtype=np.int64), structure=np.ones((3, 3), dtype=np.int64))
    out = []
    for i, sl in enumerate(ndimage.find_objects(lab), start=1):
        c = int((lab[sl] == i).sum())
        if c >= min_area:
            out.append((sl[1].start, sl[1].stop - 1, sl[0].start, sl[0].stop - 1, min(c, 0x7FFF)))
    return out, n


def lines_beats(lines):
    """One frame of uneven lines (list of 0/1 lists) -> raster beats (SOF on the first, TLAST per line)."""
    out = []
    for y, ln in enumerate(lines):
        for x, v in enumerate(ln):
            out.append((0x80FF0000 if v else 0, int(x == 0 and y == 0), int(x == len(ln) - 1)))
    return out


def scipy_lines(lines, max_w, min_area=1):
    """Independent reference for uneven / too-wide lines: the lines zero-padded into a rectangle and cropped
    to max_w columns (pixels at column >= MAX_W are background), then scipy 8-connected labelling."""
    W = max(len(ln) for ln in lines)
    a = np.zeros((len(lines), W), dtype=np.int64)
    for y, ln in enumerate(lines):
        a[y, :len(ln)] = ln
    return scipy_boxes(a[:, :max_w], min_area)


if __name__ == "__main__":
    rng = np.random.default_rng(1)
    bad = 0
    for t in range(500):
        H, W = int(rng.integers(1, 20)), int(rng.integers(2, 20))
        m = (rng.random((H, W)) < rng.random()).astype(np.int64)
        b, trl = label_frame(m, max_labels=4096)
        s, n = scipy_boxes(m)
        bad += (b != s) or trl["ncomp"] != n
    print(f"ccl_ref self-check vs scipy: 500 frames, {bad} mismatches")
    raise SystemExit(1 if bad else 0)
