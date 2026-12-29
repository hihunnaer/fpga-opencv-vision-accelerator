"""Tree-based (multi-node weak classifier) HAAR cascades, e.g. haarcascade_frontalface_alt2.xml.

Golden model of cv::CascadeClassifier for BOOST+HAAR cascades whose weak classifiers are small
decision trees (new XML format: per weak classifier, ``internalNodes`` holds 4 numbers per node
"left right featIdx threshold" and ``leafValues`` holds nodeCount+1 leaves).

Tree rule (determined black-box against OpenCV 4.14, see tests/stretch_cascades.py):
  * start at node 0 of the weak classifier;
  * value = (float)(weighted integer rect sum * vnf) in float32 (exactly as for stumps);
  * next = left if value < threshold else right            (strict '<', float32 vs float32);
  * next > 0  -> continue at node `next` (index relative to the tree's first node);
  * next <= 0 -> stop, the weak classifier output is leafValues[-next];
  * the stage sum is accumulated in double in XML order and rejected if
    sum < (float)(stageThreshold - 1e-5f), as for stumps.
A stump ("0 -1 f t", 2 leaves) is the special case left=0 -> leaf 0, right=-1 -> leaf 1.

The raw-window scan (scale table, stripes, variance gate, stage-0 skip rule) is shared with the
stump model: ``TreeCascade`` provides ``eval_stage`` which detect.eval_stage dispatches to, so
``detect.detect_raw(img, tree.load(path))`` runs the tree cascade.
"""
import hashlib
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

import numpy as np

from .cascade import EPS_F32, _f32
from .detect import rect_sum

# rule variants (only RULE_OPENCV is the real one; the others are negative controls)
RULE_OPENCV = dict(cmp='<', swap=False, leaf='neg')        # leaf index = -next
RULE_VARIANTS = {
    "'<=' instead of '<'": dict(cmp='<=', swap=False, leaf='neg'),
    'left/right swapped': dict(cmp='<', swap=True, leaf='neg'),
    'leaf array reversed (leaf = leaves[nodeCount + next])': dict(cmp='<', swap=False, leaf='rev'),
    'value in double (no float32 product rounding)': dict(cmp='<', swap=False, leaf='neg', dbl=True),
}


@dataclass
class TreeCascade:
    win_w: int
    win_h: int
    feat_rects: np.ndarray     # (F,3,4) int32
    feat_weights: np.ndarray   # (F,3) float32
    feat_nrects: np.ndarray    # (F,)
    node_left: np.ndarray      # (M,) int32 (relative to tree)
    node_right: np.ndarray     # (M,) int32
    node_feat: np.ndarray      # (M,) int32
    node_thr: np.ndarray       # (M,) float32
    leaves: np.ndarray         # (L,) float32
    weak_node_ofs: np.ndarray  # (K,)
    weak_node_cnt: np.ndarray  # (K,)
    weak_leaf_ofs: np.ndarray  # (K,)
    stage_start: np.ndarray    # (S,) first weak classifier
    stage_count: np.ndarray    # (S,)
    stage_thr: np.ndarray      # (S,) float32 raw
    stage_thr_eff: np.ndarray  # (S,) float32 (float)(thr - 1e-5f)
    sha256: str = ""
    path: str = ""
    rule: dict = field(default_factory=lambda: dict(RULE_OPENCV))
    nrects: np.ndarray = None  # (K,) rects of all nodes of weak k (statistics only)

    @property
    def nstages(self):
        return len(self.stage_start)

    @property
    def nweak(self):
        return len(self.weak_node_ofs)

    @property
    def max_nodes(self):
        return int(self.weak_node_cnt.max())

    def with_rule(self, rule):
        import copy
        c = copy.copy(self)
        c.rule = dict(rule)
        return c

    # ---------------------------------------------------------------- evaluation
    def feature_values(self, fi, ii, xs, ys, vnf):
        v = np.zeros(len(xs), np.float32)
        vd = np.zeros(len(xs), np.float64)
        for k in range(int(self.feat_nrects[fi])):
            rx, ry, rw, rh = (int(t) for t in self.feat_rects[fi, k])
            sk = rect_sum(ii, xs, ys, rx, ry, rw, rh)
            v = v + self.feat_weights[fi, k] * sk.astype(np.float32)
            vd = vd + float(self.feat_weights[fi, k]) * sk.astype(np.float64)
        if self.rule.get('dbl'):
            return vd * vnf.astype(np.float64)
        return v * vnf                                      # float32 product (RNE)

    def eval_weak(self, k, ii, xs, ys, vnf):
        """Leaf value (float64) of weak classifier k for every window."""
        n0, nc, l0 = int(self.weak_node_ofs[k]), int(self.weak_node_cnt[k]), int(self.weak_leaf_ofs[k])
        n = len(xs)
        vals = [self.feature_values(int(self.node_feat[n0 + j]), ii, xs, ys, vnf) for j in range(nc)]
        cur = np.zeros(n, np.int64)
        done = np.zeros(n, bool)
        leaf = np.zeros(n, np.int64)
        cmp_le = self.rule['cmp'] == '<='
        for _ in range(nc + 1):
            act = np.nonzero(~done)[0]
            if len(act) == 0:
                break
            c = cur[act]
            val = np.zeros(len(act), vals[0].dtype)
            thr = np.zeros(len(act), vals[0].dtype)
            for j in range(nc):
                m = c == j
                if m.any():
                    val[m] = vals[j][act[m]]
                    thr[m] = self.node_thr[n0 + j]
            go_left = (val <= thr) if cmp_le else (val < thr)
            if self.rule['swap']:
                go_left = ~go_left
            nxt = np.where(go_left, self.node_left[n0 + c], self.node_right[n0 + c])
            stop = nxt <= 0
            lf = -nxt if self.rule['leaf'] == 'neg' else nc + nxt   # 'rev' is a negative control
            fin = act[stop]
            leaf[fin] = lf[stop]
            done[fin] = True
            cur[act[~stop]] = nxt[~stop]
        assert done.all(), "tree traversal did not terminate"
        assert (leaf >= 0).all() and (leaf <= nc).all()
        return self.leaves[l0 + leaf].astype(np.float64)

    def eval_stage(self, s, ii, xs, ys, vnf, stats=None):
        a, n = int(self.stage_start[s]), int(self.stage_count[s])
        acc = np.zeros(len(xs), np.float64)
        for k in range(a, a + n):
            acc = acc + self.eval_weak(k, ii, xs, ys, vnf)
        if stats is not None:
            stats.stumps += int(self.weak_node_cnt[a:a + n].sum()) * len(xs)
            stats.rects += int(self.nrects[a:a + n].sum()) * len(xs)
        return acc


def load(path):
    raw = open(path, 'rb').read()
    sha = hashlib.sha256(raw).hexdigest()
    root = ET.fromstring(raw.decode('utf-8'))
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
        assert 2 <= len(rs) <= 3
        for (x, y, w, h, _) in rs:
            assert 0 <= x and 0 <= y and x + w <= W and y + h <= H and w > 0 and h > 0
        feats.append(rs)
    nl, nr, nf, nt, lv = [], [], [], [], []
    wno, wnc, wlo = [], [], []
    st_start, st_cnt, st_thr = [], [], []
    for s in c.find('stages'):
        st_start.append(len(wno))
        cnt = 0
        for wc in s.find('weakClassifiers'):
            nodes = wc.find('internalNodes').text.split()
            leaves = wc.find('leafValues').text.split()
            assert len(nodes) % 4 == 0
            m = len(nodes) // 4
            assert len(leaves) == m + 1, "expected nodeCount+1 leaves"
            wno.append(len(nl))
            wnc.append(m)
            wlo.append(len(lv))
            for j in range(m):
                l, r, fi, t = nodes[4 * j:4 * j + 4]
                l, r, fi = int(l), int(r), int(fi)
                assert -m <= l < m and -m <= r < m and 0 <= fi < len(feats)
                nl.append(l)
                nr.append(r)
                nf.append(fi)
                nt.append(_f32(t))
            lv.extend(_f32(v) for v in leaves)
            cnt += 1
        st_cnt.append(cnt)
        st_thr.append(_f32(s.find('stageThreshold').text))
    F = len(feats)
    fr = np.zeros((F, 3, 4), np.int32)
    fw = np.zeros((F, 3), np.float32)
    fn = np.zeros(F, np.int32)
    for i, rs in enumerate(feats):
        fn[i] = len(rs)
        for k, (x, y, w, h, wt) in enumerate(rs):
            fr[i, k] = (x, y, w, h)
            fw[i, k] = wt
    st_thr = np.array(st_thr, np.float32)
    st_eff = np.array([np.float32(t - EPS_F32) for t in st_thr], np.float32)
    node_feat = np.array(nf, np.int32)
    wno, wnc = np.array(wno), np.array(wnc)
    nrects = np.array([int(fn[node_feat[o:o + n]].sum()) for o, n in zip(wno, wnc)])
    return TreeCascade(W, H, fr, fw, fn, np.array(nl, np.int32), np.array(nr, np.int32), node_feat,
                       np.array(nt, np.float32), np.array(lv, np.float32), wno, wnc, np.array(wlo),
                       np.array(st_start), np.array(st_cnt), st_thr, st_eff, sha, path, dict(RULE_OPENCV),
                       nrects)


def write_xml(path, W, H, stages, features):
    """Write a new-format cascade with tree weak classifiers.
    stages: list of (stage_thr, [(nodes, leaves)]) with nodes = [(left, right, feat_idx, thr), ...]
    and leaves = [v0, v1, ...] (len(nodes)+1).  features: list of [(x,y,w,h,weight)].
    Numbers are written with %.16e (exact round trip)."""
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
        for nodes, leaves in wcs:
            assert len(leaves) == len(nodes) + 1
            L.append('        <_>')
            L.append('          <internalNodes>')
            L.append('            ' + ' '.join('%d %d %d %.16e' % (l, r, f, float(t)) for (l, r, f, t) in nodes)
                     + '</internalNodes>')
            L.append('          <leafValues>')
            L.append('            ' + ' '.join('%.16e' % float(v) for v in leaves) + '</leafValues></_>')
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


def tree_feature(tc, fi):
    return [tuple(int(v) for v in tc.feat_rects[fi, k]) + (float(tc.feat_weights[fi, k]),)
            for k in range(int(tc.feat_nrects[fi]))]


def weak_nodes(tc, k):
    o, n = int(tc.weak_node_ofs[k]), int(tc.weak_node_cnt[k])
    return [(int(tc.node_left[o + j]), int(tc.node_right[o + j]), int(tc.node_feat[o + j]),
             float(tc.node_thr[o + j])) for j in range(n)]
