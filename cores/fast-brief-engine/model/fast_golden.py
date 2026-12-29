"""Closed-form, vectorised NumPy model of OpenCV FAST-9/16 (+ 3x3 NMS).

This is the bit-exact golden for the RTL FAST/NMS datapath.  It is itself
checked against cv2.FastFeatureDetector (TYPE_9_16, NMS on/off) by
model/check_fast_vs_cv2.py, so RTL == golden == OpenCV.

Model (reverse-engineered from OpenCV features2d/src/fast.cpp, FAST_t<16>):
  * circle: 16 offsets of radius 3, same order as OpenCV makeOffsets
  * d_k = centre - p_k   (int, range -255..255 -> 9-bit signed)
  * corner: >= 9 contiguous (circular) p_k with p_k - v > t  (bright)
            or p_k - v < -t (dark)
  * score = max(t, max over 16 arcs of min(d), max over arcs of min(-d)) - 1
  * candidates only for rows/cols 3 .. N-4
  * NMS: keep iff score > all 8 neighbours (non-corners count as 0)
  * with NMS off, cv2 reports response 0 (score buffer never written)
"""
import numpy as np

# (dx, dy) in OpenCV order (makeOffsets, patternSize 16)
CIRCLE = [(0, 3), (1, 3), (2, 2), (3, 1), (3, 0), (3, -1), (2, -2), (1, -3),
          (0, -3), (-1, -3), (-2, -2), (-3, -1), (-3, 0), (-3, 1), (-2, 2), (-1, 3)]


def _circle_stack(img):
    """Return (v, P) where v is HxW centre (int32) and P is 16xHxW circle pixels.
    Out-of-image samples are filled with 0 (only used at invalid centres)."""
    img = img.astype(np.int32)
    H, W = img.shape
    pad = np.zeros((H + 6, W + 6), np.int32)
    pad[3:3 + H, 3:3 + W] = img
    P = np.stack([pad[3 + dy:3 + dy + H, 3 + dx:3 + dx + W] for dx, dy in CIRCLE])
    return img, P


def fast_score_map(img, t):
    """Return int32 HxW map: score for corners (>= t), 0 elsewhere,
    restricted to rows/cols 3..N-4.  Also returns the boolean corner mask."""
    t = int(min(max(t, 0), 255))
    v, P = _circle_stack(img)
    d = v[None] - P                       # centre - p
    bright = (P - v[None]) > t
    dark = (P - v[None]) < -t
    H, W = v.shape
    # arc k covers circle indices k..k+8 (mod 16)
    idx = [(k + np.arange(9)) % 16 for k in range(16)]
    is_corner = np.zeros((H, W), bool)
    amax = np.full((H, W), -10**6, np.int32)
    bmax = np.full((H, W), -10**6, np.int32)
    for ix in idx:
        is_corner |= bright[ix].all(0) | dark[ix].all(0)
        amax = np.maximum(amax, d[ix].min(0))
        bmax = np.maximum(bmax, (-d[ix]).min(0))
    score = np.maximum(np.maximum(amax, bmax), t) - 1
    valid = np.zeros((H, W), bool)
    if H >= 7 and W >= 7:
        valid[3:H - 3, 3:W - 3] = True
    is_corner &= valid
    smap = np.where(is_corner, score, 0).astype(np.int32)
    return smap, is_corner


def nms_mask(smap, is_corner):
    H, W = smap.shape
    pad = np.zeros((H + 2, W + 2), np.int32)
    pad[1:H + 1, 1:W + 1] = smap
    keep = is_corner.copy()
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dx == 0 and dy == 0:
                continue
            keep &= smap > pad[1 + dy:1 + dy + H, 1 + dx:1 + dx + W]
    return keep


def fast_detect(img, t, nms=True):
    """Keypoints as int array of rows (x, y, score), raster order (y, then x).
    score is the cv2 'response' (0 when nms is off)."""
    smap, is_corner = fast_score_map(img, t)
    keep = nms_mask(smap, is_corner) if nms else is_corner
    ys, xs = np.nonzero(keep)              # nonzero is row-major -> raster order
    resp = smap[ys, xs] if nms else np.zeros_like(xs)
    return np.stack([xs, ys, resp], 1).astype(np.int64), smap


def fast_detect_with_score(img, t, nms=True):
    """Same as fast_detect but always returns the true FAST score (the RTL
    always outputs the score; with NMS off cv2's response is 0)."""
    smap, is_corner = fast_score_map(img, t)
    keep = nms_mask(smap, is_corner) if nms else is_corner
    ys, xs = np.nonzero(keep)
    return np.stack([xs, ys, smap[ys, xs]], 1).astype(np.int64)


def cv2_detect(img, t, nms=True):
    import cv2
    det = cv2.FastFeatureDetector_create(threshold=int(t), nonmaxSuppression=bool(nms),
                                         type=cv2.FAST_FEATURE_DETECTOR_TYPE_9_16)
    kps = det.detect(img, None)
    arr = np.array([(int(round(k.pt[0])), int(round(k.pt[1])), int(round(k.response)))
                    for k in kps], np.int64).reshape(-1, 3)
    if len(arr):
        arr = arr[np.lexsort((arr[:, 0], arr[:, 1]))]
    return arr
