#!/usr/bin/env python3
"""Gate (c): C++ BFS oracle (tb/verilator/bfs_oracle.cpp via bfs_gate) == cv2.connectedComponentsWithStats.

1,000 seeded frames: sizes 1x1..128x128, mixed densities, golden/stimgen.py shapes, mask / threshold /
polarity / 3x3-opening front-ends and MIN_AREA filters. Multiset compare of
(xmin,ymin,w,h,area,sum_x,sum_y). Merges the result into reports/gates.json under "bfs_vs_opencv".
"""
import json
import os
import subprocess
import sys
import time

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tb", "verilator"))
from golden import ccl_model as M  # noqa: E402
from golden import stimgen as G  # noqa: E402
import vlio  # noqa: E402

N_FRAMES = 1000
SEED = 0xC0C


def gen_frames(n=N_FRAMES, seed=SEED):
    rng = np.random.default_rng(seed)
    names = list(G.SHAPES)
    frames = []
    for i in range(n):
        kind = rng.random()
        if i < 4:                       # explicit corner sizes
            h, w = [(1, 1), (1, 128), (128, 1), (128, 128)][i]
        elif kind < 0.3:
            h, w = int(rng.integers(1, 9)), int(rng.integers(1, 9))
        else:
            h, w = int(rng.integers(1, 129)), int(rng.integers(1, 129))
        src = rng.random()
        if src < 0.45 or min(h, w) < 16:
            m = (rng.random((h, w)) < rng.uniform(0.0, 1.0)).astype(np.uint8)
            shape = "density"
        else:
            shape = names[int(rng.integers(len(names)))]
            m = G.shape(shape, h, w, int(rng.integers(1 << 30)))
        fe = rng.random()
        fr = {"thresh": 127, "polarity": 0, "mask_mode": 1, "morph_en": 0, "min_area": 0, "shape": shape}
        if fe < 0.6:   # mask mode with random upper bits (bypass must look at bit 0 only)
            fr["img"] = (m | (rng.integers(0, 128, (h, w)) * 2)).astype(np.uint8)
        else:          # gray + threshold / polarity
            fr["mask_mode"] = 0
            fr["thresh"] = int(rng.integers(0, 256))
            fr["polarity"] = int(rng.integers(2))
            fr["img"] = rng.integers(0, 256, (h, w)).astype(np.uint8)
            if rng.random() < 0.5 and fr["thresh"] < 255 and fr["thresh"] > 0:
                # paint the shape through the threshold so structure survives binarize
                hi = rng.integers(fr["thresh"] + 1, 256, (h, w))
                lo = rng.integers(0, fr["thresh"] + 1, (h, w))
                want_gt = m.astype(bool) ^ bool(fr["polarity"])
                fr["img"] = np.where(want_gt, hi, lo).astype(np.uint8)
        if rng.random() < 0.15:
            fr["morph_en"] = 1
        if rng.random() < 0.3:
            fr["min_area"] = int(rng.integers(1, 21))
        frames.append(fr)
    return frames


def opencv_ref(fr):
    m = M.binarize(fr["img"], fr["thresh"], fr["polarity"], fr["mask_mode"])
    if fr["morph_en"]:
        m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    return M.opencv_blobs(m, fr["min_area"])


def main():
    build = os.path.join(ROOT, "build")
    os.makedirs(build, exist_ok=True)
    exe = os.path.join(build, "bfs_gate")
    subprocess.check_call(["make", "-s", "-C", os.path.join(ROOT, "tb", "verilator"), "bfs_gate"])
    frames = gen_frames()
    fin, fout = os.path.join(build, "gate_bfs_frames.bin"), os.path.join(build, "gate_bfs_out.bin")
    vlio.write_frames(fin, frames)
    t0 = time.time()
    subprocess.check_call([exe, fin, fout])
    t_bfs = time.time() - t0
    res = vlio.read_bfs(fout)
    assert len(res) == len(frames), (len(res), len(frames))
    mism = blobs = morph = gray = minarea = 0
    for i, (fr, got) in enumerate(zip(frames, res)):
        ref = opencv_ref(fr)
        blobs += len(ref)
        morph += fr["morph_en"]
        gray += fr["mask_mode"] == 0
        minarea += fr["min_area"] > 0
        if not M.multiset_equal(got, ref):
            mism += 1
            if mism <= 5:
                h, w = fr["img"].shape
                print(f"MISMATCH frame {i} {fr['shape']} {h}x{w}: bfs-only "
                      f"{sorted(set(got) - set(ref))[:5]} opencv-only {sorted(set(ref) - set(got))[:5]}")
    out = {"frames": len(frames), "blobs": blobs, "mismatches": mism, "morph_frames": morph,
           "gray_threshold_frames": gray, "min_area_frames": minarea, "seed": SEED,
           "max_size": [128, 128], "bfs_seconds": round(t_bfs, 3)}
    path = os.path.join(ROOT, "reports", "gates.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    old = json.load(open(path)) if os.path.exists(path) else {}
    old["bfs_vs_opencv"] = out
    with open(path, "w") as f:
        json.dump(old, f, indent=2)
    print(json.dumps({"bfs_vs_opencv": out}, indent=2))
    return 0 if mism == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
