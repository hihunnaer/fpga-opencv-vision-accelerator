"""Bit-exact golden model of the raw window classifier of cv::CascadeClassifier (HAAR, stumps).

detect_raw(img, casc, ...) returns the raw window list in single-thread OpenCV order
(scale ascending, then y, then x) as tuples (scale_index, x, y), plus statistics.
Vectorised over windows with numpy; every arithmetic step follows the OpenCV types:
  * integral images: exact integers
  * nf = A*sqsum - sum^2 (exact integer); vnf = (float)(1/sqrt((double)nf))
  * variance gate: nf > 0 and A*(double)vnf < 0.1
  * value = (float)(v * vnf) in float32 (v = exact integer weighted rect sum)
  * stump: value < thr -> left leaf else right leaf
  * stage sum accumulated in double in XML order; reject if sum < (float)(thr - 1e-5f)
  * stage-0 reject skips the next x position on the same row
"""
from dataclasses import dataclass, field

import numpy as np

from . import resize as R
from . import scales as S


@dataclass
class Stats:
    positions: int = 0          # grid positions (after stripe rule)
    evaluated: int = 0          # positions actually evaluated (after skip rule)
    var_reject: int = 0
    stage_enter: np.ndarray = None   # windows entering stage k (k = 0..S-1)
    passed: int = 0
    stumps: int = 0
    rects: int = 0
    skipped: int = 0
    # hardware view: windows that passed the variance gate (all of them enter the
    # engine queue, including ones later cancelled by the skip rule)
    hw_queue: int = 0


def integral(p):
    h, w = p.shape
    ii = np.zeros((h + 1, w + 1), np.int64)
    sq = np.zeros((h + 1, w + 1), np.int64)
    a = p.astype(np.int64)
    ii[1:, 1:] = a.cumsum(0).cumsum(1)
    sq[1:, 1:] = (a * a).cumsum(0).cumsum(1)
    return ii, sq


def rect_sum(ii, xs, ys, rx, ry, rw, rh):
    return (ii[ys + ry + rh, xs + rx + rw] - ii[ys + ry, xs + rx + rw]
            - ii[ys + ry + rh, xs + rx] + ii[ys + ry, xs + rx])


def compute_vnf(nf, area):
    """Returns (pass_mask, vnf float32 array)."""
    nfd = nf.astype(np.float64)
    pos = nf > 0
    vnf = np.ones(nf.shape, np.float32)
    vnf[pos] = (1.0 / np.sqrt(nfd[pos])).astype(np.float32)
    ok = pos & (area * vnf.astype(np.float64) < 0.1)
    return ok, vnf


def eval_stage(casc, s, ii, xs, ys, vnf, stats=None):
    """Return the double stage sum for windows (xs, ys) at stage s."""
    ev = getattr(casc, 'eval_stage', None)      # tree cascades (tree.TreeCascade) evaluate themselves
    if ev is not None:
        return ev(s, ii, xs, ys, vnf, stats)
    a, n = int(casc.stage_start[s]), int(casc.stage_count[s])
    acc = np.zeros(len(xs), np.float64)
    for i in range(a, a + n):
        v = np.zeros(len(xs), np.float32)
        for k in range(int(casc.nrects[i])):
            rx, ry, rw, rh = (int(t) for t in casc.rects[i, k])
            sk = rect_sum(ii, xs, ys, rx, ry, rw, rh).astype(np.float32)
            v = v + casc.weights[i, k] * sk           # float32, exact here
        val = v * vnf                                  # float32 multiply (RNE)
        acc = acc + np.where(val < casc.thr[i], np.float64(casc.left[i]), np.float64(casc.right[i]))
    if stats is not None:
        stats.stumps += n * len(xs)
        stats.rects += int(casc.nrects[a:a + n].sum()) * len(xs)
    return acc


def detect_scale(p, casc, scale, max_stages=None, stats=None, rec=None):
    """Windows for one scaled image p (uint8 H'xW').  Returns list of (x, y)."""
    ww, wh = casc.win_w, casc.win_h
    nst = casc.nstages if max_stages is None else min(max_stages, casc.nstages)
    sh, sw = p.shape
    step = scale.step
    xs1 = np.arange(0, sw - ww + 1, step)
    ys1 = np.arange(0, scale.ylimit, step)
    if len(xs1) == 0 or len(ys1) == 0:
        return []
    ii, sq = integral(p)
    YY, XX = np.meshgrid(ys1, xs1, indexing='ij')
    xs, ys = XX.ravel(), YY.ravel()
    nw, nh = ww - 2, wh - 2
    area = nw * nh
    s = rect_sum(ii, xs, ys, 1, 1, nw, nh)
    q = rect_sum(sq, xs, ys, 1, 1, nw, nh)
    nf = area * q - s * s
    ok, vnf = compute_vnf(nf, area)
    # stage 0 on every variance-passing grid position (speculatively)
    idx = np.nonzero(ok)[0]
    s0 = np.zeros(len(xs), np.float64)
    s0[idx] = eval_stage(casc, 0, ii, xs[idx], ys[idx], vnf[idx])
    rej0 = np.zeros(len(xs), bool)
    rej0[idx] = s0[idx] < np.float64(casc.stage_thr_eff[0])
    # skip rule: sequential along each row
    nx = len(xs1)
    okg = ok.reshape(-1, nx)
    rejg = rej0.reshape(-1, nx)
    evalg = np.ones_like(okg)
    for r in range(okg.shape[0]):
        prev_skip_next = False
        for c in range(nx):
            if prev_skip_next:
                evalg[r, c] = False
                prev_skip_next = False
                continue
            prev_skip_next = bool(okg[r, c] and rejg[r, c])
    ev = evalg.ravel()
    if stats is not None:
        stats.positions += len(xs)
        stats.evaluated += int(ev.sum())
        stats.skipped += int((~ev).sum())
        stats.var_reject += int((ev & ~ok).sum())
        stats.hw_queue += int(ok.sum())
    alive = np.nonzero(ev & ok)[0]
    if stats is not None:
        stats.stage_enter[0] += len(alive)
        stats.stumps += int(casc.stage_count[0]) * len(alive)
        stats.rects += int(casc.nrects[:casc.stage_count[0]].sum()) * len(alive)
    stage_exit = {}
    if nst >= 1:
        keep = ~rej0[alive]
        for w in alive[~keep]:
            stage_exit[int(w)] = 0
        alive = alive[keep]
    for st in range(1, nst):
        if len(alive) == 0:
            break
        if stats is not None:
            stats.stage_enter[st] += len(alive)
        acc = eval_stage(casc, st, ii, xs[alive], ys[alive], vnf[alive], stats)
        keep = ~(acc < np.float64(casc.stage_thr_eff[st]))
        for w in alive[~keep]:
            stage_exit[int(w)] = st
        alive = alive[keep]
    alive = np.sort(alive)
    if stats is not None:
        stats.passed += len(alive)
    if rec is not None:
        rec.append(dict(xs=xs, ys=ys, nf=nf, ok=ok, vnf=vnf, ev=ev, exit=stage_exit, alive=alive))
    return [(int(xs[w]), int(ys[w])) for w in alive]


def detect_raw(img, casc, scaleFactor=1.1, minSize=(0, 0), maxSize=(0, 0), max_stages=None,
               stats=None, rec=None, table=None):
    H, W = img.shape
    if table is None:
        table = S.scale_table(W, H, scaleFactor, minSize, maxSize, (casc.win_w, casc.win_h))
    if stats is not None and stats.stage_enter is None:
        stats.stage_enter = np.zeros(casc.nstages, np.int64)
    out = []
    for si, sc in enumerate(table):
        p = R.resize(img, sc.sw, sc.sh)
        for (x, y) in detect_scale(p, casc, sc, max_stages, stats, rec):
            out.append((si, x, y))
    return out, table


def raw_to_rects(raw, table):
    return [S.to_rect(table[si], x, y) for (si, x, y) in raw]
