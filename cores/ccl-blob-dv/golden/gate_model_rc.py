"""Pre-RTL gate for the label-recycling model (golden/ccl_model_rc.py), run before any RTL comparison:
  * blob multiset == cv2.connectedComponentsWithStats (8-conn: area, bbox, sum_x, sum_y) on >= 300 images,
    all streamed back to back through ONE persistent model instance (free-list state carried over),
  * invariants per frame: peak live labels <= floor((3W+1)/4) (docs/spec_rc.md 4), every label back on the free
    list at the end of the frame, nothing pending, each blob emitted exactly once (multiset equality),
    blob emitted in the row-end pass of the row after its last row (ymax + 1, virtual row for the last row),
  * bound tightness: for each W in 1..10 a frame that reaches exactly floor((3W+1)/4) live labels
    (the extremal row triple of the exhaustive search),
  * many-blob frames: 1024x64 spacing-2 lattice (16,384 blobs) and 1024x1024 spacing-2 lattice (262,144 blobs)
    with MAX_LABELS=1024, no overflow.
Writes reports/gates_rc.json; exit 1 on any failure.
"""
import itertools
import json
import os
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from golden import ccl_model as M1  # noqa: E402
from golden import ccl_model_rc as R  # noqa: E402
from golden import stimgen as G  # noqa: E402
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import live_bound_proof as LB  # noqa: E402


def extremal_rows(W):
    """Rows P, Q, R maximising T(P,Q) + a(P,Q) + a(Q,R) (brute force, small W)."""
    def bit(v, x):
        return (v >> x) & 1 if 0 <= x < W else 0

    def T(P, Q):
        n, x = 0, 0
        while x < W:
            if bit(P, x) and not bit(P, x - 1):
                e = x
                while bit(P, e + 1):
                    e += 1
                n += any(bit(Q, k) for k in range(x - 1, e + 2))
                x = e + 1
            else:
                x += 1
        return n

    def A(U, L):
        return sum(1 for x in range(W) if bit(L, x) and not bit(L, x - 1) and not (bit(U, x - 1) or bit(U, x) or bit(U, x + 1)))

    N = 1 << W
    best, arg = -1, None
    aQR = [max(A(Q, Rr) for Rr in range(N)) for Q in range(N)]
    for P in range(N):
        for Q in range(N):
            v = T(P, Q) + A(P, Q) + aQR[Q]
            if v > best:
                best, arg = v, (P, Q)
    P, Q = arg
    Rr = next(r for r in range(N) if A(Q, r) == aQR[Q])
    m = np.zeros((4, W), np.uint8)       # empty row 0 so that every P run is a distinct blob
    for x in range(W):
        m[1, x], m[2, x], m[3, x] = bit(P, x), bit(Q, x), bit(Rr, x)
    return best, m


ROW_CHECKS = [0]


def check_frame(core, m, min_area=0, tag=""):
    r = core.frame(m, min_area=min_area)
    H, W = m.shape
    ref = M1.opencv_blobs(m, min_area)
    errs = []
    if not M1.multiset_equal(r["blobs"], ref):
        errs.append("blob multiset != OpenCV")
    if r["peak_live"] > R.live_bound(W):
        errs.append(f"peak live {r['peak_live']} > bound {R.live_bound(W)}")
    if r["overflow"]:
        errs.append("overflow")
    if r["free_at_end"] != core.cap or r["entries_at_end"] != core.cap:
        errs.append(f"free list not full at frame end ({r['free_at_end']}/{r['entries_at_end']} of {core.cap})")
    # per-row lemma (docs/spec_rc.md 4.1): live labels during row y <= T(P,Q) + A(P,Q) + A(Q,R), rows y-2..y
    rows = [list(map(int, r)) for r in (np.asarray(m) != 0)]
    z = [0] * W
    for y, pk in enumerate(r["row_peak"]):
        P = rows[y - 2] if y >= 2 and y - 2 < H else z
        Q = rows[y - 1] if y >= 1 and y - 1 < H else z
        Rr = rows[y] if y < H else z
        f = LB.F_direct(P, Q, Rr)
        ROW_CHECKS[0] += 1
        if pk > f:
            errs.append(f"row {y}: live {pk} > T+A+A = {f}")
            break
    # emission row: a blob is emitted at the end of row ymax+1 (virtual row H for blobs touching the last row)
    for b, er in zip(r["blobs"], r["emit_rows"]):
        ymax = b[1] + b[3] - 1
        if er != ymax + 1:
            errs.append(f"blob {b} emitted after row {er}, expected {ymax + 1}")
            break
    return r, ref, errs


def main():
    t0 = time.time()
    out = {}
    fails = []
    # ---- 300+ images, one persistent core (MAX_LABELS=1024, product build)
    core = R.RCCore(1024)
    names = list(G.SHAPES)
    n_img = blobs = 0
    peak_ratio = 0.0
    stats = dict(unions=0, recycled_allocs=0, candidates=0, skipped=0, max_find_depth=0)
    for i in range(320):
        name = names[i % len(names)]
        rng = np.random.default_rng(1000 + i)
        h, w = int(rng.integers(1, 97)), int(rng.integers(1, 129))
        if i % 10 == 0:
            h, w = int(rng.integers(100, 241)), int(rng.integers(100, 321))
        m = G.shape(name, h, w, 1000 + i)
        ma = int(rng.integers(1, 6)) if i % 7 == 3 else 0
        r, ref, errs = check_frame(core, m, ma)
        n_img += 1
        blobs += len(ref)
        peak_ratio = max(peak_ratio, r["peak_live"] / max(1, R.live_bound(w)))
        for k in ("unions", "recycled_allocs", "candidates", "skipped"):
            stats[k] += r[k]
        stats["max_find_depth"] = max(stats["max_find_depth"], r["max_find_depth"])
        if errs:
            fails.append(f"img {i} {name} {h}x{w}: {errs}")
    out["model_rc_vs_opencv"] = dict(images=n_img, blobs=blobs, mismatching_images=len(fails),
                                     max_peak_over_bound=round(peak_ratio, 3), **stats)
    # ---- bound tightness, W = 1..12, on a core whose capacity is exactly the bound (CAP = floor((3W+1)/4))
    tight = {}
    for W in range(1, 11):
        best, m = extremal_rows(W)
        cap = R.live_bound(W)
        c = R.RCCore(16, cap=cap)
        r, ref, errs = check_frame(c, m, 0)
        tight[W] = dict(bound=cap, search_max=best, peak=r["peak_live"], ok=(r["peak_live"] == cap == best and not errs))
        if not tight[W]["ok"]:
            fails.append(f"tightness W={W}: {tight[W]} {errs}")
    out["bound_tightness"] = tight
    # ---- exhaustive small frames on tight-capacity cores: every 4x4 and 5x4 frame back to back
    exh = {}
    for (W, H) in ((3, 3), (4, 4), (5, 4)):
        cap = R.live_bound(W)
        c = R.RCCore(8, cap=cap)
        nbad = 0
        peak = 0
        for idx in range(1 << (W * H)):
            m = np.array([(idx >> p) & 1 for p in range(W * H)], np.uint8).reshape(H, W)
            r, ref, errs = check_frame(c, m, 0)
            peak = max(peak, r["peak_live"])
            if errs:
                nbad += 1
                if nbad < 3:
                    fails.append(f"exhaustive {W}x{H} idx {idx}: {errs}")
        exh[f"{W}x{H}"] = dict(frames=1 << (W * H), mismatches=nbad, cap=cap, max_peak=peak)
    out["exhaustive_tight_cap"] = exh
    # ---- many-blob frames
    big = {}
    for tag, m in (("lattice_1024x64_s2", G.dot_lattice(64, 1024, 0, 2)),
                   ("lattice_1024x1024_s2", G.dot_lattice(1024, 1024, 0, 2))):
        c = R.RCCore(1024)
        ts = time.time()
        r = c.frame(m)
        ok = (len(r["blobs"]) == int(m.sum()) and not r["overflow"] and r["free_at_end"] == c.cap
              and r["peak_live"] <= R.live_bound(m.shape[1]))
        if tag.endswith("x64_s2"):
            ok = ok and M1.multiset_equal(r["blobs"], M1.opencv_blobs(m))
        big[tag] = dict(blobs=len(r["blobs"]), peak_live=r["peak_live"], bound=R.live_bound(m.shape[1]),
                        overflow=r["overflow"], ok=ok, seconds=round(time.time() - ts, 1))
        if not ok:
            fails.append(f"{tag}: {big[tag]}")
    out["many_blobs"] = big
    out["row_lemma_checks"] = ROW_CHECKS[0]
    out["fails"] = fails[:20]
    out["seconds"] = round(time.time() - t0, 1)
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    json.dump(out, open(os.path.join(ROOT, "reports", "gates_rc.json"), "w"), indent=2)
    print(json.dumps({k: v for k, v in out.items() if k != "bound_tightness"}, indent=1))
    print("tightness:", {w: (v["peak"], v["bound"]) for w, v in tight.items()})
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
