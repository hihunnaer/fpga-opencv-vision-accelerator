"""Cross-check the golden model before any RTL exists.

1. gray formula == cv2.cvtColor(RGB2GRAY) on 2M random colours
2. median3 == cv2.medianBlur(.,3) on random uint8 images
3. vectorized golden == naive Python-int loop on 50 random small frames, random P1/P2
Writes reports/golden_check.json; exits non-zero on any mismatch.
"""
import json
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from golden.sgm_ref import rgb2gray, median3, sgm  # noqa: E402
from golden.naive_ref import naive_sgm  # noqa: E402


def main():
    rng = np.random.default_rng(20261204)
    res = {}
    cols = rng.integers(0, 256, size=(2000, 1000, 3), dtype=np.uint8)
    g_cv = cv2.cvtColor(cols, cv2.COLOR_RGB2GRAY)
    res["gray_vs_cv2_colours"] = int(cols.shape[0] * cols.shape[1])
    res["gray_vs_cv2_mismatch"] = int((rgb2gray(cols) != g_cv).sum())

    mm = 0
    for i in range(20):
        im = rng.integers(0, 64, size=(rng.integers(3, 40), rng.integers(3, 60)), dtype=np.uint8)
        mm += int((median3(im) != cv2.medianBlur(im, 3)).sum())
    res["median_vs_cv2_mismatch"] = mm

    mism = 0
    frames = 0
    pixels = 0
    distinct = set()
    for i in range(50):
        h = int(rng.integers(1, 16))
        w = int(rng.integers(1, 40)) if i % 5 == 0 else int(rng.integers(16, 40))   # incl. W < D
        D = int(rng.choice([4, 8, 16]))
        P1 = int(rng.integers(0, 64))
        P2 = int(rng.integers(0, 40))
        paths = int(rng.choice([3, 4]))
        med = bool(rng.integers(0, 2))
        # mixture of smooth texture and shifted copy so disparities are non-trivial
        base = rng.integers(0, 256, size=(h, w + D), dtype=np.uint8)
        if i % 3 == 0:
            base = (base // 64 * 64).astype(np.uint8)  # many equal pixels -> census ties
        left = base[:, D // 2:D // 2 + w].copy()
        right = base[:, :w].copy()
        right = np.clip(right.astype(np.int64) + rng.integers(-3, 4, size=right.shape), 0, 255).astype(np.uint8)
        for inv in (False, True):
            g = sgm(left, right, D=D, P1=P1, P2=P2, paths=paths, median=med, invalidate_left=inv)
            n = np.array(naive_sgm(left.tolist(), right.tolist(), D, P1, P2, paths=paths,
                                   median=med, invalidate_left=inv), dtype=np.uint8)
            mism += int((g != n).sum())
            if not inv:
                distinct.update(np.unique(g).tolist())
                pixels += g.size
        frames += 1
    # stretch options: LR check, uniqueness, sub-pixel (Q4), with and without median
    mism2 = 0
    frames2 = 0
    for i in range(30):
        h = int(rng.integers(3, 14))
        w = int(rng.integers(16, 36))
        D = int(rng.choice([4, 8, 16]))
        base = rng.integers(0, 256, size=(h, w + D), dtype=np.uint8)
        left = base[:, D // 2:D // 2 + w].copy()
        right = np.clip(base[:, :w].astype(np.int64) + rng.integers(-3, 4, size=(h, w)), 0, 255).astype(np.uint8)
        kw = dict(lr_thr=[None, 0, 1, 2][i % 4], uniq=[0, 5, 15][i % 3], subpix=bool(i % 2), median=bool((i // 2) % 2))
        P1, P2 = int(rng.integers(0, 64)), int(rng.integers(0, 40))
        g = sgm(left, right, D=D, P1=P1, P2=P2, invalidate_left=bool(i % 5), **kw)
        n = np.array(naive_sgm(left.tolist(), right.tolist(), D, P1, P2, invalidate_left=bool(i % 5), **kw), dtype=g.dtype)
        mism2 += int((g != n).sum())
        frames2 += 1
    # stretch 5: census 7x7 (cost = popcount48 >> 1) incl. tiny frames (edge replication on all sides)
    mism3 = 0
    frames3 = 0
    for i in range(20):
        h = int(rng.integers(1, 12))
        w = int(rng.integers(1, 30))
        D = int(rng.choice([4, 8, 16]))
        base = rng.integers(0, 256, size=(h, w + D), dtype=np.uint8)
        left = base[:, D // 2:D // 2 + w].copy()
        right = np.clip(base[:, :w].astype(np.int64) + rng.integers(-3, 4, size=(h, w)), 0, 255).astype(np.uint8)
        P1, P2 = int(rng.integers(0, 64)), int(rng.integers(0, 40))
        kw = dict(median=bool(i % 2), invalidate_left=bool(i % 3), census_radius=3)
        g = sgm(left, right, D=D, P1=P1, P2=P2, **kw)
        n = np.array(naive_sgm(left.tolist(), right.tolist(), D, P1, P2, **kw), dtype=g.dtype)
        mism3 += int((g != n).sum())
        frames3 += 1
    from golden.sgm_ref import census5, census_r
    img = rng.integers(0, 256, size=(23, 31), dtype=np.uint8)
    res["census_r2_equals_census5"] = bool((census_r(img, 2).astype(np.int64) == census5(img)).all())
    res["census7_golden_vs_naive_frames"] = frames3
    res["census7_golden_vs_naive_mismatch"] = mism3
    mism2 += mism3 + (0 if res["census_r2_equals_census5"] else 1)
    res["stretch_golden_vs_naive_frames"] = frames2
    res["stretch_golden_vs_naive_mismatch"] = mism2
    mism += mism2
    res["golden_vs_naive_frames"] = frames
    res["golden_vs_naive_mismatch"] = mism
    res["golden_vs_naive_pixels_compared_raw"] = pixels
    res["golden_vs_naive_distinct_disparities"] = len(distinct)
    os.makedirs("reports", exist_ok=True)
    with open("reports/golden_check.json", "w") as f:
        json.dump(res, f, indent=2)
    print(json.dumps(res, indent=2))
    ok = res["gray_vs_cv2_mismatch"] == 0 and mm == 0 and mism == 0
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
