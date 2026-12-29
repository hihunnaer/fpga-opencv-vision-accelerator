"""Directed frames for the run labeller that random / volume frames do not produce: a find of >= 4 hops (the
saturating f_dep counter of cca_rle_core), built as a staircase of U-shaped components that are merged in the
order 5->4, 4->3, 3->2, 2->1 inside one row after a run still carrying label 5 was written, so that the next row's
find on that run walks 5->4->3->2->1. The model (golden/rle_model.py) must report the required find depth, and the
RTL result must equal the model (exact order, labels_used, overflow, STALL_CYCLES) and OpenCV.

Usage: rle_directed.py HARNESS [extra harness args, e.g. --cov-file x.dat]; exit 1 on any mismatch."""
import os
import subprocess
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tb", "verilator"))
from golden import rle_model as M  # noqa: E402
import vlio_rle  # noqa: E402


def staircase(n, leg_gap=2, pad_right=0, probes=1):
    """n U-shaped components; component k (label k) starts at row k-1. Component n has `probes` extra legs on the
    left; row n+1 copies each probe leg as a separate run (still label n) before the bridges to the right merge
    n->n-1->...->1; row n+2 has one run under each probe: the first find walks n-1 hops (and compresses
    MT[n] = 1), the following ones walk 1 hop (path compression and the saturating hop counter are observable
    in STALL_CYCLES). Returns (mask, expected maximum find depth n-1)."""
    legs = probes + 2 * n - 2
    W = (legs - 1) * leg_gap + 1 + pad_right
    R = n                               # row where all legs are present
    H = R + 3
    m = np.zeros((H, W), np.uint8)
    xs = [i * leg_gap for i in range(legs)]
    groups = {n: xs[0:probes + 1]}
    i = probes + 1
    for k in range(n - 1, 0, -1):
        groups[k] = xs[i:i + 2] if k > 1 else xs[i:i + 1]
        i += 2
    for k, mine in groups.items():
        top = k - 1
        m[top, mine[0]:mine[-1] + 1] = 1
        for x in mine:
            m[top:R + 1, x] = 1
    for x in xs[:probes]:
        m[R + 1, x] = 1                 # probe runs (label n), left of every bridge
    for j in range(probes, legs - 1, 2):
        m[R + 1, xs[j]:xs[j + 1] + 1] = 1
    for x in xs[:probes]:
        m[R + 2, x] = 1
    return m, n - 1


def frames():
    out = []
    for n, gap, pad, pr in ((5, 2, 0, 1), (5, 2, 1, 3), (6, 2, 0, 2), (7, 2, 0, 2), (8, 3, 1, 2), (12, 2, 5, 4)):
        m, d = staircase(n, gap, pad, pr)
        out.append((f"staircase_n{n}_g{gap}_p{pad}_probes{pr}", m, d))
    return out


def main():
    harness = sys.argv[1]
    extra = sys.argv[2:]
    od = os.path.join(ROOT, "build", "rle_directed")
    os.makedirs(od, exist_ok=True)
    fr = frames()
    bad = 0
    recs = []
    for tag, m, d in fr:
        r = M.rle_label(m)
        if r["max_find_depth"] < min(d, 4):
            print(f"{tag}: model find depth {r['max_find_depth']} < {min(d, 4)} (directed frame does not do its job)")
            bad += 1
        recs.append(dict(img=m, mask_mode=1, min_area=0, tag=tag))
    fin = os.path.join(od, "in.bin")
    fout = os.path.join(od, "out.bin")
    open(fout, "wb").close()
    vlio_rle.write_frames(fin, recs)
    p = subprocess.run([harness, "--file", fin, "--out", fout, "--seed", "7", "--gap", "0.2", "--bp", "0.3",
                        "--quiet"] + extra, capture_output=True, text=True, timeout=3000)
    if p.returncode != 0:
        print("harness rc", p.returncode, p.stdout[-800:], p.stderr[-800:])
        bad += 1
    res = vlio_rle.read_results_rle(fout)
    byidx = {}
    for x in res:
        byidx.setdefault(x["idx"], []).append(x)
    for i, (tag, m, d) in enumerate(fr):
        r = M.rle_label(m)
        rr = byidx.get(i, [])
        if len(rr) != 1:
            print(f"{tag}: {len(rr)} markers")
            bad += 1
            continue
        x = rr[0]
        got = [tuple(b) for b in x["blobs"]]
        ok = (got == [tuple(b) for b in r["blobs"]] and x["labels_used"] == r["labels_used"]
              and x["overflow"] == int(r["overflow"]) and x["reg_stall_cycles"] == r["stall_cycles"]
              and M.multiset_equal(got, M.opencv_blobs(m, 0)))
        print(f"{tag}: {m.shape[1]}x{m.shape[0]}, model find depth {r['max_find_depth']}, labels {r['labels_used']}, "
              f"blobs {len(got)}: {'OK' if ok else 'MISMATCH'}")
        bad += int(not ok)
    if set(byidx) - set(range(len(fr))):
        print("extra markers")
        bad += 1
    print("RLE_DIRECTED", "PASS" if bad == 0 else "FAIL", f"frames={len(fr)} bad={bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
