"""Exact integer model of cv2.resize(..., interpolation=cv2.INTER_LINEAR_EXACT) for uint8 gray.

Per axis (source length n, destination length m) and output index d:
    scale = 1 / (m / n)                       (double)
    f     = scale*(d + 0.5) - 0.5             (double)
    i     = floor(f); c1 = rint((f - i)*256); c0 = 256 - c1
    i < 0 or n <= 1  -> src[0],   weights (256, 0)
    i >= n-1         -> src[n-1], weights (256, 0)
horizontal:  h   = c0*s[i] + c1*s[i+1]                (16 bit, 8 fractional bits)
vertical:    out = (c0*h[i] + c1*h[i+1] + 32768) >> 16
(the boundary rule (h+128)>>8 is the same expression with weights (256, 0)).
"""
import numpy as np


def axis_coefs(n, m):
    """Return (i0, i1, c1) int arrays of length m: read src[i0], src[i1] with weights 256-c1, c1."""
    inv = m / n
    scale = 1.0 / inv
    i0 = np.zeros(m, np.int64)
    c1 = np.zeros(m, np.int64)
    for d in range(m):
        f = scale * (d + 0.5) - 0.5
        i = int(np.floor(f))
        c = int(np.rint((f - i) * 256.0))
        if i < 0 or n <= 1:
            i, c = 0, 0
        elif i >= n - 1:
            i, c = n - 1, 0
        i0[d] = i
        c1[d] = c
    i1 = np.minimum(i0 + 1, n - 1)
    return i0, i1, c1


def resize(img, sw, sh):
    """img: (H, W) uint8.  Returns (sh, sw) uint8 equal to cv2 INTER_LINEAR_EXACT."""
    H, W = img.shape
    if sw == W and sh == H:
        return img.copy()
    xi0, xi1, xc1 = axis_coefs(W, sw)
    yi0, yi1, yc1 = axis_coefs(H, sh)
    s = img.astype(np.int64)
    hrow = (256 - xc1)[None, :] * s[:, xi0] + xc1[None, :] * s[:, xi1]      # (H, sw)
    out = ((256 - yc1)[:, None] * hrow[yi0, :] + yc1[:, None] * hrow[yi1, :] + 32768) >> 16
    assert out.min() >= 0 and out.max() <= 255
    return out.astype(np.uint8)
