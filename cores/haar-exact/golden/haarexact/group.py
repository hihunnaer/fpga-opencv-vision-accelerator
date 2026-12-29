"""Pure-Python cv::groupRectangles (eps, groupThreshold) and the detectMultiScale post-processing."""
import numpy as np


def _similar(a, b, eps):
    delta = eps * (min(a[2], b[2]) + min(a[3], b[3])) * 0.5
    return (abs(a[0] - b[0]) <= delta and abs(a[1] - b[1]) <= delta and
            abs(a[0] + a[2] - b[0] - b[2]) <= delta and abs(a[1] + a[3] - b[1] - b[3]) <= delta)


def partition(rects, eps):
    """Connected components of the 'similar' relation.  Labels numbered in order of
    first appearance (i.e. sorted by the smallest input index of each class)."""
    n = len(rects)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(n):
        for j in range(i + 1, n):
            if _similar(rects[i], rects[j], eps):
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[max(ri, rj)] = min(ri, rj)
    labels = [0] * n
    remap = {}
    for i in range(n):
        r = find(i)
        if r not in remap:
            remap[r] = len(remap)
        labels[i] = remap[r]
    return labels, len(remap)


def group_rectangles(rects, groupThreshold, eps=0.2):
    """Returns (rects, weights) exactly like cv2.groupRectangles (as Python lists)."""
    rects = [tuple(int(v) for v in r) for r in rects]
    if groupThreshold <= 0 or not rects:
        return rects, [1] * len(rects)
    labels, ncls = partition(rects, eps)
    sums = [[0, 0, 0, 0] for _ in range(ncls)]
    cnt = [0] * ncls
    for r, l in zip(rects, labels):
        for k in range(4):
            sums[l][k] += r[k]
        cnt[l] += 1
    avg = []
    for c in range(ncls):
        s = np.float32(1.0) / np.float32(cnt[c])
        avg.append(tuple(int(np.rint(np.float32(sums[c][k]) * s)) for k in range(4)))
    out, w = [], []
    for i in range(ncls):
        r1, n1 = avg[i], cnt[i]
        if n1 <= groupThreshold:
            continue
        keep = True
        for j in range(ncls):
            n2 = cnt[j]
            if j == i or n2 <= groupThreshold:
                continue
            r2 = avg[j]
            dx = int(np.rint(r2[2] * eps))
            dy = int(np.rint(r2[3] * eps))
            if (r1[0] >= r2[0] - dx and r1[1] >= r2[1] - dy and
                    r1[0] + r1[2] <= r2[0] + r2[2] + dx and r1[1] + r1[3] <= r2[1] + r2[3] + dy and
                    (n2 > max(3, n1) or n1 < 3)):
                keep = False
                break
        if keep:
            out.append(r1)
            w.append(n1)
    return out, w


def clip_rects(rects, W, H):
    out = []
    for (x, y, w, h) in rects:
        x0, y0 = max(x, 0), max(y, 0)
        x1, y1 = min(x + w, W), min(y + h, H)
        if x1 > x0 and y1 > y0:
            out.append((x0, y0, x1 - x0, y1 - y0))
    return out


def postprocess(raw_rects, W, H, minNeighbors=3, eps=0.2):
    g, _ = group_rectangles(raw_rects, minNeighbors, eps)
    return clip_rects(g, W, H)
