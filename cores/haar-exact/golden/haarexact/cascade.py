"""Parse an OpenCV new-format (opencv-cascade-classifier) BOOST+HAAR stump cascade.

All numbers are kept as float32 exactly as written in the XML (every value in
haarcascade_frontalface_default.xml is exactly representable in float32; this
is asserted).  Derived fixed-point quantities used by the hardware (leaf
values and effective stage thresholds in units of 2^-38) are computed here and
asserted to be exact.
"""
import hashlib
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

import numpy as np

FIX_SHIFT = 38          # leaf / stage-sum fixed point: units of 2^-38
EPS_F32 = np.float32(1e-5)


@dataclass
class Cascade:
    win_w: int
    win_h: int
    # per stump arrays (global stump order == XML order)
    rects: np.ndarray          # (N,3,4) int32 x,y,w,h (third rect zero if unused)
    weights: np.ndarray        # (N,3) float32 (0 for unused)
    nrects: np.ndarray         # (N,) int
    thr: np.ndarray            # (N,) float32 node threshold
    left: np.ndarray           # (N,) float32 leaf when value < thr
    right: np.ndarray          # (N,) float32 leaf otherwise
    stage_start: np.ndarray    # (S,) first stump index
    stage_count: np.ndarray    # (S,)
    stage_thr: np.ndarray      # (S,) float32 raw XML stage threshold
    stage_thr_eff: np.ndarray  # (S,) float32 (float)(thr - 1e-5f)
    license_header: str = ""
    sha256: str = ""
    path: str = ""
    feat_idx: np.ndarray = field(default=None)

    @property
    def nstages(self):
        return len(self.stage_start)

    @property
    def nstumps(self):
        return len(self.thr)

    # ---- fixed-point views used by the hardware -------------------------
    def leaf_fixed(self):
        """Leaves as exact integers in units of 2^-38 (asserted exact)."""
        out = []
        for arr in (self.left, self.right):
            f = arr.astype(np.float64) * (2.0 ** FIX_SHIFT)
            assert np.all(f == np.round(f)), "leaf not a multiple of 2^-38"
            out.append(np.array([int(v) for v in f], dtype=object))
        return out

    def stage_thr_fixed(self):
        f = self.stage_thr_eff.astype(np.float64) * (2.0 ** FIX_SHIFT)
        assert np.all(f == np.round(f)), "stage threshold not a multiple of 2^-38"
        return [int(v) for v in f]

    def weight_type(self):
        """0:(-1,3)  1:(-1,2)  2:(-1,2,2)  (asserted: only these exist)."""
        t = np.zeros(self.nstumps, dtype=np.int32)
        for i in range(self.nstumps):
            w = tuple(float(x) for x in self.weights[i, :self.nrects[i]])
            if w == (-1.0, 3.0):
                t[i] = 0
            elif w == (-1.0, 2.0):
                t[i] = 1
            elif w == (-1.0, 2.0, 2.0):
                t[i] = 2
            else:
                raise ValueError("unsupported weight tuple %r at stump %d" % (w, i))
        return t


def _f32(s):
    v = float(s)
    f = np.float32(v)
    assert float(f) == v, "value %r not exactly representable in float32" % s
    return f


def load(path):
    raw = open(path, 'rb').read()
    sha = hashlib.sha256(raw).hexdigest()
    text = raw.decode('utf-8')
    m = re.search(r'<!--(.*?)-->', text, re.S)
    lic = m.group(1) if m else ""
    root = ET.fromstring(text)
    c = root.find('cascade')
    assert c is not None and c.get('type_id') == 'opencv-cascade-classifier', "only new-format cascades"
    assert c.find('stageType').text.strip() == 'BOOST'
    assert c.find('featureType').text.strip() == 'HAAR'
    W = int(c.find('width').text)
    H = int(c.find('height').text)
    feats = []
    for f in c.find('features'):
        rs = []
        for r in f.find('rects'):
            p = r.text.split()
            rs.append((int(p[0]), int(p[1]), int(p[2]), int(p[3]), _f32(p[4])))
        tilted = f.find('tilted')
        assert tilted is None or int(tilted.text) == 0, "tilted features unsupported"
        feats.append(rs)
    stumps = []
    st_start, st_cnt, st_thr = [], [], []
    for s in c.find('stages'):
        st_start.append(len(stumps))
        wcs = s.find('weakClassifiers')
        n = 0
        for wc in wcs:
            nodes = wc.find('internalNodes').text.split()
            leaves = wc.find('leafValues').text.split()
            assert len(nodes) == 4 and len(leaves) == 2, "only stumps supported"
            assert int(nodes[0]) == 0 and int(nodes[1]) == -1
            stumps.append((int(nodes[2]), _f32(nodes[3]), _f32(leaves[0]), _f32(leaves[1])))
            n += 1
        st_cnt.append(n)
        st_thr.append(_f32(s.find('stageThreshold').text))
    N = len(stumps)
    rects = np.zeros((N, 3, 4), np.int32)
    weights = np.zeros((N, 3), np.float32)
    nrects = np.zeros(N, np.int32)
    thr = np.zeros(N, np.float32)
    left = np.zeros(N, np.float32)
    right = np.zeros(N, np.float32)
    fidx = np.zeros(N, np.int32)
    for i, (fi, t, l, r) in enumerate(stumps):
        rs = feats[fi]
        assert 2 <= len(rs) <= 3
        nrects[i] = len(rs)
        for k, (x, y, w, h, wt) in enumerate(rs):
            assert 0 <= x and 0 <= y and x + w <= W and y + h <= H and w > 0 and h > 0
            rects[i, k] = (x, y, w, h)
            weights[i, k] = wt
        thr[i], left[i], right[i], fidx[i] = t, l, r, fi
    st_thr = np.array(st_thr, np.float32)
    st_eff = np.array([np.float32(t - EPS_F32) for t in st_thr], np.float32)
    # cross-check: double subtraction then float conversion gives the same
    for a, b in zip(st_thr, st_eff):
        assert np.float32(float(a) - float(EPS_F32)) == b
    return Cascade(W, H, rects, weights, nrects, thr, left, right,
                   np.array(st_start), np.array(st_cnt), st_thr, st_eff,
                   lic, sha, path, fidx)


def default_path():
    import cv2
    return cv2.data.haarcascades + 'haarcascade_frontalface_default.xml'


def write_xml(path, W, H, stages, features):
    """Write a new-format cascade.  stages: list of (stage_thr, [(feat_idx, thr, left, right)]).
    features: list of [(x,y,w,h,weight)].  Numbers written with %.16e (exact round trip)."""
    L = ['<?xml version="1.0"?>', '<opencv_storage>',
         '<cascade type_id="opencv-cascade-classifier"><stageType>BOOST</stageType>',
         '  <featureType>HAAR</featureType>', '  <height>%d</height>' % H, '  <width>%d</width>' % W,
         '  <stageParams>', '    <maxWeakCount>%d</maxWeakCount></stageParams>' % max(len(s[1]) for s in stages),
         '  <featureParams>', '    <maxCatCount>0</maxCatCount></featureParams>',
         '  <stageNum>%d</stageNum>' % len(stages), '  <stages>']
    for sthr, wcs in stages:
        L.append('    <_>')
        L.append('      <maxWeakCount>%d</maxWeakCount>' % len(wcs))
        L.append('      <stageThreshold>%.16e</stageThreshold>' % float(sthr))
        L.append('      <weakClassifiers>')
        for fi, t, l, r in wcs:
            L.append('        <_>')
            L.append('          <internalNodes>')
            L.append('            0 -1 %d %.16e</internalNodes>' % (fi, float(t)))
            L.append('          <leafValues>')
            L.append('            %.16e %.16e</leafValues></_>' % (float(l), float(r)))
        L.append('      </weakClassifiers></_>')
    L.append('  </stages>')
    L.append('  <features>')
    for rs in features:
        L.append('    <_>')
        L.append('      <rects>')
        for (x, y, w, h, wt) in rs:
            L.append('        <_>')
            L.append('          %d %d %d %d %.16e</_>' % (x, y, w, h, float(wt)))
        L.append('      </rects></_>')
    L.append('  </features></cascade>')
    L.append('</opencv_storage>')
    open(path, 'w').write('\n'.join(L) + '\n')


def truncated(casc, nstages):
    """Return (stages, features) lists for the first `nstages` stages of casc (for write_xml)."""
    stages = []
    feats = []
    for s in range(nstages):
        a, n = int(casc.stage_start[s]), int(casc.stage_count[s])
        wcs = []
        for i in range(a, a + n):
            rs = [tuple(int(v) for v in casc.rects[i, k]) + (float(casc.weights[i, k]),)
                  for k in range(casc.nrects[i])]
            feats.append(rs)
            wcs.append((len(feats) - 1, casc.thr[i], casc.left[i], casc.right[i]))
        stages.append((casc.stage_thr[s], wcs))
    return stages, feats
