"""Bit-exact model of the border follower that cv2.aruco uses.

OpenCV 5.1.0 `cv::findContours(img, contours, RETR_LIST, CHAIN_APPROX_NONE)`
*without* a hierarchy output (which is how aruco_detector.cpp calls it) takes
the "TRUCO" fast path (imgproc/src/contours_truco.cpp). This module is a
single-strip port of that tracer. Pixel states (exactly 4 -> 2 bits/pixel):

    BG  = 0    background
    FG  = 255  foreground, never visited
    VR  = 100  visited, "outer-right" (an east neighbour was examined as 0)
    VIS = 200  visited

Contours are produced in raster *discovery* order; OpenCV returns them reversed.
Coordinates are image coordinates (the 1-pixel zero padding is removed).

The Python binding cv2.findContours always requests a hierarchy and therefore
runs the classic Suzuki-Abe scanner; tests/g1_oracle.py checks that
both produce identical point sequences and order.
"""
import numpy as np

try:
    from numba import njit
except ImportError:  # pragma: no cover - pure python fallback (slow)
    def njit(*a, **k):
        if a and callable(a[0]):
            return a[0]
        return lambda f: f

BG, VR, VIS, FG = 0, 100, 200, 255
DX = np.array([1, 1, 0, -1, -1, -1, 0, 1], dtype=np.int64)
DY = np.array([0, -1, -1, -1, 0, 1, 1, 1], dtype=np.int64)


@njit(cache=True)
def _trace(img, r, c, is_external, bx, by, n0, dx, dy, stats):
    """Port of TRUCOntourTracer::traceContour. Appends points at bx/by[n0:].
    Returns number of points written, or -1 if no contour (internal quick test failed).
    stats[0] += number of tracer steps (neighbour-scan iterations), stats[1] += probes."""
    cx = c
    cy = r
    start_dir = -1
    search = 5 if is_external else 1
    sx = c
    sy = r
    d = -1
    first = True
    if not is_external:
        found = False
        for k in range(8):
            idx = (search + k) & 7
            stats[1] += 1
            if img[cy + dy[idx], cx + dx[idx]] == 0:
                continue
            if cx + dx[idx] != c + 1 or cy + dy[idx] != r - 1:
                return -1
            found = True
            break
        if not found:
            return -1
    n = n0
    while True:
        bx[n] = cx - 1
        by[n] = cy - 1
        n += 1
        stats[0] += 1
        for k in range(8):
            idx = search + k
            dd = idx & 7
            stats[1] += 1
            if img[cy + dy[dd], cx + dx[dd]] == 0:
                continue
            d = dd
            if search <= 1 or d <= search - 2:
                img[cy, cx] = 100
            elif img[cy, cx] == 255:
                img[cy, cx] = 200
            if cx == sx and cy == sy and (not first) and d == start_dir:
                return n - n0
            cx = cx + dx[d]
            cy = cy + dy[d]
            search = (d + 6) & 7
            break
        if first:
            if d == -1:
                img[cy, cx] = 100
                break
            start_dir = d
            first = False
    return n - n0


@njit(cache=True)
def _scan(img, H, W, bx, by, starts, lens, kinds, dx, dy, stats):
    """Raster scan of TRUCOntourTracer::operator() for one strip covering the image.
    img is the padded (H+2)x(W+2) state image (modified in place)."""
    cols = W + 2
    nc = 0
    npts = 0
    for r in range(1, H + 2):
        c = 1
        while c < cols - 1:
            while c < cols and img[r, c] == 0:
                c += 1
            if c == cols:
                break
            if img[r, c] == 255 and r < H + 1:
                m = _trace(img, r, c, True, bx, by, npts, dx, dy, stats)
                if m > 1 and bx[npts + m - 1] == bx[npts] and by[npts + m - 1] == by[npts]:
                    m -= 1
                starts[nc] = npts
                lens[nc] = m
                kinds[nc] = 0
                nc += 1
                npts += m
            c += 1
            while c < cols and img[r, c] != 0:
                c += 1
            if c >= cols:
                break
            if img[r, c - 1] > 100 and r > 1:
                m = _trace(img, r, c - 1, False, bx, by, npts, dx, dy, stats)
                if m >= 0:
                    if m > 1 and bx[npts + m - 1] == bx[npts] and by[npts + m - 1] == by[npts]:
                        m -= 1
                    starts[nc] = npts
                    lens[nc] = m
                    kinds[nc] = 1
                    nc += 1
                    npts += m
    return nc, npts


def pad_state(binary):
    """binary: HxW (nonzero = foreground) -> padded uint8 state image."""
    b = np.asarray(binary)
    h, w = b.shape
    img = np.zeros((h + 2, w + 2), np.uint8)
    img[1:-1, 1:-1] = np.where(b != 0, 255, 0)
    return img


def trace_all(binary, return_state=False):
    """Returns dict with discovery-order contours.
    keys: contours (list of (N,2) int32 arrays, discovery order), kinds (0 outer/1 hole),
          steps (tracer steps), probes (neighbour probes)."""
    img = pad_state(binary)
    h, w = img.shape[0] - 2, img.shape[1] - 2
    cap = 4 * (h + 2) * (w + 2) + 16
    bx = np.empty(cap, np.int32)
    by = np.empty(cap, np.int32)
    maxc = (h + 2) * (w + 2) + 4
    starts = np.empty(maxc, np.int64)
    lens = np.empty(maxc, np.int64)
    kinds = np.empty(maxc, np.int8)
    stats = np.zeros(2, np.int64)
    nc, npts = _scan(img, h, w, bx, by, starts, lens, kinds, DX, DY, stats)
    cs = []
    for i in range(nc):
        s, m = starts[i], lens[i]
        cs.append(np.stack([bx[s:s + m], by[s:s + m]], 1).astype(np.int32))
    out = dict(contours=cs, kinds=kinds[:nc].copy(), steps=int(stats[0]), probes=int(stats[1]))
    if return_state:
        out["state"] = img
    return out


def find_contours_list(binary):
    """Same result (order and points) as OpenCV findContours(RETR_LIST, CHAIN_APPROX_NONE)."""
    return trace_all(binary)["contours"][::-1]
