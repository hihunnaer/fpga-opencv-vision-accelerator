"""Bit-exact model of cv::approxPolyDP (geometry/src/approx.cpp, OpenCV 5.1.0) for
closed integer contours, plus the aruco quad filter of _findMarkerContours.

Every quantity inside approxPolyDP_ for Point (int) input is an integer held in a
double (exact, < 2^53) *except* eps. The three comparisons against eps are done
through fp64.{fmul,le_int} so the same integer-only formulation is used by the
RTL (rtl/ae_fp64mul.v, rtl/ae_polyfit.v).
"""
import numpy as np
from . import fp64


def approx_poly_dp_closed(pts, eps, stats=None, max_out=None):
    """pts: (N,2) int sequence; eps: python float (the epsilon argument).
    Returns list of (x,y) tuples exactly as cv2.approxPolyDP(pts, eps, True).
    If max_out is given, aborts and returns None as soon as (written + stacked)
    exceeds max_out (hardware early-exit; only used when caller needs <= 4 points
    after clean-up, see quad_from_contour)."""
    P = [(int(p[0]), int(p[1])) for p in pts]
    count = len(P)
    if count == 0:
        return []
    E = fp64.fmul(fp64.f2b(eps), fp64.f2b(eps))       # eps *= eps
    Eh = fp64.half(E)                                 # 0.5*eps
    st = stats if stats is not None else {}
    st.setdefault("pts_read", 0)
    st.setdefault("slices", 0)

    dst = []
    stack = []
    init_iters = 3
    pos = 0
    rs_start = 0
    le_eps = False
    start_pt = (-1000000, -1000000)
    # 1. two farthest points (closed contour)
    for _ in range(init_iters):
        max_dist = 0
        pos = (pos + rs_start) % count
        start_pt = P[pos]
        pos += 1
        if pos >= count:
            pos = 0
        for j in range(1, count):
            pt = P[pos]
            pos += 1
            if pos >= count:
                pos = 0
            dx = pt[0] - start_pt[0]
            dy = pt[1] - start_pt[1]
            dist = dx * dx + dy * dy
            if dist > max_dist:
                max_dist = dist
                rs_start = j
        st["pts_read"] += count
        le_eps = fp64.le_int(max_dist, E)
    if not le_eps:
        s_start = pos % count
        far = (rs_start + s_start) % count
        stack.append((far, s_start))    # right_slice (start=far, end=pos)
        stack.append((s_start, far))    # slice
    else:
        dst.append(start_pt)
    # 3. recursion
    while stack:
        if max_out is not None and len(dst) + len(stack) > max_out:
            return None
        s0, s1 = stack.pop()
        st["slices"] += 1
        end_pt = P[s1]
        pos = s0
        start_pt = P[pos]
        pos += 1
        if pos >= count:
            pos = 0
        if pos != s1:
            dx = end_pt[0] - start_pt[0]
            dy = end_pt[1] - start_pt[1]
            seg = dx * dx + dy * dy
            assert dx != 0 or dy != 0
            mx = 0
            far = None
            while pos != s1:
                pt = P[pos]
                pos += 1
                if pos >= count:
                    pos = 0
                st["pts_read"] += 1
                ax = pt[0] - start_pt[0]
                ay = pt[1] - start_pt[1]
                proj = ax * dx + ay * dy
                if proj < 0:
                    d2 = (ax * ax + ay * ay) * seg
                elif proj > seg:
                    bx_ = pt[0] - end_pt[0]
                    by_ = pt[1] - end_pt[1]
                    d2 = (bx_ * bx_ + by_ * by_) * seg
                else:
                    c = ay * dx - ax * dy
                    d2 = c * c
                if d2 > mx:
                    mx = d2
                    far = (pos + count - 1) % count
            le = fp64.le_int(mx, fp64.fmul(E, fp64.i2d(seg)))
        else:
            le = True
            start_pt = P[s0]
        if le:
            dst.append(start_pt)
        else:
            stack.append((far, s1))
            stack.append((s0, far))
    # last stage: clean-up (closed)
    cnt = len(dst)
    new_count = cnt
    pos = cnt - 1
    start_pt = dst[pos]
    pos += 1
    if pos >= cnt:
        pos = 0
    wpos = pos
    pt = dst[pos]
    pos += 1
    if pos >= cnt:
        pos = 0
    i = 0
    while i < cnt and new_count > 2:
        end_pt = dst[pos]
        pos += 1
        if pos >= cnt:
            pos = 0
        dx = end_pt[0] - start_pt[0]
        dy = end_pt[1] - start_pt[1]
        dist = abs((pt[0] - start_pt[0]) * dy - (pt[1] - start_pt[1]) * dx)
        sip = (pt[0] - start_pt[0]) * (end_pt[0] - pt[0]) + (pt[1] - start_pt[1]) * (end_pt[1] - pt[1])
        if dx != 0 and dy != 0 and sip >= 0 and \
                fp64.le_int(dist * dist, fp64.fmul(Eh, fp64.i2d(dx * dx + dy * dy))):
            new_count -= 1
            dst[wpos] = start_pt = end_pt
            wpos += 1
            if wpos >= cnt:
                wpos = 0
            pt = dst[pos]
            pos += 1
            if pos >= cnt:
                pos = 0
            i += 2
            continue
        dst[wpos] = start_pt = pt
        wpos += 1
        if wpos >= cnt:
            wpos = 0
        pt = end_pt
        i += 1
    return dst[:new_count]


def is_convex(p):
    """isContourConvex_ for integer points."""
    n = len(p)
    if n == 0:
        return False
    prev = p[(n - 2 + n) % n]
    cur = p[n - 1]
    dx0 = cur[0] - prev[0]
    dy0 = cur[1] - prev[1]
    orient = 0
    for i in range(n):
        prev = cur
        cur = p[i]
        dx = cur[0] - prev[0]
        dy = cur[1] - prev[1]
        a = dx * dy0
        b = dy * dx0
        orient |= 1 if b > a else (2 if b < a else 3)
        if orient == 3:
            return False
        dx0, dy0 = dx, dy
    return True


class QuadParams:
    def __init__(self, W, H, min_perim_rate=0.03, max_perim_rate=4.0, accuracy_rate=0.03,
                 min_corner_rate=0.05):
        m = max(W, H)
        self.W, self.H = W, H
        self.min_pix = int(min_perim_rate * m)     # (unsigned int) truncation
        self.max_pix = int(max_perim_rate * m)
        self.acc = accuracy_rate
        self.corner = min_corner_rate


def quad_from_contour(c, qp, stats=None, early_exit=True):
    """_findMarkerContours body for one contour.
    Returns (status, quad) with status in
      'size'  : rejected by perimeter (point count) limits
      'poly'  : approx not 4 points or not convex
      'corner': min corner distance too small
      'ok'    : quad = 4 (x,y) tuples in approxPolyDP order
    """
    n = len(c)
    if n < qp.min_pix or n > qp.max_pix:
        return "size", None
    # n*rate in the fp64 model (identical to the double product unless it leaves the normal
    # range, where the RTL saturates -- see fp64.fmul)
    eps = fp64.b2f(fp64.fmul(fp64.i2d(n), fp64.f2b(qp.acc)))
    ap = approx_poly_dp_closed(c, eps, stats, max_out=9 if early_exit else None)
    if ap is None or len(ap) != 4 or not is_convex(ap):
        return "poly", None
    m = max(qp.W, qp.H)
    mind = m * m
    for j in range(4):
        dx = ap[j][0] - ap[(j + 1) % 4][0]
        dy = ap[j][1] - ap[(j + 1) % 4][1]
        mind = min(mind, dx * dx + dy * dy)
    cn = fp64.fmul(fp64.i2d(n), fp64.f2b(qp.corner))
    cd = fp64.fmul(cn, cn)
    if fp64.lt_int(mind, cd):
        return "corner", None
    return "ok", ap
