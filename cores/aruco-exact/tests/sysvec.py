#!/usr/bin/env python3
"""System-level (G2/G3) vectors and checker for the full RTL front-end.

gen:   python3 tests/sysvec.py gen  <dir> <set>      writes <dir>/list.txt + frame files
check: python3 tests/sysvec.py check <dir> <beats.txt> [--json out]

list.txt lines:  <raw file> W H k0 k1 k2 idelta min_pix max_pix acc_hex corner_hex border win_en
beats.txt lines (written by tb/system harness): 48 hex digits (192-bit tdata) + " " + tlast
"""
import json, math, os, sys
import numpy as np
import cv2

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "golden"))
from aexact import scenes, fp64                                         # noqa: E402
from aexact.frontend import run_frontend, FrontendCfg                   # noqa: E402
from aexact.driver import DictInfo, DetectorCfg, detect_from_candidates, same_as_opencv  # noqa: E402

MAX_W, MAX_H = 320, 240
MAX_CONTOURS = int(os.environ.get("AE_MAX_CONTOURS", "65535"))
MAX_PTS = int(os.environ.get("AE_MAX_PTS", "2048"))


def frame_list(which):
    """yields (gray, cfgdict, meta)"""
    rng = np.random.default_rng({"g2": 1, "g3": 2, "smoke": 3}[which])
    if which in ("g2", "smoke"):
        n = 120 if which == "g2" else 6
        for i in range(n):
            if i % 12 == 11:
                g = scenes.natural_image(["camera", "astronaut", "coffee", "chelsea"][i % 4], MAX_W, MAX_H)
                yield g, {}, dict(kind="natural", dict=["4x4_50", "6x6_250"][i % 2])
            else:
                sc = scenes.make_scene(5000 + i, MAX_W, MAX_H, allow_border=(i % 5 == 4))
                yield sc["gray"], {}, dict(kind="scene", dict=sc["dict_name"])
        return
    # ---- g3 stress ----
    W, H = MAX_W, MAX_H
    def spiral(h, w):
        b = np.zeros((h, w), np.uint8)
        y0, x0, y1, x1 = 1, 1, h - 2, w - 2
        while y0 <= y1 and x0 <= x1:
            b[y0, x0:x1 + 1] = 1; b[y0:y1 + 1, x1] = 1
            b[y1, x0:x1 + 1] = 1; b[y0 + 2:y1 + 1, x0] = 1
            y0 += 2; x0 += 2; y1 -= 2; x1 -= 2
            if y0 <= y1 and x0 <= x1:
                b[y0 - 1, x0 - 1] = 1
        return b
    def as_gray(b):            # foreground (1) must threshold to 255 in all windows: dark pixels on bright
        return np.where(b > 0, 0, 255).astype(np.uint8)
    yield as_gray(spiral(H, W)), {}, dict(kind="spiral")
    yield as_gray(spiral(H, W)), dict(max_pix=10 ** 6), dict(kind="spiral_maxpix", expect_ovf=True)  # > MAX_PTS points
    # long, size-rejected contours (> max_pix, > MAX_PTS in the ovf build) must not raise ovf_points
    for i in range(2):
        sc = scenes.make_scene(7800 + i, W, H)
        g = sc["gray"].copy()
        pts = []
        for k in range(0, 300, 6):
            pts += [(8 + k, 2), (8 + k, 14), (11 + k, 14), (11 + k, 2)]
        cv2.polylines(g, [np.array(pts, np.int32)], False, 0, 1)
        yield g, {}, dict(kind="serpentine", dict=sc["dict_name"])
    # extreme but OpenCV-legal rates: fp64 products leave the normal range (saturation path)
    rect = np.full((H, W), 220, np.uint8); rect[60:160, 80:200] = 20
    yield rect, dict(accuracy_rate=1e-160), dict(kind="tiny_acc", dict="4x4_50")
    yield rect, dict(min_corner_rate=1e-170), dict(kind="tiny_corner", dict="4x4_50")
    yield rect, dict(min_corner_rate=1e160), dict(kind="huge_corner", dict="4x4_50")
    sc = scenes.make_scene(7810, W, H)
    yield sc["gray"], dict(windows=(5, 13, 21), C=5.5, accuracy_rate=0.05, min_corner_rate=0.08,
                           min_perim_rate=0.05, max_perim_rate=2.0, min_dist_border=5), \
        dict(kind="cfg_cv", dict=sc["dict_name"])
    b = np.zeros((H, W), np.uint8)
    for r in range(0, 118, 3):
        b[r:H - r, r:W - r] = (r // 3) % 2 == 0
    yield as_gray(b), {}, dict(kind="nested")
    b = np.zeros((H, W), np.uint8)
    b[20:220, 10:12] = 1
    for x in range(10, 310, 4):
        b[20:200, x] = 1
    yield as_gray(b), {}, dict(kind="comb")
    yy, xx = np.mgrid[0:H, 0:W]
    yield as_gray(((xx + yy) % 2 == 0).astype(np.uint8)), {}, dict(kind="checker")
    yield as_gray((rng.random((H, W)) < 0.5).astype(np.uint8)), {}, dict(kind="noise50")
    yield rng.integers(0, 256, (H, W)).astype(np.uint8), {}, dict(kind="graynoise")
    yield np.zeros((H, W), np.uint8), {}, dict(kind="black")
    yield np.full((H, W), 255, np.uint8), {}, dict(kind="white")
    for (w, h) in [(1, 1), (1, 240), (320, 1), (2, 2), (5, 3), (23, 23), (24, 7)]:
        yield rng.integers(0, 256, (h, w)).astype(np.uint8), {}, dict(kind="tiny%dx%d" % (w, h))
    # markers touching / near the frame edge, close together, occluded
    for i in range(6):
        sc = scenes.make_scene(9000 + i, W, H, allow_border=True, n_markers=6, max_persp=0.2)
        g = sc["gray"].copy()
        if i % 2:   # partial occlusion bars
            for _ in range(4):
                x0, y0 = int(rng.integers(0, W)), int(rng.integers(0, H))
                cv2.rectangle(g, (x0, y0), (x0 + int(rng.integers(5, 40)), y0 + int(rng.integers(3, 12))),
                              int(rng.integers(0, 255)), -1)
        yield g, {}, dict(kind="edge_occl", dict=sc["dict_name"])
    d = scenes.get_dict("4x4_50")
    g = np.full((H, W), 230, np.uint8)
    for j in range(12):          # markers almost touching each other
        m = cv2.aruco.generateImageMarker(d, j, 36)
        y, x = 12 + (j // 6) * 110, 8 + (j % 6) * 51
        g[y:y + 36, x:x + 36] = m
    yield g, {}, dict(kind="close", dict="4x4_50")
    # configuration variants (shadowing + CSR coverage)
    sc = scenes.make_scene(9100, W, H)
    yield sc["gray"], dict(windows=(5, 7, 21), C=3.0), dict(kind="cfg_k", dict=sc["dict_name"])
    yield sc["gray"], dict(win_en=0b101), dict(kind="cfg_en", dict=sc["dict_name"])
    yield sc["gray"], dict(C=-2.0, accuracy_rate=0.05, min_corner_rate=0.02, min_dist_border=10), dict(kind="cfg_rates")
    sc = scenes.make_scene(9101, 200, 150)
    yield sc["gray"], {}, dict(kind="smaller_res", dict=sc["dict_name"])
    # truncated frames (SOF of the next frame arrives early): RTL zero-pads; next frame must be exact
    sc = scenes.make_scene(9102, W, H)
    yield sc["gray"], {}, dict(kind="short_rows", npix=W * 100 + 37)
    yield sc["gray"], {}, dict(kind="after_short", dict=sc["dict_name"])
    yield sc["gray"], {}, dict(kind="short_1px", npix=W * H - 1)
    yield sc["gray"], {}, dict(kind="after_short2", dict=sc["dict_name"])


def cv_params(over):
    """DetectorParameters (+ driver cfg) equivalent to a front-end override, or None when the
    override has no OpenCV equivalent (window enable mask, explicit pixel limits, 3 windows
    that are not min/min+step/max)."""
    P = cv2.aruco.DetectorParameters()
    class D(DetectorCfg):
        pass
    for k, v in over.items():
        if k == "windows":
            a, b, c = v
            if b - a != c - b or b - a <= 0:
                return None
            P.adaptiveThreshWinSizeMin, P.adaptiveThreshWinSizeMax, P.adaptiveThreshWinSizeStep = a, c, b - a
        elif k == "C":
            P.adaptiveThreshConstant = v
        elif k == "accuracy_rate":
            P.polygonalApproxAccuracyRate = v
        elif k == "min_corner_rate":
            P.minCornerDistanceRate = v
        elif k == "min_perim_rate":
            P.minMarkerPerimeterRate = v
        elif k == "max_perim_rate":
            P.maxMarkerPerimeterRate = v
        elif k == "min_dist_border":
            P.minDistanceToBorder = v
            D.minDistanceToBorder = v
        else:
            return None
    return P, D


def cfg_of(gray, over):
    H, W = gray.shape
    c = FrontendCfg(W, H, max_contours=MAX_CONTOURS, max_pts=MAX_PTS)
    for k, v in over.items():
        setattr(c, k, v)
    qp_min = int(c.min_perim_rate * max(W, H))
    qp_max = int(c.max_perim_rate * max(W, H))
    if c.min_pix is None:
        c.min_pix = qp_min
    if c.max_pix is None:
        c.max_pix = qp_max
    return c


def gen(outdir, which):
    os.makedirs(outdir, exist_ok=True)
    lines = []
    meta = []
    for i, (g, over, m) in enumerate(frame_list(which)):
        H, W = g.shape
        c = cfg_of(g, over)
        raw = "f%04d.raw" % i
        npix = m.get("npix", -1)
        g.tofile(os.path.join(outdir, raw))
        lines.append("%s %d %d %d %d %d %d %d %d %016x %016x %d %d" % (
            raw, W, H, c.windows[0], c.windows[1], c.windows[2], math.floor(c.C), c.min_pix, c.max_pix,
            fp64.f2b(c.accuracy_rate), fp64.f2b(c.min_corner_rate), c.min_dist_border, c.win_en)
            + (" %d" % npix if npix >= 0 else ""))
        meta.append(dict(over={k: (list(v) if isinstance(v, tuple) else v) for k, v in over.items()}, **m))
    open(os.path.join(outdir, "list.txt"), "w").write("\n".join(lines) + "\n")
    json.dump(meta, open(os.path.join(outdir, "meta.json"), "w"))
    print("wrote", len(lines), "frames to", outdir)


def parse_beats(path):
    frames, cur = [], []
    for ln in open(path):
        ln = ln.split()
        if not ln:
            continue
        v = int(ln[0], 16)
        last = int(ln[1])
        f = lambda lo, w: (v >> lo) & ((1 << w) - 1)
        if f(146, 1):
            assert last == 1, "footer without TLAST"
            frames.append(dict(cands=cur, ncand=f(0, 16), contours=[f(16, 16), f(32, 16), f(48, 16)],
                               ovf_c=[f(64 + i, 1) for i in range(3)], ovf_p=[f(67 + i, 1) for i in range(3)],
                               frame=f(160, 32)))
            cur = []
        else:
            assert last == 0, "TLAST on a candidate beat"
            q = [(f(32 * j, 16), f(32 * j + 16, 16)) for j in range(4)]
            cur.append(dict(quad=q, npts=f(128, 16), win=f(144, 2), near=f(147, 1), seq=f(148, 16)))
    assert not cur, "trailing candidates without footer"
    return frames


def check(outdir, beats, jout=None):
    lst = [l.split() for l in open(os.path.join(outdir, "list.txt")) if l.strip()]
    meta = json.load(open(os.path.join(outdir, "meta.json")))
    got = parse_beats(beats)
    rep = dict(frames_expected=len(lst), frames_received=len(got), beat_mismatch_frames=0,
               cands=0, e2e_checked=0, e2e_mismatch=0, detected=0, rejected=0, failures=[])
    for i, (l, m) in enumerate(zip(lst, meta)):
        W, H = int(l[1]), int(l[2])
        g = np.fromfile(os.path.join(outdir, l[0]), np.uint8).reshape(H, W)
        if "npix" in m:          # RTL contract: missing pixels of a short frame are zero
            g = g.copy().reshape(-1); g[m["npix"]:] = 0; g = g.reshape(H, W)
        over = dict(m["over"])
        if "windows" in over:
            over["windows"] = tuple(over["windows"])
        c = cfg_of(g, over)
        fr = run_frontend(g, c)
        if i >= len(got):
            rep["beat_mismatch_frames"] += 1
            rep["failures"].append((i, "missing frame"))
            continue
        gf = got[i]
        ok = gf["frame"] == i and gf["ncand"] == len(fr.cands) == len(gf["cands"]) \
            and gf["contours"] == fr.contours and gf["ovf_c"] == fr.ovf_contours and gf["ovf_p"] == fr.ovf_points
        for w in range(3):
            e = [(cc.quad, cc.npts, cc.seq, int(cc.near_border)) for cc in fr.cands if cc.win == w]
            r = [(cc["quad"], cc["npts"], cc["seq"], cc["near"]) for cc in gf["cands"] if cc["win"] == w]
            e = [([tuple(p) for p in q], n, s, nb) for q, n, s, nb in e]
            ok = ok and e == r
        rep["cands"] += len(gf["cands"])
        if not ok:
            rep["beat_mismatch_frames"] += 1
            rep["failures"].append((i, m.get("kind"), "beats", gf["ncand"], len(fr.cands), gf["contours"], fr.contours))
        # end-to-end with the driver vs OpenCV (only default-parameter frames are comparable)
        # frames whose contour/point limits overflowed are truncated by contract: they are checked
        # beat-for-beat against the golden model above, but cannot equal detectMarkers
        overflowed = any(fr.ovf_contours) or any(fr.ovf_points)
        if overflowed:
            rep["e2e_skipped_overflow"] = rep.get("e2e_skipped_overflow", 0) + 1
            rep["ovf_frames"] = rep.get("ovf_frames", []) + [i]
        cvp = cv_params(m["over"]) if "dict" in m else None
        if cvp is not None and not overflowed:
            d = scenes.get_dict(m["dict"])
            per = [[cc["quad"] for cc in gf["cands"] if cc["win"] == w] for w in range(3)]
            mine = detect_from_candidates(g, per, DictInfo(d), cvp[1])
            ref = cv2.aruco.ArucoDetector(d, cvp[0]).detectMarkers(g)
            e2e_ok, msg = same_as_opencv(mine, ref)
            rep["e2e_checked"] += 1
            rep["detected"] += len(ref[0])
            rep["rejected"] += len(ref[2])
            if not e2e_ok:
                rep["e2e_mismatch"] += 1
                rep["failures"].append((i, m.get("kind"), "e2e", msg))
    n_dict = sum(1 for m in meta if "dict" in m and cv_params(m["over"]) is not None)
    rep["pass"] = rep["frames_expected"] == rep["frames_received"] and rep["beat_mismatch_frames"] == 0 \
        and rep["e2e_mismatch"] == 0 and (n_dict == 0 or rep["e2e_checked"] > 0)
    if os.environ.get("AE_EXPECT_NO_OVF"):
        # default-limit sets: exactly the frames marked expect_ovf may overflow
        want = [i for i, m in enumerate(meta) if m.get("expect_ovf")]
        if rep.get("ovf_frames", []) != want:
            rep["pass"] = False
            rep["failures"].append(("ovf frames", rep.get("ovf_frames", []), "expected", want))
    print(json.dumps({k: v for k, v in rep.items() if k != "failures"}), rep["failures"][:5])
    if jout:
        os.makedirs(os.path.dirname(jout), exist_ok=True)
        json.dump(rep, open(jout, "w"), indent=1)
    return rep["pass"]


if __name__ == "__main__":
    if sys.argv[1] == "gen":
        gen(sys.argv[2], sys.argv[3])
    else:
        j = sys.argv[sys.argv.index("--json") + 1] if "--json" in sys.argv else None
        sys.exit(0 if check(sys.argv[2], sys.argv[3], j) else 1)
