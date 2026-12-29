"""Pre-RTL gates:
  (a) streaming model == cv2.connectedComponentsWithStats on 300 images (multiset of area,bbox,sum_x,sum_y)
  (c) BFS oracle (C++, via tb/verilator/bfs_check) == OpenCV on 1000 random frames  [run by gate_bfs.py]
  morph: morph_open3 == cv2.morphologyEx(MORPH_OPEN, ones(3,3)) on 500 random masks
Writes reports/gates.json.
"""
import json
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from golden import ccl_model as M  # noqa: E402
from golden import stimgen as G  # noqa: E402


def gate_model(n=300):
    names = list(G.SHAPES)
    blobs = mism = 0
    stats = {"max_chain": 0, "max_find_depth": 0, "unions": 0}
    for i in range(n):
        name = names[i % len(names)]
        rng = np.random.default_rng(1000 + i)
        h, w = int(rng.integers(1, 97)), int(rng.integers(1, 129))
        if i % 10 == 0:
            h, w = int(rng.integers(100, 241)), int(rng.integers(100, 321))
        m = G.shape(name, h, w, 1000 + i)
        r = M.ccl_stream(m, max_labels=1 << 20)
        ref = M.opencv_blobs(m)
        blobs += len(ref)
        stats["max_chain"] = max(stats["max_chain"], r["max_chain"])
        stats["unions"] += r["unions"]
        stats["max_find_depth"] = max(stats["max_find_depth"], r["max_find_depth"])
        if not M.multiset_equal(r["blobs"], ref):
            mism += 1
            print("MISMATCH", i, name, h, w)
    return {"images": n, "blobs": blobs, "mismatching_images": mism, **stats}


def gate_morph(n=500):
    mism = 0
    k = np.ones((3, 3), np.uint8)
    for i in range(n):
        rng = np.random.default_rng(5000 + i)
        h, w = int(rng.integers(1, 40)), int(rng.integers(1, 40))
        m = (rng.random((h, w)) < rng.uniform(0.2, 0.95)).astype(np.uint8)
        ref = cv2.morphologyEx(m, cv2.MORPH_OPEN, k)
        if not np.array_equal(M.morph_open3(m), ref):
            mism += 1
            print("MORPH MISMATCH", i, h, w)
    return {"masks": n, "mismatches": mism}


if __name__ == "__main__":
    out = {"model_vs_opencv": gate_model(), "morph_vs_opencv": gate_morph()}
    os.makedirs("reports", exist_ok=True)
    path = "reports/gates.json"
    old = json.load(open(path)) if os.path.exists(path) else {}
    old.update(out)
    json.dump(old, open(path, "w"), indent=2)
    print(json.dumps(out, indent=2))
    ok = out["model_vs_opencv"]["mismatching_images"] == 0 and out["morph_vs_opencv"]["mismatches"] == 0
    sys.exit(0 if ok else 1)
