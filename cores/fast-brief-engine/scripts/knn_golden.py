#!/usr/bin/env python3
"""Golden model for the (stretch) hardware Hamming k-NN matcher.

Contract (what an RTL matcher must reproduce bit-exactly):
  * reference set  : previous-frame descriptors D_prev[0..M-1], M <= 512 (32 bytes = 256 bits)
  * query set      : current-frame descriptors D_cur[0..N-1]
  * for each query q, scan j = 0..M-1 in increasing order and keep
        best  = min_j popcount(q ^ D_prev[j])          (9-bit, 0..256)
        idx1  = smallest j achieving best              (tie-break: LOWEST INDEX WINS)
        second= min over j != idx1 of the distance     (may equal best when tied)
        idx2  = smallest j != idx1 achieving second
    Streaming update rule that realises this (strict '<' compares):
        if d < best:          second,idx2 = best,idx1 ; best,idx1 = d,j
        elif d < second:      second,idx2 = d,j
    with best = second = 511 (sentinel, > 256) and idx = 0x3FF initially.
    If M == 1, second stays at the sentinel 511 and the match is accepted iff best is finite.
  * ratio test, integer form (no divider):  accept  iff  5*best < 4*second
    i.e. best/second < 0.8 exactly (Lowe ratio 0.8; same as the float test
    `best < 0.8*second` for integer distances, because 0.8 = 4/5 is applied without rounding).

Equivalence with OpenCV: cv2.BFMatcher(NORM_HAMMING).knnMatch(q, prev, k=2) returns the same
two distances for every query (asserted exactly). Indices are compared only where they are
uniquely determined (no tie at that rank); ties are counted and reported, since OpenCV's
tie order is an implementation detail.
"""
import argparse
import json
import os
import sys

import numpy as np

SENT = 511
NOIDX = 0x3FF
MAX_REF = 512

_POP8 = np.array([bin(i).count("1") for i in range(256)], np.int32)


def hamming_matrix(q, ref):
    """(N,32) uint8 x (M,32) uint8 -> (N,M) int32 Hamming distances."""
    q = np.asarray(q, np.uint8)
    ref = np.asarray(ref, np.uint8)
    if len(q) == 0 or len(ref) == 0:
        return np.zeros((len(q), len(ref)), np.int32)
    return _POP8[q[:, None, :] ^ ref[None, :, :]].sum(-1, dtype=np.int32)


def knn2(q, ref):
    """Vectorised golden: returns dict of arrays best, idx1, second, idx2, accept."""
    ref = np.asarray(ref, np.uint8)
    if len(ref) > MAX_REF:
        raise ValueError(f"reference set larger than {MAX_REF}")
    D = hamming_matrix(q, ref)
    n, m = D.shape
    best = np.full(n, SENT, np.int32)
    sec = np.full(n, SENT, np.int32)
    i1 = np.full(n, NOIDX, np.int32)
    i2 = np.full(n, NOIDX, np.int32)
    if m:
        i1 = np.argmin(D, 1).astype(np.int32)          # argmin = first (lowest) index
        best = D[np.arange(n), i1]
        if m > 1:
            D2 = D.copy()
            D2[np.arange(n), i1] = 1 << 20
            i2 = np.argmin(D2, 1).astype(np.int32)
            sec = D2[np.arange(n), i2]
    accept = (5 * best < 4 * sec) & (best < SENT)
    return {"best": best, "idx1": i1, "second": sec, "idx2": i2, "accept": accept, "D": D}


def knn2_stream(q, ref):
    """Bit-level reference of the streaming compare/update loop (what the RTL does)."""
    out = []
    for qi in np.asarray(q, np.uint8):
        b, s, j1, j2 = SENT, SENT, NOIDX, NOIDX
        for j, r in enumerate(np.asarray(ref, np.uint8)):
            d = int(_POP8[qi ^ r].sum())
            if d < b:
                s, j2, b, j1 = b, j1, d, j
            elif d < s:
                s, j2 = d, j
        out.append((b, j1, s, j2, (5 * b < 4 * s) and b < SENT))
    return out


def compare_cv2(q, ref, res=None):
    import cv2
    res = knn2(q, ref) if res is None else res
    km = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(np.asarray(q, np.uint8),
                                                   np.asarray(ref, np.uint8), k=2)
    D = res["D"]
    st = {"queries": len(q), "refs": len(ref), "dist_mismatch": 0, "idx_mismatch_untied": 0,
          "tied_best": 0, "tied_second": 0, "idx_diff_on_ties": 0,
          "accept_golden": int(res["accept"].sum()), "accept_cv2_float": 0,
          "accept_mismatch": 0}
    for i, ms in enumerate(km):
        cd = [int(m.distance) for m in ms] + [SENT] * (2 - len(ms))
        ci = [m.trainIdx for m in ms] + [NOIDX] * (2 - len(ms))
        b, s = int(res["best"][i]), int(res["second"][i])
        if cd[0] != b or cd[1] != s:
            st["dist_mismatch"] += 1
            continue
        row = D[i]
        nb = int((row == b).sum())              # ties at best
        tb = nb > 1
        ts = (not tb) and int((row == s).sum()) > 1
        st["tied_best"] += int(tb)
        st["tied_second"] += int(ts)
        if tb:   # best tied: both indices ambiguous (as a set they must be among the ties)
            st["idx_diff_on_ties"] += int(ci[0] != res["idx1"][i] or ci[1] != res["idx2"][i])
        else:
            if ci[0] != res["idx1"][i]:
                st["idx_mismatch_untied"] += 1
            if not ts and len(ref) > 1 and ci[1] != res["idx2"][i]:
                st["idx_mismatch_untied"] += 1
            if ts:
                st["idx_diff_on_ties"] += int(ci[1] != res["idx2"][i])
        fa = len(ms) == 2 and ms[0].distance < 0.8 * ms[1].distance
        st["accept_cv2_float"] += int(fa)
        if len(ms) == 2:
            st["accept_mismatch"] += int(fa != bool(res["accept"][i]))
    return st


def self_test(n_cases=40, seed=3):
    """Random + adversarial (many ties) + real-descriptor cases."""
    rng = np.random.default_rng(seed)
    cases = []
    for k in range(n_cases):
        m = int(rng.integers(1, MAX_REF + 1)) if k % 4 else MAX_REF
        n = int(rng.integers(1, 400))
        kind = k % 3
        if kind == 0:          # uniform random descriptors
            ref = rng.integers(0, 256, (m, 32), dtype=np.uint8)
            q = rng.integers(0, 256, (n, 32), dtype=np.uint8)
        elif kind == 1:        # low-entropy -> many exact distance ties / duplicates
            ref = (rng.random((m, 32)) < 0.03).astype(np.uint8) * rng.integers(0, 4, (m, 32)).astype(np.uint8)
            q = (rng.random((n, 32)) < 0.03).astype(np.uint8) * rng.integers(0, 4, (n, 32)).astype(np.uint8)
            ref[rng.integers(0, m, m // 4)] = ref[0]
        else:                  # noisy copies (realistic near matches)
            ref = rng.integers(0, 256, (m, 32), dtype=np.uint8)
            src = ref[rng.integers(0, m, n)]
            flip = np.packbits(rng.random((n, 256)) < rng.uniform(0.01, 0.3), axis=1)
            q = src ^ flip
        cases.append((f"rand{kind}_{k}", q, ref))
    # real descriptors from the golden engine on two frames of a shifted image
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from features import get_features
        import skimage.data as sd
        im = sd.camera()
        a = get_features(im[40:280, 40:360], 20, True, 25, "golden")
        b = get_features(im[43:283, 45:365], 20, True, 25, "golden")
        ra = a[1][a[2]][:MAX_REF]
        qb = b[1][b[2]]
        cases.append(("camera_shift", qb, ra))
    except Exception as e:   # pragma: no cover
        print("real-descriptor case skipped:", e)

    tot = {}
    ok = True
    for name, q, ref in cases:
        res = knn2(q, ref)
        st = compare_cv2(q, ref, res)
        if name.startswith("rand") and int(name.split("_")[1]) < 6:   # cross-check streaming form
            s = knn2_stream(q[:50], ref)
            for i, (b, j1, sc, j2, acc) in enumerate(s):
                if (b, j1, sc, j2, acc) != (res["best"][i], res["idx1"][i], res["second"][i],
                                            res["idx2"][i], res["accept"][i]):
                    print("STREAM MISMATCH", name, i)
                    ok = False
        for k, v in st.items():
            tot[k] = tot.get(k, 0) + v
        if st["dist_mismatch"] or st["idx_mismatch_untied"] or st["accept_mismatch"]:
            ok = False
            print("FAIL", name, st)
    tot["cases"] = len(cases)
    tot["pass"] = ok
    return tot


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "build", "reports", "knn_golden.json"))
    a = ap.parse_args()
    import cv2
    tot = self_test()
    tot["cv2_version"] = cv2.__version__
    tot["rule"] = "best/second Hamming, lowest index wins ties; accept iff 5*best < 4*second"
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    json.dump(tot, open(a.out, "w"), indent=1)
    print(json.dumps(tot, indent=1))
    sys.exit(0 if tot["pass"] else 1)
