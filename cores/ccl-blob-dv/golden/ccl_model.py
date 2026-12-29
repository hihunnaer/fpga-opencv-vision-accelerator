"""Bit/cycle-accurate streaming reference model of the ccl-blob-dv pipeline.

Mirrors docs/spec.md exactly: label allocation order, union-by-smaller-root, first-hop path
compression, feature merge on union, run flush, EOF scan order and the stall-cycle cost model.
Pure Python + NumPy (int64 everywhere: NumPy 2 weak-scalar promotion would silently wrap uint8).
"""
from __future__ import annotations

import numpy as np

# stall costs (docs/spec.md 3.3)
C_UNION = 4
C_FLUSH = 3
C_ROWPREP = 4


def binarize(img, thresh=127, polarity=0, mask_mode=0):
    img = np.asarray(img)
    assert img.dtype == np.uint8, img.dtype
    if mask_mode:
        return (img.astype(np.int64) & 1).astype(np.uint8)
    fg = img.astype(np.int64) > int(thresh)
    if polarity:
        fg = ~fg
    return fg.astype(np.uint8)


def _win(m, op, outside):
    h, w = m.shape
    p = np.full((h + 2, w + 2), outside, dtype=np.int64)
    p[1:-1, 1:-1] = m
    acc = None
    for dy in range(3):
        for dx in range(3):
            s = p[dy:dy + h, dx:dx + w]
            acc = s.copy() if acc is None else (np.minimum(acc, s) if op == "min" else np.maximum(acc, s))
    return acc.astype(np.uint8)


def morph_open3(mask):
    """3x3 opening: erode with outside=1, then dilate with outside=0 (cv2 default borders)."""
    m = np.asarray(mask).astype(np.int64)
    return _win(_win(m, "min", 1), "max", 0)


def _merge(a, b):
    if a[0] == 0:
        return list(b)
    if b[0] == 0:
        return list(a)
    return [a[0] + b[0], min(a[1], b[1]), max(a[2], b[2]), min(a[3], b[3]), max(a[4], b[4]),
            a[5] + b[5], a[6] + b[6]]


class CCLResult(dict):
    pass


def ccl_stream(mask, max_labels=4096, min_area=0, collect_trace=False):
    """Run the single-pass union-find CCL exactly as cca_core does.

    Returns dict with keys: blobs (list of (xmin,ymin,w,h,area,sum_x,sum_y) in emission order),
    labels_used, overflow, stall_cycles, merges_per_row (list), max_chain (max find depth seen +1 chain len),
    find_depths (histogram dict), unions, finds.
    """
    m = np.asarray(mask)
    assert m.ndim == 2
    H, W = m.shape
    mm = (m.astype(np.int64) != 0)
    rows = [list(map(bool, r)) for r in mm]

    MT = {}
    FT = {}
    LB = [0] * W
    next_label = 1
    overflow = False
    stalls = 0
    first = True
    nunion = 0
    nfind = 0
    find_depths = {}
    merges_per_row = []
    trace = [] if collect_trace else None
    max_union_chain = 0

    def find(r):
        nonlocal stalls, nfind
        depth = 0
        p = MT[r]
        cur = r
        while p != cur:
            cur = p
            p = MT[cur]
            depth += 1
        root = cur
        if depth >= 2:
            MT[r] = root
        stalls_add = depth + 3  # read, speculative chase, one registered decision per hop
        nfind += 1
        find_depths[depth] = find_depths.get(depth, 0) + 1
        return root, stalls_add

    total_pixels = W * H
    accepted = 0
    for y in range(H):
        row_merges = 0
        if y > 0:
            # row prep
            st = C_ROWPREP
            rawB = LB[0]
            rawC = LB[1] if W > 1 else 0
            B = 0
            if rawB:
                B, s = find(rawB)
                st += s
            if rawC == 0:
                C = 0
            elif rawC == rawB:
                C = B
            else:
                C, s = find(rawC)
                st += s
            stalls += st
        else:
            rawB = rawC = 0
            B = C = 0
        A = 0
        D = 0
        run = None  # [area, xmin, xmax, sum_x, sum_y]
        for x in range(W):
            p = rows[y][x]
            accepted += 1
            st = 0
            # raw C' read for the next pixel (LB[x+2] of previous row) BEFORE writing LB[x]
            if y > 0 and x + 2 < W:
                rawN = LB[x + 2]
            else:
                rawN = 0
            lo = hi = 0
            L = 0
            if p:
                X = D if D else A
                if D:
                    L = D
                elif A:
                    L = A
                elif B:
                    L = B
                elif C:
                    L = C
                else:
                    if next_label >= max_labels:
                        overflow = True
                        L = 0
                    else:
                        L = next_label
                        next_label += 1
                        MT[L] = L
                        FT[L] = [0] * 7
                if X and C and C != X:
                    lo, hi = min(X, C), max(X, C)
                    L = lo
            # run handling
            flush_root = 0
            if L:
                if run is None:
                    run = [1, x, x, x, y]
                else:
                    run[0] += 1
                    run[2] = x
                    run[3] += x
                    run[4] += y
            else:
                if run is not None:
                    flush_root = D  # D is the run's root
                    run_to_flush = run
                    run = None
            LB[x] = L
            # union
            if hi:
                MT[hi] = lo
                FT[lo] = _merge(FT[hi], FT[lo])
                A = lo if A == hi else A
                B = lo if B == hi else B
                C = lo if C == hi else C
                D = lo if D == hi else D
                st += C_UNION
                nunion += 1
                row_merges += 1
                if trace is not None:
                    trace.append(("union", x, y, hi, lo))
            newD = L
            if x == W - 1 and run is not None:
                flush_root = newD
                run_to_flush = run
                run = None
            if flush_root:
                r = run_to_flush
                FT[flush_root] = _merge(FT[flush_root], [r[0], r[1], r[2], y, y, r[3], r[4]])
                st += C_FLUSH
            # next window
            if x < W - 1:
                nA, nB, nD = B, C, newD
                if rawN == 0:
                    nC = 0
                elif rawN == rawC:
                    nC = nB
                else:
                    nC, s = find(rawN)
                    st += s
                A, B, C, D = nA, nB, nC, nD
                rawC = rawN
            if trace is not None:
                trace.append(("pix", x, y, int(L), list(LB), [MT.get(i, 0) for i in range(next_label)]))
            if accepted < total_pixels:
                stalls += st
        merges_per_row.append(row_merges)

    # EOF scan
    blobs = []
    if not overflow:
        for l in range(1, next_label):
            if MT[l] == l:
                f = FT[l]
                if f[0] >= min_area:
                    blobs.append((f[1], f[3], f[2] - f[1] + 1, f[4] - f[3] + 1, f[0], f[5], f[6]))
    # union chain depth: max depth of the MT forest just before the scan
    def depth_of(l):
        d = 0
        while MT[l] != l:
            l = MT[l]
            d += 1
        return d
    max_chain = max([depth_of(l) for l in range(1, next_label)], default=0)
    max_find_depth = max(find_depths, default=0)
    res = CCLResult(blobs=blobs if not overflow else [], labels_used=next_label - 1, overflow=overflow,
                    stall_cycles=stalls, merges_per_row=merges_per_row, find_depths=find_depths,
                    unions=nunion, finds=nfind, max_chain=max_chain,
                    max_find_depth=max_find_depth)
    if trace is not None:
        res["trace"] = trace
    return res


def pipeline(img, thresh=127, polarity=0, mask_mode=0, morph_en=0, max_labels=4096, min_area=0):
    m = binarize(img, thresh, polarity, mask_mode)
    if morph_en:
        m = morph_open3(m)
    return ccl_stream(m, max_labels=max_labels, min_area=min_area)


def blobs_from_label_image(labels, n):
    """Blob multiset (xmin,ymin,w,h,area,sum_x,sum_y) from a label image (used for OpenCV/oracle compare)."""
    labels = np.asarray(labels).astype(np.int64)
    H, W = labels.shape
    ys, xs = np.mgrid[0:H, 0:W]
    out = []
    flat = labels.ravel()
    area = np.bincount(flat, minlength=n)
    sx = np.bincount(flat, weights=xs.ravel().astype(np.float64), minlength=n)
    sy = np.bincount(flat, weights=ys.ravel().astype(np.float64), minlength=n)
    for l in range(1, n):
        if area[l] == 0:
            continue
        yy, xx = np.nonzero(labels == l)
        out.append((int(xx.min()), int(yy.min()), int(xx.max() - xx.min() + 1), int(yy.max() - yy.min() + 1),
                    int(area[l]), int(round(sx[l])), int(round(sy[l]))))
    return out


def opencv_blobs(mask, min_area=0):
    import cv2
    m = (np.asarray(mask) != 0).astype(np.uint8)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    lab = lab.astype(np.int64)
    H, W = m.shape
    ys, xs = np.mgrid[0:H, 0:W]
    flat = lab.ravel()
    sx = np.bincount(flat, weights=xs.ravel().astype(np.int64), minlength=n).astype(np.int64)
    sy = np.bincount(flat, weights=ys.ravel().astype(np.int64), minlength=n).astype(np.int64)
    out = []
    for l in range(1, n):
        x, y, w, h, a = (int(v) for v in stats[l])
        if a >= min_area:
            out.append((x, y, w, h, a, int(sx[l]), int(sy[l])))
    return out


def multiset_equal(a, b):
    return sorted(map(tuple, a)) == sorted(map(tuple, b))
