#!/usr/bin/env python3
"""G1: model/bfm_golden.py vs cv2.BFMatcher(NORM_HAMMING) -> build/reports/bfm_golden.json.

Compared per case (trainIdx, queryIdx, distance AND list order, exact):
  match        golden match()        vs BFMatcher().match(q, t)
  knn k=2      golden knn(k=2)       vs BFMatcher().knnMatch(q, t, k=2)   (+ k = 1..4 on small M: k > M)
  crossCheck   golden cross()        vs BFMatcher(crossCheck=True).match(q, t)
  stream       bfm_frame() records (modes 0..3, ratio on/off) decoded and checked against the cv2
               results above (mode 1/2 second neighbour = knnMatch[1], ratio = the Python idiom
               len(m) == 2 and m[0].distance < r * m[1].distance with r = num/den)
Suites: random (uniform, low-entropy, tiny-pool heavy ties, duplicates, N or M = 1, sizes up to
1100 x 1100 incl. > 1024 for some cases), real (v2 golden pipeline descriptors and cv2.ORB
descriptors on synthetic rotated / scaled pairs of model/datasets.base_images), and an exhaustive
check of the integer ratio form den*d1 < num*d2 == (d1 < r*d2 in double) for d1, d2 in [0, 256].
Empty sets (M == 0 or N == 0) are defined as "no records"; cv2's behaviour on them is recorded.

usage: python3 model/check_bfm_golden.py [--cases 1200] [--seed 1] [--quick]
"""
import argparse
import json
import os
import sys
import time

import cv2
import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "model"))
import bfm_golden as G  # noqa: E402

RATIOS = {0.5: (1, 2), 0.6: (3, 5), 0.65: (13, 20), 0.7: (7, 10), 0.75: (3, 4), 0.8: (4, 5), 0.85: (17, 20),
          0.9: (9, 10)}


def dm(m):
    return (int(m.queryIdx), int(m.trainIdx), int(m.distance))


def gen_set(rng, n, kind, pool=None):
    if n == 0:
        return np.zeros((0, 32), np.uint8)
    if kind == "uniform":
        return rng.integers(0, 256, (n, 32), dtype=np.uint8)
    if kind == "lowent":     # bits set with small probability -> small distances, many ties
        p = rng.choice([0.01, 0.03, 0.1])
        return np.packbits((rng.random((n, 256)) < p).astype(np.uint8), axis=1)
    # pool-based: copies of a few base descriptors with 0..3 flipped bits
    base = pool[rng.integers(0, len(pool), n)].copy()
    nflip = rng.integers(0, 4, n)
    for r in range(n):
        for b in rng.integers(0, 256, nflip[r]):
            base[r, b >> 3] ^= np.uint8(1 << (b & 7))
    return base


def check_case(q, t, bf, bfx, stats, tag):
    """Compare golden vs cv2 on one (q, t) pair; returns list of mismatch descriptions."""
    errs = []
    N, M = len(q), len(t)
    d = G.ham(q, t)
    gm, gk, gc = G.match(q, t, d), G.knn(q, t, 2, d), G.cross(q, t, d)
    if N == 0 or M == 0:
        stats["empty_cases"] += 1
        return errs
    cm = [dm(m) for m in bf.match(q, t)]
    ck = [[dm(m) for m in row] for row in bf.knnMatch(q, t, k=2)]
    cc = [dm(m) for m in bfx.match(q, t)]
    stats["match_results"] += len(cm)
    stats["knn_results"] += sum(len(r) for r in ck)
    stats["cross_results"] += len(cc)
    stats["tied_best"] += int(sum(int((d[i] == d[i].min()).sum() > 1) for i in range(N)))
    if gm != cm:
        errs.append(f"{tag}: match differs")
    if gk != ck:
        errs.append(f"{tag}: knn2 differs")
    if gc != cc:
        errs.append(f"{tag}: crossCheck differs")
    if M <= 3:   # k > M
        for k in (1, 3, 4):
            if G.knn(q, t, k, d) != [[dm(m) for m in row] for row in bf.knnMatch(q, t, k=k)]:
                errs.append(f"{tag}: knn k={k} differs")
        stats["k_gt_m_checks"] += 3
    # decoded RTL stream (bfm_frame, capacity 1024 x 1024 as the RTL) vs cv2 results on the stored sets
    if N > G.MAX_Q or M > G.MAX_T:
        q, t = q[:G.MAX_Q], t[:G.MAX_T]
        N, M = len(q), len(t)
        d = d[:N, :M]
        cm = [dm(m) for m in bf.match(q, t)]
        ck = [[dm(m) for m in row] for row in bf.knnMatch(q, t, k=2)]
        cc = [dm(m) for m in bfx.match(q, t)]
        stats["stream_truncated_cases"] += 1
    for mode in (0, 1, 2, 3):
        for r in (None, list(RATIOS)[stats["cases"] % len(RATIOS)]):
            num, den = RATIOS[r] if r else (int(stats["cases"] * 37 % 256), int(stats["cases"] * 91 % 256))
            beats, tl, _ = G.bfm_frame(t, q, mode, r is not None, num, den, d=d)
            recs = [G.decode_rec(b) for b in beats[:-1]]
            ftr = G.decode_ftr(beats[-1])
            sel = cc if mode >= 2 else cm
            exp = []
            for (qi, ti, dist) in sel:
                kr = ck[qi]
                if r is not None:   # the usual Python idiom on the cv2 knnMatch result, double ratio
                    ok = len(kr) == 2 and kr[0][2] < r * kr[1][2]
                else:               # ratio disabled: flag only (random num/den, integer form)
                    ok = len(kr) == 2 and den * kr[0][2] < num * kr[1][2]
                if r is not None and not ok:
                    continue
                v2 = mode != 0 and len(kr) == 2
                exp.append((qi, ti, dist, kr[1][1] if v2 else 0, kr[1][2] if v2 else 0, int(v2), int(ok)))
            got = [(x["i"], x["j1"], x["d1"], x["j2"], x["d2"], x["valid2"], x["ok"]) for x in recs]
            if got != exp or ftr["count"] != len(exp) or ftr["n"] != N or ftr["m"] != M or tl[-1] != 1:
                errs.append(f"{tag}: stream mode {mode} ratio {r} differs")
            stats["stream_records"] += len(got)
    return errs


def random_cases(n_cases, rng, bf, bfx, stats, errs, quick):
    kinds = ["uniform", "lowent", "pool", "dup"]
    big_every = 25 if not quick else 10 ** 9
    for c in range(n_cases):
        kind = kinds[c % len(kinds)]
        r = rng.random()
        if c % big_every == 7:
            N, M = int(rng.integers(1000, 1101)), int(rng.integers(1000, 1101))
        elif r < 0.10:
            N, M = 1, int(rng.integers(1, 80))
        elif r < 0.20:
            N, M = int(rng.integers(1, 80)), 1
        elif r < 0.27:
            N, M = int(rng.integers(0, 4)), int(rng.integers(0, 4))
        elif r < 0.85:
            N, M = int(rng.integers(1, 96)), int(rng.integers(1, 96))
        else:
            N, M = int(rng.integers(1, 400)), int(rng.integers(1, 400))
        pool = rng.integers(0, 256, (int(rng.integers(1, 9)), 32), dtype=np.uint8)
        if kind == "dup":     # exact duplicates in train and query (copies of each other)
            t = gen_set(rng, M, "pool", pool[:2])
            t = t[rng.integers(0, max(1, len(t)), M)] if M else t
            q = t[rng.integers(0, M, N)] if (M and N) else gen_set(rng, N, "uniform")
            if N and rng.random() < 0.5:
                q = np.concatenate([q[: N // 2], gen_set(rng, N - N // 2, "pool", pool)])[:N]
        else:
            t = gen_set(rng, M, kind, pool)
            q = gen_set(rng, N, kind, pool)
        stats["cases"] += 1
        stats["kinds"][kind] = stats["kinds"].get(kind, 0) + 1
        stats["max_n"] = max(stats["max_n"], N)
        stats["max_m"] = max(stats["max_m"], M)
        errs += check_case(np.ascontiguousarray(q), np.ascontiguousarray(t), bf, bfx, stats, f"random#{c}")


def real_pairs(quick):
    """Yield (name, I1, I2) synthetic rotated / scaled pairs of bundled images."""
    from datasets import base_images
    ims = base_images()
    names = [n for n in ["camera", "astronaut", "coffee", "chelsea", "brick", "china"] if n in ims][: 2 if quick else 5]
    warps = [("rot30", 30, 1.0), ("rot90", 90, 1.0), ("scale0.79", 0, 0.79), ("rot15s1.26", 15, 1.26)]
    for n in names:
        im = ims[n]
        s = 320 / max(im.shape)
        im = cv2.resize(im, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        h, w = im.shape
        for wn, ang, sc in (warps[:2] if quick else warps):
            A = cv2.getRotationMatrix2D(((w - 1) / 2, (h - 1) / 2), ang, sc)
            yield f"{n}/{wn}", im, cv2.warpAffine(im, A, (w, h), flags=cv2.INTER_LINEAR)


def v2_desc(img):
    from fbe_golden_v2 import golden_frame_v2
    from brief_golden import words_to_bytes
    out = []
    for lv in golden_frame_v2(img):
        if len(lv["words"]):
            out.append(words_to_bytes(lv["words"][lv["valid"]]))
    return np.concatenate(out) if out else np.zeros((0, 32), np.uint8)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", type=int, default=1200)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--out", default=os.path.join(ROOT, "build", "reports", "bfm_golden.json"))
    a = ap.parse_args()
    t0 = time.time()
    rng = np.random.default_rng(a.seed)
    bf = cv2.BFMatcher(cv2.NORM_HAMMING)
    bfx = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
    stats = dict(cases=0, kinds={}, empty_cases=0, match_results=0, knn_results=0, cross_results=0, tied_best=0,
                 k_gt_m_checks=0, stream_truncated_cases=0, stream_records=0, max_n=0, max_m=0)
    errs = []
    random_cases(100 if a.quick else a.cases, rng, bf, bfx, stats, errs, a.quick)
    rand_cases = stats["cases"]

    # empty-set behaviour of cv2 (informational; the contract defines "no records")
    e = np.zeros((0, 32), np.uint8)
    x = rng.integers(0, 256, (3, 32), dtype=np.uint8)
    cv2_empty = dict(match_n0=len(bf.match(e, x)), match_m0=len(bf.match(x, e)),
                     knn_n0=len(bf.knnMatch(e, x, k=2)), knn_m0=[len(r) for r in bf.knnMatch(x, e, k=2)])

    # real descriptors
    real = []
    orb = cv2.ORB_create(nfeatures=1000)
    for name, i1, i2 in real_pairs(a.quick):
        for src in ("v2_golden", "cv2_orb"):
            if src == "v2_golden":
                d1, d2 = v2_desc(i1), v2_desc(i2)
            else:
                d1 = orb.detectAndCompute(i1, None)[1]
                d2 = orb.detectAndCompute(i2, None)[1]
                d1 = d1 if d1 is not None else np.zeros((0, 32), np.uint8)
                d2 = d2 if d2 is not None else np.zeros((0, 32), np.uint8)
            n0 = len(errs)
            stats["cases"] += 1
            errs += check_case(np.ascontiguousarray(d2), np.ascontiguousarray(d1), bf, bfx, stats, f"{src}:{name}")
            real.append(dict(pair=name, source=src, n_query=len(d2), n_train=len(d1), mismatches=len(errs) - n0))

    # exhaustive ratio-form equivalence
    d = np.arange(257)
    ratio_mism = {}
    for r, (num, den) in RATIOS.items():
        ints = den * d[:, None] < num * d[None, :]
        flt = d[:, None].astype(np.float64) < r * d[None, :].astype(np.float64)
        ratio_mism[str(r)] = int((ints != flt).sum())

    rep = dict(cv2_version=cv2.__version__, seed=a.seed, quick=a.quick, random_cases=rand_cases,
               real_cases=len(real), total_cases=stats["cases"], stats=stats, real=real, cv2_empty_behaviour=cv2_empty,
               empty_contract="M == 0 or N == 0 -> no records (cv2.knnMatch returns N empty lists for M == 0)",
               ratio_exhaustive=dict(pairs_per_ratio=257 * 257, ratios={str(r): f"{n}/{dd}" for r, (n, dd) in RATIOS.items()},
                                     mismatches=ratio_mism),
               mismatches=len(errs), errors=errs[:50], seconds=round(time.time() - t0, 1))
    rep["pass"] = (len(errs) == 0 and sum(ratio_mism.values()) == 0 and (a.quick or rand_cases >= 1000)
                   and all(r["n_query"] > 0 and r["n_train"] > 0 for r in real))
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    json.dump(rep, open(a.out, "w"), indent=1)
    print(f"bfm golden vs cv2 {cv2.__version__}: {stats['cases']} cases ({rand_cases} random, {len(real)} real), "
          f"{len(errs)} mismatches, ratio exhaustive mismatches {sum(ratio_mism.values())}, "
          f"{stats['tied_best']} tied-best queries, {rep['seconds']} s -> {'PASS' if rep['pass'] else 'FAIL'}")
    for e_ in errs[:10]:
        print("  ", e_)
    sys.exit(0 if rep["pass"] else 1)


if __name__ == "__main__":
    main()
