#!/usr/bin/env python3
"""docs/img/ccl_boxes.png: RTL depth maps with the RTL obstacle boxes overlaid (CCL chain demo, stretch 5).

Both depth and boxes come from the photons -> boxes run of dtof_ccl_chain (tb/ccl/run_ccl.py, engine path:
<case>.s0.dep = depth words seen between the engine and the threshold, <case>.s0.txt = box records), which the
regression has checked bit-exact against the engine golden and golden/ccl_ref.py.
"""
import argparse
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt      # noqa: E402
import matplotlib.patches as mpa     # noqa: E402
import numpy as np                   # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CASES = [("h03_b0p5_n1000", "headline scene h03, 1000 shots, ambient 0.5"),
         ("e_n0010", "emerge: 10 shots (noisy)")]
W, H = 64, 48
CONF_TH, DEPTH_TH, MIN_AREA = 16, 6000, 4     # as in run_ccl.run_engine


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default=os.path.join(ROOT, "build", "ccl", "eng"))
    ap.add_argument("--out", default=os.path.join(ROOT, "docs", "img", "ccl_boxes.png"))
    a = ap.parse_args()
    info = []
    fig, axs = plt.subplots(2, len(CASES), figsize=(5.2 * len(CASES), 7.2))
    for j, (case, title) in enumerate(CASES):
        w = np.fromfile(os.path.join(a.run, case + ".s0.dep"), dtype="<u8").astype(np.int64)
        assert len(w) == W * H, (case, len(w))
        valid = ((w >> 31) & 1).reshape(H, W)
        conf = ((w >> 16) & 0xFF).reshape(H, W)
        depth = (w & 0xFFFF).reshape(H, W)
        mask = (valid == 1) & (conf >= CONF_TH) & (depth <= DEPTH_TH)
        recs = [ln.split() for ln in open(os.path.join(a.run, case + ".s0.txt")).read().splitlines() if ln]
        boxes, trl = [], None
        for h, _, _ in recs:
            v = int(h, 16)
            if v >> 63:
                trl = v
            else:
                boxes.append((v & 0xFFF, (v >> 12) & 0xFFF, (v >> 24) & 0xFFF, (v >> 36) & 0xFFF, (v >> 48) & 0x7FFF))
        info.append(dict(case=case, boxes=len(boxes), comps=(trl >> 16) & 0xFFFF, labels=trl & 0xFFFF))
        dm = np.ma.masked_where(valid == 0, depth / 1000.0)
        cm = plt.get_cmap("viridis").copy()
        cm.set_bad("#d0d0d0")
        ax = axs[0, j]
        im = ax.imshow(dm, cmap=cm, vmin=3.0, vmax=16.0, interpolation="nearest")
        ax.set_title(f"{title}\nRTL depth (grey = not valid) + RTL boxes", fontsize=9)
        fig.colorbar(im, ax=ax, fraction=0.035, label="depth (m)")
        ax2 = axs[1, j]
        ax2.imshow(mask, cmap="gray_r", vmin=0, vmax=1.6, interpolation="nearest")
        ax2.set_title(f"mask: valid, conf >= {CONF_TH}, depth <= {DEPTH_TH} mm; min area {MIN_AREA}\n"
                      f"{len(boxes)} boxes, {(trl >> 16) & 0xFFFF} components, {trl & 0xFFFF} labels", fontsize=9)
        for k, (xn, xx, yn, yx, c) in enumerate(boxes):
            for axx in (ax, ax2):
                axx.add_patch(mpa.Rectangle((xn - 0.5, yn - 0.5), xx - xn + 1, yx - yn + 1, fill=False,
                                            edgecolor="#e8384f", linewidth=1.6))
            ax2.text(xn, yn - 0.8, f"{c}", color="#e8384f", fontsize=7, va="bottom")
        for axx in (ax, ax2):
            axx.set_xticks([])
            axx.set_yticks([])
    fig.suptitle("CCL chain demo: photons -> dtof_top -> depth_threshold -> ccl_blob -> obstacle boxes (all RTL, "
                 "Verilator)", fontsize=10)
    fig.tight_layout()
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    fig.savefig(a.out, dpi=110)
    import json
    import time
    json.dump(dict(generated_unix=time.time(), figure=os.path.relpath(a.out, ROOT), cases=info),
              open(os.path.join(ROOT, "reports", "json", "ccl_fig.json"), "w"), indent=1)
    print("wrote", a.out)


if __name__ == "__main__":
    main()
