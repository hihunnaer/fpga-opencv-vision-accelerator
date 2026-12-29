"""Bit-exact integer model of cv2.adaptiveThreshold(ADAPTIVE_THRESH_MEAN_C).

Model (verified against OpenCV 5.1.0, see tests/g1_oracle.py):
  * box sum S over a k x k window with BORDER_REPLICATE (clamp) on all sides
  * mean = round(S / A) with A = k*k odd  ->  (S + (A-1)//2) // A  (never a tie)
  * THRESH_BINARY_INV: idelta = floor(C); dst = 255 if src - mean <= -idelta else 0
  * THRESH_BINARY    : idelta = ceil(C);  dst = 255 if src - mean >  -idelta else 0

The hardware uses reciprocal multiplication; MAGIC gives constants that are
exact for every reachable S (checked exhaustively in the tests).
"""
import math
import numpy as np

# (add, mul, shift) such that ((S + add) * mul) >> shift == (S + (A-1)//2) // A
MAGIC = {
    3: ((9 - 1) // 2, 1821, 14),
    13: ((169 - 1) // 2, 49637, 23),
    23: ((529 - 1) // 2, 31715, 24),
}


def box_sum_replicate(src, k):
    """k x k box sum with clamp-to-edge borders, int64."""
    r = k // 2
    s = np.asarray(src, dtype=np.int64)
    h, w = s.shape
    yi = np.clip(np.arange(-r, h + r), 0, h - 1)
    xi = np.clip(np.arange(-r, w + r), 0, w - 1)
    p = s[yi][:, xi]
    c = np.cumsum(np.cumsum(p, 0), 1)
    c = np.pad(c, ((1, 0), (1, 0)))
    return c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]


def mean_round(S, k):
    A = k * k
    return (S + (A - 1) // 2) // A


def adaptive_threshold(src, k, C, inverse=True):
    """Returns uint8 0/255 image identical to cv2.adaptiveThreshold(MEAN_C)."""
    src = np.asarray(src, dtype=np.uint8)
    if k % 2 == 0:
        raise ValueError("k must be odd")
    m = mean_round(box_sum_replicate(src, k), k)
    d = src.astype(np.int64) - m
    if inverse:
        idelta = math.floor(C)
        out = d <= -idelta
    else:
        idelta = math.ceil(C)
        out = d > -idelta
    return np.where(out, 255, 0).astype(np.uint8)


def aruco_windows(win_min=3, win_max=23, step=10):
    """Window sizes used by ArucoDetector (_detectInitialCandidates/_threshold)."""
    n = (win_max - win_min) // step + 1
    ws = []
    for i in range(n):
        w = win_min + i * step
        if w % 2 == 0:
            w += 1
        ws.append(w)
    return ws
