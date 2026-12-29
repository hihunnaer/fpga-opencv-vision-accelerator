#!/usr/bin/env python3
"""G1: every golden stage vs OpenCV 5.1.0 (external oracle), 0 mismatch required.

usage: python3 tests/g1_oracle.py [--quick] [--out build/reports/g1.json]
"""
import argparse, json, os, sys, time
import numpy as np
import cv2

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "golden"))
from aexact import athresh, contours, approx, fp64, scenes                    # noqa: E402
from aexact.frontend import run_frontend, FrontendCfg                        # noqa: E402
from aexact.driver import DictInfo, detect_from_candidates, same_as_opencv   # noqa: E402


def g1_athresh(n_img, rng):
    pix = bad = imgs = 0
    sizes = [(1, 1), (1, 7), (7, 1), (2, 2), (1, 40), (40, 1), (3, 3), (12, 12), (22, 23), (240, 320)]
    Cs = [7, 7.5, -3.2, 0, 2.9, -3, 12.25]
    for i in range(n_img):
        h, w = sizes[i] if i < len(sizes) else (int(rng.integers(1, 120)), int(rng.integers(1, 160)))
        kind = i % 4
        if kind == 0:
            img = rng.integers(0, 256, (h, w))
        elif kind == 1:
            img = cv2.GaussianBlur(rng.integers(0, 256, (h, w)).astype(np.float32), (0, 0), 3) if min(h, w) > 1 else rng.integers(0, 256, (h, w))
        elif kind == 2:
            img = np.full((h, w), int(rng.integers(0, 256)))
        else:
            yy, xx = np.mgrid[0:h, 0:w]
            img = (xx * rng.uniform(0, 3) + yy * rng.uniform(0, 3) + rng.normal(0, 4, (h, w)))
        img = np.clip(img, 0, 255).astype(np.uint8)
        imgs += 1
        for k in (3, 13, 23, 5, 21):
            C = Cs[(i + k) % len(Cs)]
            for inv in (True, False):
                ref = cv2.adaptiveThreshold(img, 255, cv2.ADAPTIVE_THRESH_MEAN_C,
                                            cv2.THRESH_BINARY_INV if inv else cv2.THRESH_BINARY, k, C)
                mine = athresh.adaptive_threshold(img, k, C, inverse=inv)
                bad += int((ref != mine).sum())
                pix += img.size
    # reciprocal constants exhaustive check
    magic_bad = 0
    for k, (add, mul, sh) in athresh.MAGIC.items():
        A = k * k
        S = np.arange(0, 255 * A + 1, dtype=np.int64)
        magic_bad += int(np.count_nonzero(((S + add) * mul >> sh) != (S + (A - 1) // 2) // A))
    return dict(images=imgs, pixels_compared=pix, mismatches=bad, magic_mismatches=magic_bad)


def binary_cases(n, rng):
    for i in range(n):
        t = i % 10
        h, w = int(rng.integers(1, 90)), int(rng.integers(1, 120))
        if t == 0:
            b = rng.random((h, w)) < rng.uniform(0.05, 0.95)
        elif t == 1:   # blocky noise
            b = rng.random(((h + 2) // 3, (w + 2) // 3)) < 0.5
            b = np.kron(b, np.ones((3, 3), bool))[:h, :w]
        elif t == 2:   # nested squares / rings with holes
            h, w = 80, 100
            b = np.zeros((h, w), bool)
            for r in range(0, 38, int(rng.integers(2, 5))):
                b[r:h - r, r:w - r] = (r // 2) % 2 == 0
        elif t == 3:   # 1-px lines incl. diagonals
            b = np.zeros((h, w), np.uint8)
            for _ in range(8):
                cv2.line(b, tuple(int(v) for v in rng.integers(0, max(w, h), 2)),
                         tuple(int(v) for v in rng.integers(0, max(w, h), 2)), 1, 1)
            b = b > 0
        elif t == 4:   # touching borders
            b = np.zeros((h, w), bool)
            b[0, :] = b[-1, :] = b[:, 0] = b[:, -1] = True
            b |= rng.random((h, w)) < 0.2
        elif t == 5:   # checkerboard noise (max contour count)
            yy, xx = np.mgrid[0:h, 0:w]
            b = ((xx + yy) % 2 == 0) & (rng.random((h, w)) < 0.9)
        elif t == 6:   # spiral
            h, w = 60, 80
            b = np.zeros((h, w), bool)
            y0, x0, y1, x1 = 0, 0, h - 1, w - 1
            while y0 <= y1 and x0 <= x1:
                b[y0, x0:x1 + 1] = True; b[y0:y1 + 1, x1] = True
                b[y1, x0:x1 + 1] = True; b[y0 + 2:y1 + 1, x0] = True
                y0 += 2; x0 += 2; y1 -= 2; x1 -= 2
                if y0 <= y1 and x0 <= x1:
                    b[y0 - 1, x0 - 1] = True
        elif t == 7:   # all 0 / all 1 / tiny
            b = np.full((h, w), bool(i % 20 < 10))
        elif t == 8:
            b = rng.random((1, w)) < 0.5 if i % 20 < 10 else rng.random((h, 1)) < 0.5
        else:          # adaptive threshold of a scene
            sc = scenes.make_scene(int(rng.integers(0, 1 << 30)), 160, 120)
            b = athresh.adaptive_threshold(sc["gray"], [3, 13, 23][i % 3], 7) > 0
        yield (b.astype(np.uint8) * 255)


def g1_contours(n, rng):
    imgs = cnt = pts = bad = 0
    for b in binary_cases(n, rng):
        ref, _ = cv2.findContours(b.copy(), cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
        mine = contours.find_contours_list(b)
        imgs += 1
        cnt += len(ref)
        pts += sum(len(c) for c in ref)
        if len(ref) != len(mine) or not all(np.array_equal(a.reshape(-1, 2), m) for a, m in zip(ref, mine)):
            bad += 1
    return dict(images=imgs, contours=cnt, points=pts, mismatching_images=bad)


def g1_truco_strips(n, rng):
    """single-strip golden == multi-strip TRUCO (what aruco runs with N threads)."""
    sys.path.insert(0, os.path.dirname(__file__))
    import truco_multistrip as tm
    imgs = bad = 0
    for b in binary_cases(n, rng):
        if b.shape[0] < 2:
            continue
        ref = contours.find_contours_list(b)
        for nst in (2, 3, 4, 8):
            ms = tm.truco(b, nst)
            if len(ms) != len(ref) or not all(np.array_equal(a, m) for a, m in zip(ms, ref)):
                bad += 1
        imgs += 1
    return dict(images=imgs, strip_counts=[2, 3, 4, 8], mismatches=bad)


def g1_approx(n_target, rng):
    n = bad = n4 = 0
    while n < n_target:
        sc = scenes.make_scene(int(rng.integers(0, 1 << 30)), 320, 240)
        for k in (3, 13, 23):
            b = athresh.adaptive_threshold(sc["gray"], k, 7)
            for c in contours.find_contours_list(b):
                for rate in (0.03, 0.01, 0.1):
                    eps = len(c) * rate
                    ref = cv2.approxPolyDP(c.reshape(-1, 1, 2), eps, True).reshape(-1, 2)
                    mine = np.array(approx.approx_poly_dp_closed(c, eps), np.int32).reshape(-1, 2)
                    n += 1
                    n4 += len(ref) == 4
                    if not np.array_equal(ref, mine):
                        bad += 1
                    if rate == 0.03 and len(c) >= 4:
                        # early-exit variant must agree on the 4-point decision
                        e = approx.approx_poly_dp_closed(c, eps, max_out=9)
                        if (e is not None and len(e) == 4) != (len(ref) == 4):
                            bad += 1
                        conv_ref = len(ref) > 0 and cv2.isContourConvex(ref.reshape(-1, 1, 2))
                        if len(ref) > 0 and approx.is_convex([tuple(p) for p in ref]) != conv_ref:
                            bad += 1
    return dict(contours=n, four_point_results=n4, mismatches=bad)


def g1_fp64(rng):
    bad = n = 0
    vals = []
    for nn in range(1, 6000):
        for r in (0.03, 0.05, 0.01, 0.1, 0.0300000001):
            e = nn * r
            vals.append((e, e))
            ee = e * e
            vals.append((ee, float(rng.integers(1, 1 << 22))))
            vals.append((ee * 0.5, float(rng.integers(1, 1 << 22))))
    for _ in range(200000):
        a = float(rng.uniform(0, 1e4)) * 2.0 ** int(rng.integers(-20, 20))
        b = float(rng.integers(1, 1 << 30))
        vals.append((a, b))
    for a, b in vals:
        n += 1
        if fp64.fmul(fp64.f2b(a), fp64.f2b(b)) != fp64.f2b(np.float64(a) * np.float64(b)):
            bad += 1
    for v in list(rng.integers(0, 1 << 53, 100000)) + list(range(0, 5000)):
        n += 1
        if fp64.i2d(int(v)) != fp64.f2b(float(int(v))):
            bad += 1
    return dict(operations=n, mismatches=bad)


def _e2e_one(args):
    seed, W, H, kind = args
    if kind == "scene":
        sc = scenes.make_scene(seed, W, H)
        gray, dname = sc["gray"], sc["dict_name"]
    elif kind == "border":
        sc = scenes.make_scene(seed, W, H, allow_border=True, n_markers=6)
        gray, dname = sc["gray"], sc["dict_name"]
    elif kind == "natural":
        names = ["camera", "astronaut", "coffee", "chelsea", "rocket", "page", "text", "moon"]
        gray = scenes.natural_image(names[seed % len(names)], W, H)
        dname = ["4x4_50", "6x6_250"][seed % 2]
    else:  # small quads around the perimeter / corner-distance limits
        rng = np.random.default_rng(seed)
        gray = np.full((H, W), 200, np.uint8)
        for _ in range(60):
            s = rng.uniform(2, 9)
            cx, cy = rng.uniform(0, W), rng.uniform(0, H)
            q = scenes._random_quad(rng, cx, cy, s, 0.15)
            cv2.fillConvexPoly(gray, np.round(q).astype(np.int32), int(rng.integers(0, 80)))
        dname = "4x4_50"
    d = scenes.get_dict(dname)
    cv2.setNumThreads(1 if seed % 7 == 0 else 4)
    ref = cv2.aruco.ArucoDetector(d, cv2.aruco.DetectorParameters()).detectMarkers(gray)
    fr = run_frontend(gray, FrontendCfg(W, H))
    per = [[c.quad for c in fr.cands if c.win == w] for w in range(3)]
    mine = detect_from_candidates(gray, per, DictInfo(d))
    ok, msg = same_as_opencv(mine, ref)
    qp = approx.QuadParams(W, H)
    edge = dict(perim_min=sum(c.npts == qp.min_pix for c in fr.cands),
                border3=sum(min(min(x, y, W - 1 - x, H - 1 - y) for x, y in c.quad) == 3 for c in fr.cands))
    return dict(seed=seed, kind=kind, W=W, ok=ok, msg=msg, det=len(ref[0]), rej=len(ref[2]),
                cands=len(fr.cands), **edge)


def g1_e2e(n, quick=False):
    import multiprocessing as mp
    Pool = mp.get_context("spawn").Pool   # fork + OpenCV thread pool can deadlock
    jobs = []
    for s in range(n):
        if s % 10 < 5:
            jobs.append((s, 640, 480, "scene"))
        elif s % 10 < 7:
            jobs.append((s, 320, 240, "scene"))
        elif s % 10 == 7:
            jobs.append((s, 640, 480, "border"))
        elif s % 10 == 8:
            jobs.append((s, 640, 480, "natural"))
        else:
            jobs.append((s, 640, 480, "smallquads"))
    with Pool(4) as p:
        rs = p.map(_e2e_one, jobs, chunksize=4)
    out = dict(scenes=len(rs), mismatches=sum(not r["ok"] for r in rs),
               detected=sum(r["det"] for r in rs), rejected=sum(r["rej"] for r in rs),
               candidates=sum(r["cands"] for r in rs),
               cands_at_min_perimeter=sum(r["perim_min"] for r in rs),
               cands_at_border_dist_3=sum(r["border3"] for r in rs),
               failures=[r for r in rs if not r["ok"]][:10])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--out", default="build/reports/g1.json")
    a = ap.parse_args()
    rng = np.random.default_rng(12345)
    q = a.quick
    t = time.time()
    rep = {}
    rep["athresh"] = g1_athresh(60 if q else 520, rng); print("athresh", rep["athresh"], flush=True)
    rep["contours"] = g1_contours(60 if q else 600, rng); print("contours", rep["contours"], flush=True)
    rep["truco_strips"] = g1_truco_strips(30 if q else 200, rng); print("truco_strips", rep["truco_strips"], flush=True)
    rep["approx"] = g1_approx(2000 if q else 12000, rng); print("approx", rep["approx"], flush=True)
    rep["fp64"] = g1_fp64(rng); print("fp64", rep["fp64"], flush=True)
    rep["e2e"] = g1_e2e(40 if q else 520); print("e2e", {k: v for k, v in rep["e2e"].items() if k != "failures"}, flush=True)
    rep["seconds"] = round(time.time() - t, 1)
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    json.dump(rep, open(a.out, "w"), indent=1)
    ok = (rep["athresh"]["mismatches"] == 0 and rep["athresh"]["magic_mismatches"] == 0 and
          rep["contours"]["mismatching_images"] == 0 and rep["truco_strips"]["mismatches"] == 0 and rep["approx"]["mismatches"] == 0 and
          rep["fp64"]["mismatches"] == 0 and rep["e2e"]["mismatches"] == 0)
    print("G1", "PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
