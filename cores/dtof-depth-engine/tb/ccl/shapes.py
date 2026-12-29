"""Mask / stream generators for the CCL regression (stretch 5): random and adversarial shapes."""
import numpy as np


def u_shape(H, W, n=1):
    """n nested U's open at the top: each U gets 2 labels on its first row, merged at its bottom row."""
    m = np.zeros((H, W), np.int64)
    for k in range(n):
        y0, y1, x0, x1 = 2 * k, H - 1 - 2 * k, 2 * k, W - 1 - 2 * k
        if y1 <= y0 or x1 <= x0:
            break
        m[y0:y1 + 1, x0] = 1
        m[y0:y1 + 1, x1] = 1
        m[y1, x0:x1 + 1] = 1
    return m


def comb(H, W, period=2, bottom=True):
    """Vertical teeth every `period` columns joined by a bottom (W shape) or top bar (E rotated)."""
    m = np.zeros((H, W), np.int64)
    m[:, ::period] = 1
    if bottom:
        m[H - 1, :] = 1
    else:
        m[0, :] = 1
    return m


def staircase(H, W):
    """Diagonal staircases right-to-left whose merges build long parent chains."""
    m = np.zeros((H, W), np.int64)
    for x in range(0, W, 2):
        for y in range(H):
            xx = x - y
            if 0 <= xx < W:
                m[y, xx] = 1
    m[H - 1, :] = 1
    return m


def spiral(H, W):
    m = np.zeros((H, W), np.int64)
    y0, y1, x0, x1 = 0, H - 1, 0, W - 1
    while y0 <= y1 and x0 <= x1:
        m[y0, x0:x1 + 1] = 1
        m[y0:y1 + 1, x1] = 1
        if y1 > y0:
            m[y1, x0:x1 + 1] = 1
        if x1 > x0:
            m[y0 + 2:y1 + 1, x0] = 1
        y0, y1, x0, x1 = y0 + 2, y1 - 2, x0 + 2, x1 - 2
    return m


def checker(H, W, p=1):
    yy, xx = np.mgrid[0:H, 0:W]
    return (((yy // p) + (xx // p)) % 2 == 0).astype(np.int64)


def dots(H, W, step=2):
    m = np.zeros((H, W), np.int64)
    m[::step, ::step] = 1
    return m


def border_pixels(H, W, rng):
    m = np.zeros((H, W), np.int64)
    for y, x in [(0, 0), (0, W - 1), (H - 1, 0), (H - 1, W - 1)]:
        if rng.random() < 0.8:
            m[y, x] = 1
    for _ in range(int(rng.integers(0, 4))):
        side = int(rng.integers(0, 4))
        if side == 0:
            m[0, int(rng.integers(0, W))] = 1
        elif side == 1:
            m[H - 1, int(rng.integers(0, W))] = 1
        elif side == 2:
            m[int(rng.integers(0, H)), 0] = 1
        else:
            m[int(rng.integers(0, H)), W - 1] = 1
    return m


def blobs(H, W, rng):
    m = np.zeros((H, W), np.int64)
    for _ in range(int(rng.integers(1, 12))):
        cy, cx = rng.integers(0, H), rng.integers(0, W)
        ry, rx = rng.integers(1, max(2, H // 3)), rng.integers(1, max(2, W // 3))
        yy, xx = np.mgrid[0:H, 0:W]
        m |= (((yy - cy) / ry) ** 2 + ((xx - cx) / rx) ** 2 <= 1.0).astype(np.int64)
    return m


def random_mask(rng, max_w, max_h):
    """(kind, mask) with a random size and one of the shape families."""
    kinds = ["random", "random", "blobs", "u", "u_nested", "w_comb", "e_comb", "staircase", "spiral", "checker",
             "checker2", "dots", "full", "empty", "border", "vstripes", "hstripes"]
    kind = kinds[int(rng.integers(0, len(kinds)))]
    H = int(rng.integers(1, max_h + 1)) if rng.random() < 0.5 else int(rng.integers(max(1, max_h - 8), max_h + 1))
    W = int(rng.integers(2, max_w + 1)) if rng.random() < 0.5 else int(rng.integers(max(2, max_w - 8), max_w + 1))
    if kind == "random":
        m = (rng.random((H, W)) < rng.random()).astype(np.int64)
    elif kind == "blobs":
        m = blobs(H, W, rng)
    elif kind == "u":
        m = u_shape(H, W, 1)
    elif kind == "u_nested":
        m = u_shape(H, W, 16)
    elif kind == "w_comb":
        m = comb(H, W, int(rng.integers(2, 4)), True)
    elif kind == "e_comb":
        m = comb(H, W, int(rng.integers(2, 4)), False)
    elif kind == "staircase":
        m = staircase(H, W)
    elif kind == "spiral":
        m = spiral(H, W)
    elif kind == "checker":
        m = checker(H, W, 1)
    elif kind == "checker2":
        m = checker(H, W, 2)
    elif kind == "dots":
        m = dots(H, W, int(rng.integers(2, 4)))
    elif kind == "full":
        m = np.ones((H, W), np.int64)
    elif kind == "empty":
        m = np.zeros((H, W), np.int64)
    elif kind == "border":
        m = border_pixels(H, W, rng)
    elif kind == "vstripes":
        m = np.zeros((H, W), np.int64)
        m[:, ::2] = 1
    else:
        m = np.zeros((H, W), np.int64)
        m[::2, :] = 1
    if rng.random() < 0.15:      # flip / rotate variants (keep W >= 2)
        m = m[::-1, :] if rng.random() < 0.5 else m[:, ::-1]
    return kind, np.ascontiguousarray(m)
