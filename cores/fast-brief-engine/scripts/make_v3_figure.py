#!/usr/bin/env python3
"""docs/img/v3_matches.png: one fbe_top_v3 end-to-end frame pair (crossCheck mode) with the RTL's match records
drawn as lines (green = correct under the known homography, eps 3 px at level 0; red = wrong).
Input: build/reports/v3_e2e_pair.npz written by tb/sys_v3/regress_v3.py e2e."""
import json
import math
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "model"))
import bfm_golden as G  # noqa: E402


def main():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.collections import LineCollection
    src = os.path.join(ROOT, "build", "reports", "v3_e2e_pair.npz")
    z = np.load(src, allow_pickle=False)
    meta = json.loads(str(z["meta"]))
    it, iq = z["img_train"], z["img_query"]
    kt, kq = z["kt"], z["kq"]
    Hpair = z["H1"] @ np.linalg.inv(z["H0"])
    h, w = it.shape
    gap = 12
    canvas = np.full((h, 2 * w + gap), 255, np.uint8)
    canvas[:, :w] = it
    canvas[:, w + gap:] = iq
    good, bad = [], []
    for b in z["recs"]:
        d = G.decode_rec(int(b))
        lt, xt, yt = kt[d["j1"]]
        lq, xq, yq = kq[d["i"]]
        pt = (xt * 2.0 ** lt, yt * 2.0 ** lt)
        pq = (xq * 2.0 ** lq, yq * 2.0 ** lq)
        p = Hpair @ np.array([pt[0], pt[1], 1.0])
        ok = math.hypot(p[0] / p[2] - pq[0], p[1] / p[2] - pq[1]) < 3.0
        (good if ok else bad).append([pt, (pq[0] + w + gap, pq[1])])
    fig, ax = plt.subplots(figsize=(2 * w / 80, h / 80 + 0.6), dpi=110)
    ax.imshow(canvas, cmap="gray", vmin=0, vmax=255, interpolation="nearest")
    ax.add_collection(LineCollection(good, colors="#1a9850", linewidths=0.6, alpha=0.6))
    ax.add_collection(LineCollection(bad, colors="#d73027", linewidths=0.9, alpha=0.95))
    for seg, c in ((good, "#1a9850"), (bad, "#d73027")):
        if seg:
            a = np.array(seg)
            ax.scatter(a[:, :, 0].ravel(), a[:, :, 1].ravel(), s=3, c=c, linewidths=0)
    n = len(good) + len(bad)
    ax.set_title(f"fbe_top_v3 RTL, crossCheck: frame {meta['i'] - 1} (train) -> frame {meta['i']} (query), "
                 f"{meta['base']} / {meta['kind']} sequence; {len(good)}/{n} correct (green, < 3 px), "
                 f"{len(bad)} wrong (red)", fontsize=8)
    ax.set_axis_off()
    os.makedirs(os.path.join(ROOT, "docs", "img"), exist_ok=True)
    out = os.path.join(ROOT, "docs", "img", "v3_matches.png")
    fig.savefig(out, bbox_inches="tight", pad_inches=0.05)
    print(f"wrote {out}: {n} matches, {len(good)} correct")


if __name__ == "__main__":
    main()
