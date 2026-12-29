"""Independent cross-checks of the golden models (guards against RTL and golden
being wrong in the same way).

1. FAST golden vs OpenCV                      -> model/check_fast_vs_cv2.py
2. smoothing vs cv2.filter2D (float, exact)   -> here
3. BRIEF vectorised vs scalar per-keypoint loop written from the spec text
4. drop model (fbe_golden.admit, two-pointer) vs a literal per-pin cycle simulation
   of a FIFO with registered count, push/pop at the spec'd pins
5. Hamming: golden popcount matrix vs cv2.BFMatcher / cv2.norm(NORM_HAMMING)
"""
import json, os, sys
import numpy as np
import cv2
sys.path.insert(0, os.path.dirname(__file__))
from brief_golden import smooth, describe, brief_pairs, words_to_bytes, hamming, K5, desc_valid
from fast_golden import fast_detect_with_score
from fbe_golden import admit, PADX
from datasets import frames

res = {}
fr = frames(40, seed=11)

# 2. smoothing
ok = True
for _, img in fr:
    H, W = img.shape
    if H < 5 or W < 5:
        continue
    ref = cv2.filter2D(img.astype(np.float64), -1, np.outer(K5, K5).astype(np.float64),
                       borderType=cv2.BORDER_CONSTANT)
    ref = (ref.astype(np.int64) + 128) >> 8
    ok &= np.array_equal(smooth(img)[2:H - 2, 2:W - 2], ref[2:H - 2, 2:W - 2])
res["smooth_vs_cv2_filter2D"] = bool(ok)

# 3. BRIEF scalar re-implementation
n_chk = 0
ok = True
for patch in (25, 31):
    P = brief_pairs(patch)
    R = (patch - 1) // 2
    assert np.abs(P).max() <= R
    for _, img in fr[:15]:
        H, W = img.shape
        kps = fast_detect_with_score(img, 10, True)
        words, valid = describe(img, kps[:, :2], patch)
        I = img.astype(int)
        for i, (x, y, _) in enumerate(kps[:60]):
            v = (R + 2 <= x <= W - 3 - R) and (R + 2 <= y <= H - 3 - R)
            ok &= (v == valid[i])
            if not v:
                ok &= not words[i].any()
                continue

            def s(xx, yy):
                acc = 0
                for a in range(5):
                    for b in range(5):
                        acc += K5[a] * K5[b] * I[yy + a - 2, xx + b - 2]
                return (acc + 128) >> 8
            bits = 0
            for k in range(256):
                dx1, dy1, dx2, dy2 = P[k]
                if s(x + dx1, y + dy1) < s(x + dx2, y + dy2):
                    bits |= 1 << k
            ref = [(bits >> (64 * w)) & ((1 << 64) - 1) for w in range(4)]
            ok &= [int(w) for w in words[i]] == ref
            n_chk += 1
res["brief_scalar_checked"] = n_chk
res["brief_scalar_ok"] = bool(ok)


# 4. drop model vs literal cycle simulation
def cycle_sim(kps, W, H, max_kp, limit, patch, L=3):
    R = (patch - 1) // 2
    Wp = W + PADX
    T = Wp * (H + 1)
    push_at = {}
    for i, (x, y, s) in enumerate(kps):
        push_at[int(y * Wp + x + 4 * Wp + 4 + L)] = i
    fifo = []        # entries: kp index
    count = 0
    acc = []
    dmax = dfifo = 0
    for p in range(T + 4 * Wp + 64):
        cnt_start = count
        # pop (descriptor capture) at lin + (R+2)(Wp+1) + L
        popped = False
        if fifo:
            x, y = kps[fifo[0]][:2]
            if y * Wp + x + (R + 2) * (Wp + 1) + L == p:
                fifo.pop(0)
                popped = True
        if p in push_at:
            i = push_at[p]
            if len(acc) >= max_kp:
                dmax += 1
            elif cnt_start >= limit:
                dfifo += 1
            else:
                fifo.append(i)
                acc.append(i)
        count = len(fifo)
    return acc, dmax, dfifo


rng = np.random.default_rng(3)
n_cases = 0
ok = True
for _, img in fr[:25]:
    H, W = img.shape
    for (t, nms) in [(1, False), (10, True), (5, False)]:
        kps = fast_detect_with_score(img, t, nms)
        for patch in (25, 31):
            for limit in (1, 2, 7, 64, 1024):
                max_kp = int(rng.choice([0, 3, 50, 1 << 21]))
                a_mask, dm, df = admit(kps, W, H, max_kp, limit, True, patch)
                acc, dm2, df2 = cycle_sim(kps, W, H, max_kp, limit, patch, L=int(rng.integers(0, 8)))
                ok &= (list(np.nonzero(a_mask)[0]) == acc) and dm == dm2 and df == df2
                n_cases += 1
res["admit_vs_cycle_sim_cases"] = n_cases
res["admit_vs_cycle_sim_ok"] = bool(ok)

# 5. Hamming vs OpenCV
a = np.random.default_rng(5).integers(0, 256, (300, 32), dtype=np.uint8)
b = np.random.default_rng(6).integers(0, 256, (200, 32), dtype=np.uint8)
D = hamming(a, b)
m = cv2.BFMatcher(cv2.NORM_HAMMING).match(a, b)
ok = all(int(mm.distance) == D[mm.queryIdx].min() == D[mm.queryIdx, mm.trainIdx] for mm in m)
ok &= all(int(cv2.norm(a[i], b[j], cv2.NORM_HAMMING)) == D[i, j] for i in range(0, 300, 7) for j in range(0, 200, 11))
res["hamming_vs_cv2_ok"] = bool(ok)

print(json.dumps(res))
os.makedirs("build/reports", exist_ok=True)
json.dump(res, open("build/reports/golden_selftest.json", "w"), indent=1)
sys.exit(0 if all(v for k, v in res.items() if k.endswith("ok") or k.startswith("smooth")) else 1)
