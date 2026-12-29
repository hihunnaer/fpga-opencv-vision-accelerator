"""Stretch item 2: golden model on other cascades shipped in cv2.data.haarcascades, vs OpenCV 4.14.

  (a) haarcascade_frontalface_alt.xml  (20x20 stumps): raw windows (detectMultiScale(img,1.1,0)) and
      final boxes (detectMultiScale(img)) compared as ordered lists on N images per size; plus the
      variance gate for normrect area 18*18 = 324: integer threshold derived from the float/double
      rule (exhaustive over every nf in [1, nf_max]) and designed 20x20 windows with exact nf around
      the threshold run through an accept-all 20x20 cascade.
  (b) haarcascade_frontalface_alt2.xml (20x20, 2-node trees): tree semantics determined black-box
      (custom tree XMLs, leaves encoded as base-B digits, read back through detectMultiScale3
      levelWeights), with negative controls; then raw + final on N images per size.
  (c) haarcascade_eye.xml on face crops: ROI of each final face box of the default cascade (golden,
      checked against OpenCV), golden eye detector vs cv2 on the same crop (raw + final).

Single process (cv2.setNumThreads(1)).  Writes build/reports/stretch_cascades.{json,md};
custom XMLs go to build/stretch/.

  python tests/stretch_cascades.py [--n 100] [--faces 60] [--quick]
"""
import argparse
import json
import os
import sys
import time

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, os.path.join(REPO, 'golden'))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from haarexact import cascade as C  # noqa: E402
from haarexact import dataset as DS  # noqa: E402
from haarexact import detect as Dt  # noqa: E402
from haarexact import group as G  # noqa: E402
from haarexact import resize as R  # noqa: E402
from haarexact import scales as S  # noqa: E402
from haarexact import tree as T  # noqa: E402

cv2.setNumThreads(1)

REPORTS = os.path.join(REPO, 'build', 'reports')
WORK = os.path.join(REPO, 'build', 'stretch')
for _d in (REPORTS, WORK):
    os.makedirs(_d, exist_ok=True)
SIZES = [(320, 240), (640, 480)]
HC = cv2.data.haarcascades


def log(*a):
    print('[%7.1fs]' % (time.time() - T0), *a, flush=True)


def write_tree_xml(name, *a):
    p = os.path.join(WORK, name)
    tmp = p + '.part'
    T.write_xml(tmp, *a)
    os.replace(tmp, p)
    return p


def rl(r):
    return [tuple(int(v) for v in x) for x in r] if len(r) else []


def list_mism(a, b):
    if a == b:
        return 0
    return sum(x != y for x, y in zip(a, b)) + abs(len(a) - len(b))


def images(n):
    """n images per size, strided over the 300-image dataset (photos, flat, noise, low-contrast faces, scenes)."""
    out = {}
    for wh in SIZES:
        ds = DS.get_dataset(*wh)
        idx = np.unique(np.linspace(0, len(ds) - 1, n).round().astype(int))
        out[wh] = [ds[i] for i in idx]
    return out


# ============================================================ whole-image comparison
def compare_cascade(label, gcasc, xml, imgs):
    cc = cv2.CascadeClassifier(xml)
    assert not cc.empty()
    res = dict(cascade=os.path.basename(xml), win='%dx%d' % (gcasc.win_w, gcasc.win_h), per_size={})
    tot = dict(images=0, raw_compared=0, raw_mismatches=0, raw_mismatch_images=0,
               final_compared=0, final_mismatches=0, final_mismatch_images=0)
    bad = []
    for wh, lst in imgs.items():
        ps = {k: 0 for k in tot}
        t1 = time.time()
        for name, img in lst:
            W, H = wh
            raw, tab = Dt.detect_raw(img, gcasc)
            rects = Dt.raw_to_rects(raw, tab)
            g_raw = G.clip_rects(rects, W, H)
            o_raw = rl(cc.detectMultiScale(img, 1.1, 0))
            g_fin = G.postprocess(rects, W, H)
            o_fin = rl(cc.detectMultiScale(img))
            mr, mf = list_mism(g_raw, o_raw), list_mism(g_fin, o_fin)
            ps['images'] += 1
            ps['raw_compared'] += max(len(g_raw), len(o_raw))
            ps['raw_mismatches'] += mr
            ps['raw_mismatch_images'] += mr > 0
            ps['final_compared'] += max(len(g_fin), len(o_fin))
            ps['final_mismatches'] += mf
            ps['final_mismatch_images'] += mf > 0
            if mr or mf:
                bad.append(dict(size='%dx%d' % wh, image=name, raw_mism=mr, final_mism=mf))
        ps['runtime_s'] = round(time.time() - t1, 1)
        res['per_size']['%dx%d' % wh] = ps
        for k in tot:
            tot[k] += ps[k]
        log(label, wh, ps)
    res.update(tot)
    res['mismatch_examples'] = bad[:20]
    return res


# ============================================================ (a) variance gate, area 324
def gate_threshold(area):
    """Smallest-integer form of the OpenCV gate: pass <=> nf > T.  Binary search (pass is monotone
    in nf because vnf = (float)(1/sqrt(nf)) is non-increasing)."""
    def ok(v):
        return bool(Dt.compute_vnf(np.array([v], np.int64), area)[0][0])
    lo, hi = 1, 1 << 40          # ok(lo) false, ok(hi) true
    assert not ok(lo) and ok(hi)
    while hi - lo > 1:
        m = (lo + hi) // 2
        if ok(m):
            hi = m
        else:
            lo = m
    return lo


def gate_exhaustive(area, thr, nf_max, chunk=1 << 22):
    """Check compute_vnf(nf, area) == (nf > thr) for every nf in [1, nf_max]."""
    bad = 0
    for a in range(1, nf_max + 1, chunk):
        nf = np.arange(a, min(a + chunk, nf_max + 1), dtype=np.int64)
        ok, _ = Dt.compute_vnf(nf, area)
        bad += int((ok != (nf > thr)).sum())
    return bad


def residues(t, n):
    """S mod 4n such that nf=t is reachable with n pixels: n | t+S^2 and Q=(t+S^2)/n == S (mod 2)."""
    return [s for s in range(4 * n) if (s * s + t) % n == 0 and ((s * s + t) // n - s) % 2 == 0]


def construct_window(t, rng, W=20, H=20):
    """A WxH uint8 window whose inner (W-2)x(H-2) normrect has nf == t exactly (None if not found)."""
    n = (W - 2) * (H - 2)
    res = residues(t, n)
    if not res:
        return None
    r = res[int(rng.integers(len(res)))]
    S0 = 4 * n * int(rng.integers(15, 46)) + r          # pixel mean ~ 60..185
    Q = (t + S0 * S0) // n
    if S0 <= 0 or S0 >= 255 * n:
        return None
    p = np.clip(np.rint(rng.normal(S0 / n, 10.0, n)), 1, 254).astype(np.int64)
    while p.sum() != S0:
        d = 1 if S0 > p.sum() else -1
        i = int(rng.integers(n))
        if 1 <= p[i] + d <= 254:
            p[i] += d
    for _ in range(100000):
        dq = Q - int((p * p).sum())
        if dq == 0:
            break
        h = dq // 2
        vals, cnt = np.unique(p, return_counts=True)
        D = vals[:, None] - vals[None, :]
        valid = ((D != 0) | (cnt[:, None] >= 2)) & (vals[:, None] < 255) & (vals[None, :] > 0)
        step = D + 1
        if h > 0:
            valid &= (step >= 1) & (step <= h)
            k = np.argmax(np.where(valid, step, -10 ** 9))
        else:
            valid &= (step <= -1) & (step >= h)
            k = np.argmin(np.where(valid, step, 10 ** 9))
        if not valid.ravel()[k]:
            return None
        ai, bi = np.unravel_index(k, D.shape)
        a_i = int(np.nonzero(p == vals[ai])[0][0])
        b_i = int([i for i in np.nonzero(p == vals[bi])[0] if i != a_i][0])
        p[a_i] += 1
        p[b_i] -= 1
    w = np.clip(np.rint(rng.normal(S0 / n, 10.0, (H, W))), 0, 255).astype(np.uint8)
    w[1:H - 1, 1:W - 1] = p.reshape(H - 2, W - 2)
    a = w[1:H - 1, 1:W - 1].astype(np.int64)
    if int(n * (a * a).sum() - a.sum() ** 2) != t:
        return None
    return w


ACCEPT_FEATURE_20 = [(0, 0, 20, 20, -1.0), (0, 0, 10, 10, 2.0)]


def accept_stage():
    return (-1.0, [([(0, -1, 0, 2.0 ** 100)], [1.0, 1.0])])     # value < 2^100 always -> leaf 1.0


def probe_gate():
    t0 = time.time()
    area = 324
    thr = gate_threshold(area)
    thr484 = gate_threshold(484)
    nf_max = (area // 2) ** 2 * 255 ** 2          # half pixels 0, half 255
    exh_bad = gate_exhaustive(area, thr, nf_max)
    log('gate: T324=%d (324^2*100=%d) T484=%d exhaustive mismatches=%d (nf<=%d)' % (
        thr, 324 * 324 * 100, thr484, exh_bad, nf_max))
    xml = write_tree_xml('accept_all_20.xml', 20, 20, [accept_stage()], [ACCEPT_FEATURE_20])
    cc = cv2.CascadeClassifier(xml)
    rng = np.random.default_rng(324)
    lo, hi = thr - 60, thr + 60
    reach = [t for t in range(lo, hi + 1) if residues(t, area)]
    wide = [t for t in range(thr - 3000, thr + 3001, 7) if residues(t, area)]
    designed = []
    for t in reach + wide:
        k = 0
        for _ in range(60):
            w = construct_window(t, rng)
            if w is not None:
                designed.append((t, w))
                k += 1
                if k == (3 if lo <= t <= hi else 1):
                    break
    mism = 0
    neg = {'nf > 0': 0, 'std >= 10': 0, 'default-cascade threshold nf > 23425600': 0}
    for t, w in designed:
        o = len(cc.detectMultiScale(w, 1.1, 0)) == 1
        mism += o != (t > thr)
        neg['nf > 0'] += o != (t > 0)
        neg['std >= 10'] += o != (np.sqrt(float(t)) / area >= 10.0)
        neg['default-cascade threshold nf > 23425600'] += o != (t > 23425600)
    # mosaic of all designed windows, golden accept-all detector vs OpenCV window by window
    cols = 16
    nrow = -(-len(designed) // cols)
    mos = np.full((nrow * 40, cols * 40), 128, np.uint8)
    for i, (t, w) in enumerate(designed):
        mos[40 * (i // cols):40 * (i // cols) + 20, 40 * (i % cols):40 * (i % cols) + 20] = w
    tc = T.load(xml)
    raw, tab = Dt.detect_raw(mos, tc)
    g = G.clip_rects(Dt.raw_to_rects(raw, tab), mos.shape[1], mos.shape[0])
    o = rl(cc.detectMultiScale(mos, 1.1, 0))
    mos_m = list_mism(g, o)
    nfs = sorted({t for t, _ in designed})
    return dict(area=area, normrect='(1,1,18,18)', float_rule='nf > 0 && 324*(double)(float)(1/sqrt((double)nf)) < 0.1',
                integer_threshold=thr, equals_324sq_x100=thr == 324 * 324 * 100, threshold_484=thr484,
                exhaustive_nf_max=nf_max, exhaustive_mismatches=exh_bad,
                threshold_reachable=bool(residues(thr, area)), threshold_plus1_reachable=bool(residues(thr + 1, area)),
                reachable_near=[t for t in reach if abs(t - thr) <= 12],
                designed_windows=len(designed), distinct_nf=len(nfs), designed_mismatches=mism,
                designed_pass=sum(t > thr for t, _ in designed), negative_controls=neg,
                mosaic='%dx%d' % mos.shape[::-1], mosaic_windows=max(len(g), len(o)), mosaic_mismatches=mos_m,
                runtime_s=round(time.time() - t0, 1))


# ============================================================ (b) tree semantics black-box
def scan_windows(img, W=20, H=20):
    """Variance-passing windows in OpenCV order: list of (ii, xs, ys, vnf) per scale + clipped rects."""
    h, w = img.shape
    per, rects = [], []
    for s in S.scale_table(w, h, 1.1, win=(W, H)):
        xs1 = np.arange(0, s.sw - W + 1, s.step)
        ys1 = np.arange(0, s.ylimit, s.step)
        if len(xs1) == 0 or len(ys1) == 0:
            continue
        p = R.resize(img, s.sw, s.sh)
        ii, sq = Dt.integral(p)
        YY, XX = np.meshgrid(ys1, xs1, indexing='ij')
        xs, ys = XX.ravel(), YY.ravel()
        sm = Dt.rect_sum(ii, xs, ys, 1, 1, W - 2, H - 2)
        q = Dt.rect_sum(sq, xs, ys, 1, 1, W - 2, H - 2)
        ok, vnf = Dt.compute_vnf((W - 2) * (H - 2) * q - sm * sm, (W - 2) * (H - 2))
        xs, ys, vnf = xs[ok], ys[ok], vnf[ok]
        per.append((ii, xs, ys, vnf))
        rects += [S.to_rect(s, int(x), int(y)) for x, y in zip(xs, ys)]
    return per, G.clip_rects(rects, w, h)


def stage1_sums(tc, per):
    return np.concatenate([tc.eval_stage(1, ii, xs, ys, vnf) for ii, xs, ys, vnf in per]) if per else np.zeros(0)


def digits(sums, ntrees, B):
    si = sums.astype(np.int64)
    assert np.all(si.astype(np.float64) == sums)
    return np.stack([(si // B ** j) % B for j in range(ntrees)], 1)


def run_group(xml, trees, B, test_imgs, scans):
    """trees: list of (nodes, leaf_count); returns (decisions, mism, rect_mism, neg dict)."""
    cc = cv2.CascadeClassifier(xml)
    assert not cc.empty()
    tc = T.load(xml)
    out = dict(decisions=0, mism=0, rect_mism=0, neg={k: 0 for k in T.RULE_VARIANTS}, windows=0)
    for key, img in test_imgs:
        per, rects = scans[key]
        objs, lev, lw = cc.detectMultiScale3(img, 1.1, 0, 0, (0, 0), (0, 0), True)
        o = rl(objs)
        lw = np.asarray(lw, np.float64).ravel()
        if o != rects:
            out['rect_mism'] += 1
            continue
        od = digits(lw, len(trees), B)
        gd = digits(stage1_sums(tc, per), len(trees), B)
        out['windows'] += len(o)
        out['decisions'] += od.size
        out['mism'] += int((od != gd).sum())
        for k, rule in T.RULE_VARIANTS.items():
            cd = digits(stage1_sums(tc.with_rule(rule), per), len(trees), B)
            out['neg'][k] += int((od != cd).sum())
    return out


def random_topology(rng, m):
    """Random binary tree with m internal nodes; root = node 0, other nodes and the m+1 leaves get
    random indices.  Returns list of (left, right) per node index in the OpenCV encoding."""
    # build shape: start with root, repeatedly expand a random leaf slot
    slots = [(0, 'L'), (0, 'R')]
    kids = {0: {}}
    order = [0]
    for _ in range(m - 1):
        i = int(rng.integers(len(slots)))
        par, side = slots.pop(i)
        nid = len(order)
        order.append(nid)
        kids[par][side] = ('n', nid)
        kids[nid] = {}
        slots += [(nid, 'L'), (nid, 'R')]
    perm = [0] + list(rng.permutation(np.arange(1, m)) if m > 1 else [])
    leaf_perm = list(rng.permutation(m + 1))
    li = 0
    nodes = [None] * m
    for nid in order:
        enc = []
        for side in 'LR':
            if side in kids[nid]:
                enc.append(int(perm[kids[nid][side][1]]))
            else:
                enc.append(-int(leaf_perm[li]))
                li += 1
        nodes[perm[nid]] = tuple(enc)
    return nodes


def tree_experiments(alt2, test_imgs, quick=False):
    t0 = time.time()
    scans = {k: scan_windows(img) for k, img in test_imgs}
    feats = [ACCEPT_FEATURE_20] + [T.tree_feature(alt2, f) for f in range(len(alt2.feat_rects))]
    res = {}
    # --- (1) every real alt2 tree, real thresholds/topology, leaves -> base-4 digits
    B, GRP = 4, 24
    K = alt2.nweak
    groups = range(0, K, GRP)
    if quick:
        groups = list(groups)[:3]
    agg = dict(trees=0, decisions=0, mism=0, rect_mism=0, windows=0, neg={k: 0 for k in T.RULE_VARIANTS})
    for gi, a in enumerate(groups):
        wcs = []
        for j, k in enumerate(range(a, min(a + GRP, K))):
            nodes = [(l, r, f + 1, t) for (l, r, f, t) in T.weak_nodes(alt2, k)]
            wcs.append((nodes, [float(i * B ** j) for i in range(len(nodes) + 1)]))
        xml = write_tree_xml('tree_real_g%02d.xml' % gi, 20, 20, [accept_stage(), (-1.0, wcs)], feats)
        o = run_group(xml, wcs, B, test_imgs, scans)
        agg['trees'] += len(wcs)
        for k in ('decisions', 'mism', 'rect_mism', 'windows'):
            agg[k] += o[k]
        for k in o['neg']:
            agg['neg'][k] += o['neg'][k]
    agg['images'] = len(test_imgs)
    res['real_alt2_trees'] = agg
    log('tree exp (real alt2 trees):', agg)
    # --- (2) random topologies with 1..4 nodes, random node/leaf numbering, ties forced
    B, GRP = 8, 16
    rng = np.random.default_rng(2026)
    ng = 2 if quick else 10
    agg = dict(trees=0, nodes_hist={}, decisions=0, mism=0, rect_mism=0, windows=0, ties=0,
               neg={k: 0 for k in T.RULE_VARIANTS})
    for gi in range(ng):
        key, img = test_imgs[gi % len(test_imgs)]
        per, _ = scans[key]
        wcs = []
        for j in range(GRP):
            m = int(rng.integers(1, 5))
            topo = random_topology(rng, m)
            nodes = []
            for (l, r) in topo:
                k = int(rng.integers(alt2.nweak))
                src = T.weak_nodes(alt2, k)[int(rng.integers(alt2.weak_node_cnt[k]))]
                f, thr = src[2], src[3]
                if rng.random() < 0.5 and per:
                    # tie: threshold = the exact float32 feature value of a real window of this image
                    si = int(rng.integers(len(per)))
                    ii, xs, ys, vnf = per[si]
                    if len(xs):
                        wi = int(rng.integers(len(xs)))
                        thr = float(alt2.feature_values(f, ii, xs[wi:wi + 1], ys[wi:wi + 1], vnf[wi:wi + 1])[0])
                        agg['ties'] += 1
                nodes.append((l, r, f + 1, thr))
            wcs.append((nodes, [float(i * B ** j) for i in range(m + 1)]))
            agg['nodes_hist'][m] = agg['nodes_hist'].get(m, 0) + 1
        xml = write_tree_xml('tree_rand_g%02d.xml' % gi, 20, 20, [accept_stage(), (-1.0, wcs)], feats)
        o = run_group(xml, wcs, B, [(key, img)], scans)
        agg['trees'] += len(wcs)
        for k in ('decisions', 'mism', 'rect_mism', 'windows'):
            agg[k] += o[k]
        for k in o['neg']:
            agg['neg'][k] += o['neg'][k]
    res['random_topologies'] = agg
    log('tree exp (random topologies):', agg)
    res['runtime_s'] = round(time.time() - t0, 1)
    return res


# ============================================================ (c) eyes in face crops
def eye_crops(imgs, max_faces):
    t0 = time.time()
    dflt = C.load(C.default_path())
    ccf = cv2.CascadeClassifier(C.default_path())
    eye_xml = HC + 'haarcascade_eye.xml'
    eye = C.load(eye_xml)
    cce = cv2.CascadeClassifier(eye_xml)
    out = dict(cascade='haarcascade_eye.xml', win='%dx%d' % (eye.win_w, eye.win_h), source_images=0,
               face_box_mismatch_images=0, faces=0, crop_sizes=[], raw_compared=0, raw_mismatches=0,
               raw_mismatch_faces=0, final_compared=0, final_mismatches=0, final_mismatch_faces=0,
               faces_with_eyes=0)
    # interleave the sizes; only images where OpenCV's default cascade finds faces are processed
    order = []
    for i in range(max(len(v) for v in imgs.values())):
        for wh in SIZES:
            if i < len(imgs[wh]):
                order.append((wh, imgs[wh][i]))
    for wh, (name, img) in order:
        if out['faces'] >= max_faces:
            break
        o_f = rl(ccf.detectMultiScale(img))
        if not o_f:
            continue
        raw, tab = Dt.detect_raw(img, dflt)
        g_f = G.postprocess(Dt.raw_to_rects(raw, tab), *wh)
        out['source_images'] += 1
        if g_f != o_f:
            out['face_box_mismatch_images'] += 1
        for (x, y, w, h) in g_f:
            roi = np.ascontiguousarray(img[y:y + h, x:x + w])
            rr, tb = Dt.detect_raw(roi, eye)
            rects = Dt.raw_to_rects(rr, tb)
            gr = G.clip_rects(rects, w, h)
            orr = rl(cce.detectMultiScale(roi, 1.1, 0))
            gf = G.postprocess(rects, w, h)
            of = rl(cce.detectMultiScale(roi))
            mr, mf = list_mism(gr, orr), list_mism(gf, of)
            out['faces'] += 1
            out['crop_sizes'].append(w)
            out['raw_compared'] += max(len(gr), len(orr))
            out['raw_mismatches'] += mr
            out['raw_mismatch_faces'] += mr > 0
            out['final_compared'] += max(len(gf), len(of))
            out['final_mismatches'] += mf
            out['final_mismatch_faces'] += mf > 0
            out['faces_with_eyes'] += len(of) > 0
    cs = out.pop('crop_sizes')
    out['crop_size_min_max'] = [int(min(cs)), int(max(cs))] if cs else None
    out['runtime_s'] = round(time.time() - t0, 1)
    log('eyes:', out)
    return out


# ============================================================ cascade facts for the RTL notes
def cascade_facts(path):
    tc = T.load(path)
    leaf = tc.leaves.astype(np.float64) * 2.0 ** C.FIX_SHIFT
    sthr = tc.stage_thr_eff.astype(np.float64) * 2.0 ** C.FIX_SHIFT
    nthr = tc.node_thr.astype(np.float64) * 2.0 ** C.FIX_SHIFT
    wts = sorted({tuple(float(v) for v in tc.feat_weights[i, :tc.feat_nrects[i]]) for i in range(len(tc.feat_rects))})
    return dict(file=os.path.basename(path), win='%dx%d' % (tc.win_w, tc.win_h), stages=int(tc.nstages),
                weak_classifiers=int(tc.nweak), nodes=int(len(tc.node_thr)), max_nodes_per_tree=tc.max_nodes,
                leaves=int(len(tc.leaves)), features=int(len(tc.feat_rects)),
                weight_tuples=[list(w) for w in wts],
                leaves_exact_2m38=bool(np.all(leaf == np.round(leaf))),
                stage_thr_exact_2m38=bool(np.all(sthr == np.round(sthr))),
                max_abs_leaf=float(np.abs(tc.leaves).max()),
                node_thr_min_max=[float(tc.node_thr.min()), float(tc.node_thr.max())],
                max_weak_per_stage=int(tc.stage_count.max()),
                node_thr_exact_2m38=bool(np.all(nthr == np.round(nthr))))


# ============================================================ report
def write_md(rep, fname):
    L = ['# Stretch item 2: other OpenCV cascades on the golden model', '',
         'OpenCV %s, single thread; %d images per size (%s), strided over the 300-image G1 dataset. '
         'Lists compared in order (golden vs `detectMultiScale(img,1.1,0)` for raw windows, '
         '`detectMultiScale(img)` for final boxes).' % (
             cv2.__version__, rep['n_per_size'], ', '.join('%dx%d' % s for s in SIZES)), '',
         '| cascade | window | model | images | raw windows compared | raw mismatches | final boxes compared | '
         'final mismatches | runtime |', '|---|---|---|---|---|---|---|---|---|']
    for k in ('alt', 'alt2'):
        r = rep[k]
        L.append('| %s | %s | %s | %d | %d | %d | %d | %d | %.0f s |' % (
            r['cascade'], r['win'], r['model'], r['images'], r['raw_compared'], r['raw_mismatches'],
            r['final_compared'], r['final_mismatches'], sum(p['runtime_s'] for p in r['per_size'].values())))
    e = rep['eye']
    L.append('| %s (in %d default-cascade face crops, %d-%d px) | %s | stumps | %d crops | %d | %d | %d | %d | %.0f s |' % (
        e['cascade'], e['faces'], *(e['crop_size_min_max'] or [0, 0]), e['win'], e['faces'], e['raw_compared'],
        e['raw_mismatches'], e['final_compared'], e['final_mismatches'], e['runtime_s']))
    L += ['', 'Per size:', '', '| cascade | size | images | raw compared | raw mism | final compared | final mism |',
          '|---|---|---|---|---|---|---|']
    for k in ('alt', 'alt2'):
        for sz, p in rep[k]['per_size'].items():
            L.append('| %s | %s | %d | %d | %d | %d | %d |' % (rep[k]['cascade'], sz, p['images'], p['raw_compared'],
                                                         p['raw_mismatches'], p['final_compared'], p['final_mismatches']))
    L.append('')
    L.append('Eye crops: %d source images with faces (face boxes golden vs OpenCV mismatching images: %d); '
             '%d crops with >= 1 final eye box.' % (e['source_images'], e['face_box_mismatch_images'], e['faces_with_eyes']))
    g = rep['gate324']
    L += ['', '## Variance gate for the 20x20 cascades (normrect (1,1,18,18), area 324)', '',
          '- Float rule `%s` is equivalent to the integer rule **nf > %d** (= 324^2 * 100 = 3240^2: %s); '
          'checked exhaustively for every nf in [1, %d]: %d mismatches. (Same derivation for area 484 gives '
          'nf > %d; the default-cascade RTL uses 23425600 = 484^2*100, equivalent there only because '
          '23425601 is unreachable.)' % (
              g['float_rule'], g['integer_threshold'], g['equals_324sq_x100'], g['exhaustive_nf_max'],
              g['exhaustive_mismatches'], g['threshold_484']),
          '- nf = %d reachable: %s; nf = %d reachable: %s; reachable nf within +-12: %s.' % (
              g['integer_threshold'], g['threshold_reachable'], g['integer_threshold'] + 1,
              g['threshold_plus1_reachable'], g['reachable_near']),
          '- OpenCV (accept-all 20x20 cascade) on %d designed windows with exact nf (%d distinct values, all reachable '
          'nf within +-60 of the threshold plus a +-3000 sweep): %d mismatches (%d pass). Mosaic %s: %d windows, %d mismatches.' % (
              g['designed_windows'], g['distinct_nf'], g['designed_mismatches'], g['designed_pass'], g['mosaic'],
              g['mosaic_windows'], g['mosaic_mismatches']),
          '- Negative controls (mismatches, should be > 0): %s' % ', '.join('%s: %d' % kv for kv in g['negative_controls'].items())]
    t = rep['tree_rule']
    L += ['', '## Tree rule (haarcascade_frontalface_alt2.xml), determined black-box', '', rep['tree_rule_text'], '',
          '| experiment | trees | images | windows | leaf decisions | mismatches | rect-list mismatches |',
          '|---|---|---|---|---|---|---|']
    for k in ('real_alt2_trees', 'random_topologies'):
        a = t[k]
        L.append('| %s | %d | %s | %d | %d | %d | %d |' % (k, a['trees'], a.get('images', '1 per group'), a['windows'],
                                                      a['decisions'], a['mism'], a['rect_mism']))
    L += ['', 'Random topologies: nodes per tree histogram %s, %d thresholds set to an exact float32 feature value of '
          'a real window (forced ties).' % (t['random_topologies']['nodes_hist'], t['random_topologies']['ties']), '',
          'Negative controls (leaf decisions that differ from OpenCV; must be > 0):', '',
          '| control | real alt2 trees | random topologies |', '|---|---|---|']
    for k in T.RULE_VARIANTS:
        L.append('| %s | %d | %d |' % (k, t['real_alt2_trees']['neg'][k], t['random_topologies']['neg'][k]))
    L += ['', '## Cascade facts (for the RTL notes)', '',
          '| file | win | stages | weak | nodes | max nodes/tree | features | weight tuples | leaves exact 2^-38 | '
          'stage thr exact 2^-38 | max weak/stage |', '|---|---|---|---|---|---|---|---|---|---|---|']
    for f in rep['facts']:
        L.append('| %s | %s | %d | %d | %d | %d | %d | %s | %s | %s | %d |' % (
            f['file'], f['win'], f['stages'], f['weak_classifiers'], f['nodes'], f['max_nodes_per_tree'], f['features'],
            ' '.join('(%s)' % ','.join('%g' % v for v in w) for w in f['weight_tuples']), f['leaves_exact_2m38'],
            f['stage_thr_exact_2m38'], f['max_weak_per_stage']))
    L += ['', 'Total runtime %.0f s.' % rep['runtime_s'], '']
    open(os.path.join(REPORTS, fname), 'w').write('\n'.join(L))


TREE_RULE_TEXT = (
    'Per weak classifier start at node 0; value = (float)(weighted integer rect sum * vnf) (float32, as for '
    'stumps); next = (value < threshold) ? left : right (strict <); next > 0 continues at node `next` '
    '(index within the tree, any order); next <= 0 stops with leafValues[-next]. The leaf is added to the '
    'double stage sum (XML order); the stage rejects if sum < (float)(stageThreshold - 1e-5f). '
    'For alt2 both encodings occur: "0 1 f0 t0 -1 -2 f1 t1" (value<t0 -> leaf0, else node1: <t1 -> leaf1 else '
    'leaf2) and "1 0 f0 t0 -1 -2 f1 t1" (value<t0 -> node1: <t1 -> leaf1 else leaf2; else leaf0).')


def main():
    global T0
    ap = argparse.ArgumentParser()
    ap.add_argument('--n', type=int, default=100, help='images per size')
    ap.add_argument('--faces', type=int, default=60)
    ap.add_argument('--quick', action='store_true')
    a = ap.parse_args()
    if a.quick:
        a.n, a.faces = 4, 6
    T0 = time.time()
    rep = dict(opencv=cv2.__version__, n_per_size=a.n, sizes=['%dx%d' % s for s in SIZES])
    rep['facts'] = [cascade_facts(HC + f) for f in ('haarcascade_frontalface_default.xml',
                                                    'haarcascade_frontalface_alt.xml',
                                                    'haarcascade_frontalface_alt2.xml', 'haarcascade_eye.xml')]
    rep['gate324'] = probe_gate()
    imgs = images(a.n)
    alt2 = T.load(HC + 'haarcascade_frontalface_alt2.xml')
    timgs = [('%dx%d/%s' % ((320, 240) + (n,)), im) for n, im in DS.get_dataset(320, 240)
             if n in ('photo_astronaut', 'photo_coffee', 'photo_chelsea', 'photo_camera', 'scene_000', 'scene_003')]
    rep['tree_rule'] = tree_experiments(alt2, timgs, a.quick)
    rep['tree_rule_text'] = TREE_RULE_TEXT
    alt_xml = HC + 'haarcascade_frontalface_alt.xml'
    rep['alt'] = compare_cascade('alt', C.load(alt_xml), alt_xml, imgs)
    rep['alt']['model'] = 'stumps (cascade.load + detect, unchanged)'
    alt2_xml = HC + 'haarcascade_frontalface_alt2.xml'
    rep['alt2'] = compare_cascade('alt2', alt2, alt2_xml, imgs)
    rep['alt2']['model'] = '2-node trees (tree.load)'
    rep['eye'] = eye_crops(imgs, a.faces)
    rep['runtime_s'] = round(time.time() - T0, 1)
    ok = (rep['alt']['raw_mismatches'] + rep['alt']['final_mismatches'] + rep['alt2']['raw_mismatches']
          + rep['alt2']['final_mismatches'] + rep['eye']['raw_mismatches'] + rep['eye']['final_mismatches']
          + rep['gate324']['designed_mismatches'] + rep['gate324']['mosaic_mismatches']
          + rep['gate324']['exhaustive_mismatches'] + rep['tree_rule']['real_alt2_trees']['mism']
          + rep['tree_rule']['random_topologies']['mism'] + rep['tree_rule']['real_alt2_trees']['rect_mism']
          + rep['tree_rule']['random_topologies']['rect_mism'] + rep['eye']['face_box_mismatch_images']) == 0
    rep['pass'] = ok
    name = 'stretch_cascades' + ('_quick' if a.quick else '')
    with open(os.path.join(REPORTS, name + '.json'), 'w') as f:
        json.dump(rep, f, indent=1, default=lambda o: o.item() if hasattr(o, 'item') else str(o))
    write_md(rep, name + '.md')
    log('PASS' if ok else 'FAIL', 'report:', os.path.join(REPORTS, name + '.json'))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
