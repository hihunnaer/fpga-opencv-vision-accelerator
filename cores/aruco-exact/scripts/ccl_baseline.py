#!/usr/bin/env python3
"""Reference point for "why exact": a typical FPGA-style candidate generator
(connected-component labelling + 4 extreme points per blob) fed into the *same*
driver, compared with cv2.aruco.ArucoDetector on the same scenes.

Candidate generator (common in published FPGA marker detectors):
  same 3 adaptive-threshold windows -> 8-connected CCL of foreground
  -> per component: bounding-box size filter on perimeter-equivalent
  -> corners = argmin(x+y), argmax(x-y), argmax(x+y), argmin(x-y)
  -> keep convex quads with the same corner-distance rule.
Note: CCL blobs are filled regions, so the *inner* square (marker border's inner
edge, which OpenCV finds as a hole contour) is never produced.
"""
import json, os, sys
import numpy as np
import cv2

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "golden"))
from aexact import scenes, athresh                                    # noqa: E402
from aexact.driver import DictInfo, detect_from_candidates            # noqa: E402
from aexact.frontend import run_frontend, FrontendCfg                 # noqa: E402


def ccl_candidates(gray):
    H, W = gray.shape
    m = max(W, H)
    out = []
    for k in (3, 13, 23):
        b = athresh.adaptive_threshold(gray, k, 7)
        n, lab, st, _ = cv2.connectedComponentsWithStats(b, connectivity=8)
        lst = []
        for i in range(1, n):
            x, y, w, h, area = st[i]
            per = 2 * (w + h)
            if per < 0.03 * m or per > 4.0 * m or w < 4 or h < 4:
                continue
            ys, xs = np.nonzero(lab[y:y + h, x:x + w] == i)
            xs = xs + x
            ys = ys + y
            s, d = xs + ys, xs - ys
            idx = [np.argmin(s), np.argmax(d), np.argmax(s), np.argmin(d)]
            q = [(int(xs[j]), int(ys[j])) for j in idx]
            if len(set(q)) < 4 or not cv2.isContourConvex(np.array(q, np.int32).reshape(-1, 1, 2)):
                continue
            md = min((q[j][0] - q[(j + 1) % 4][0]) ** 2 + (q[j][1] - q[(j + 1) % 4][1]) ** 2 for j in range(4))
            if md < (0.05 * per) ** 2:
                continue
            lst.append(q)
        out.append(lst)
    return out


def main(n=200, outp="build/reports/ccl_baseline.json"):
    tot = dict(scenes=0, gt_markers=0, cv_det=0, ccl_det=0, ccl_wrong_id=0, ccl_missed=0,
               ccl_extra=0, corner_mismatch=0, cv_cands=0, ccl_cands=0, cand_set_diff=0,
               exact_det=0)
    for s in range(n):
        W, H = (640, 480)
        sc = scenes.make_scene(10000 + s, W, H)
        d = scenes.get_dict(sc["dict_name"])
        di = DictInfo(d)
        g = sc["gray"]
        ref = cv2.aruco.ArucoDetector(d, cv2.aruco.DetectorParameters()).detectMarkers(g)
        fr = run_frontend(g, FrontendCfg(W, H))
        ours = [[c.quad for c in fr.cands if c.win == w] for w in range(3)]
        ex = detect_from_candidates(g, ours, di)
        cc = ccl_candidates(g)
        mine = detect_from_candidates(g, cc, di)
        rid = [] if ref[1] is None else list(ref[1].ravel())
        mid = [] if mine[1] is None else list(mine[1].ravel())
        tot["scenes"] += 1
        tot["gt_markers"] += len(sc["ids"])
        tot["cv_det"] += len(rid)
        tot["exact_det"] += 0 if ex[1] is None else len(ex[1])
        tot["ccl_det"] += len(mid)
        tot["ccl_wrong_id"] += sum(1 for i in mid if i not in sc["ids"])
        tot["ccl_missed"] += sum(1 for i in rid if i not in mid)
        tot["ccl_extra"] += sum(1 for i in mid if i not in rid)
        rc = {int(i): c for i, c in zip(rid, ref[0])}
        for i, c in zip(mid, mine[0]):
            if int(i) in rc and not np.array_equal(rc[int(i)], c):
                tot["corner_mismatch"] += 1
        a = {frozenset(map(tuple, q)) for l in ours for q in l}
        b = {frozenset(q) for l in cc for q in l}
        tot["cv_cands"] += len(a)
        tot["ccl_cands"] += len(b)
        tot["cand_set_diff"] += len(a ^ b)
        tot["cand_common"] = tot.get("cand_common", 0) + len(a & b)
    os.makedirs(os.path.dirname(outp), exist_ok=True)
    json.dump(tot, open(outp, "w"), indent=1)
    print(json.dumps(tot))


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 200)
