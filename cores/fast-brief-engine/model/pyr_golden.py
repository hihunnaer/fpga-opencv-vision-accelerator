"""Integer golden of cv2.pyrDown (8U, default border BORDER_REFLECT_101).

  out(x, y) = (sum_{i,j} k_i k_j I(refl(2x+j-2), refl(2y+i-2)) + 128) >> 8,  k = [1 4 6 4 1]
  refl = BORDER_REFLECT_101 (... 2 1 | 0 1 2 ... n-1 | n-2 n-3 ...)
  output size ((W+1)//2, (H+1)//2)

Checked against cv2.pyrDown by model/check_v2_golden.py (0 mismatches required before RTL).
"""
import numpy as np

K5 = np.array([1, 4, 6, 4, 1], np.int64)


def refl101(i, n):
    """BORDER_REFLECT_101 index map (vectorised); valid for n >= 2 and |overshoot| < n."""
    i = np.asarray(i)
    if n == 1:
        return np.zeros_like(i)
    i = np.where(i < 0, -i, i)
    i = np.where(i >= n, 2 * n - 2 - i, i)
    return i


def pyr_down(img):
    img = np.asarray(img).astype(np.int64)
    H, W = img.shape
    Ho, Wo = (H + 1) // 2, (W + 1) // 2
    ys = np.arange(Ho) * 2
    xs = np.arange(Wo) * 2
    acc = np.zeros((Ho, Wo), np.int64)
    for i in range(5):
        ry = refl101(ys + i - 2, H)
        rows = img[ry]                                  # Ho x W
        for j in range(5):
            rx = refl101(xs + j - 2, W)
            acc += K5[i] * K5[j] * rows[:, rx]
    return ((acc + 128) >> 8).astype(np.uint8)


def pyramid(img, levels=3):
    out = [np.asarray(img, np.uint8)]
    for _ in range(levels - 1):
        out.append(pyr_down(out[-1]))
    return out
