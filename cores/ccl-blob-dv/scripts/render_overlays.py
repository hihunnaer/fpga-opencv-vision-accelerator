"""Blob overlays produced by the RTL (Verilator product build) on binarized scikit-image images and a synthetic
PCB-defect mask: green = RTL bbox + centroid (sum/area), and a check that every box equals OpenCV's.
Output: docs/img/overlay_<name>.png and docs/img/overlays.png (grid)."""
import os
import subprocess
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tb", "verilator"))
from golden import ccl_model as M, stimgen as G  # noqa: E402
import vlio  # noqa: E402
from scripts.volume import skimage_frames  # noqa: E402

HARNESS = os.path.join(ROOT, "build", "vl_product_sva", "harness")


def main():
    frs = [f for f in skimage_frames() if f["tag"].endswith("minarea20")]
    frs.append(dict(img=G.pcb_defect_mask(240, 320, 7), mask_mode=1, min_area=0, tag="pcb:defects"))
    fin = os.path.join(ROOT, "build", "overlay_in.bin"); fout = os.path.join(ROOT, "build", "overlay_out.bin")
    vlio.write_frames(fin, frs)
    subprocess.check_call([HARNESS, "--file", fin, "--out", fout, "--seed", "3", "--gap", "0.2", "--bp", "0.3", "--quiet"])
    res = vlio.read_results(fout)
    os.makedirs(os.path.join(ROOT, "docs", "img"), exist_ok=True)
    fig, axs = plt.subplots(2, 4, figsize=(16, 8.5))
    for ax, fr, r in zip(axs.ravel(), frs, res):
        img = fr["img"]
        mask = M.binarize(img, fr.get("thresh", 127), fr.get("polarity", 0), fr.get("mask_mode", 0))
        if fr.get("morph_en"):
            mask = M.morph_open3(mask)
        cv = M.opencv_blobs(mask, fr.get("min_area", 0))
        same = M.multiset_equal(r["blobs"], cv)
        ax.imshow(img if not fr.get("mask_mode") else mask * 255, cmap="gray")
        for (x, y, w, h, a, sx, sy) in r["blobs"]:
            ax.add_patch(plt.Rectangle((x - 0.5, y - 0.5), w, h, fill=False, ec="lime", lw=0.8))
            ax.plot(sx / a, sy / a, "r+", ms=3)
        ax.set_title(f"{fr['tag']}: {len(r['blobs'])} blobs (RTL)\n== OpenCV: {same}", fontsize=9)
        ax.set_xticks([]); ax.set_yticks([])
    for ax in axs.ravel()[len(frs):]:
        ax.axis("off")
    fig.tight_layout()
    fig.savefig(os.path.join(ROOT, "docs", "img", "overlays.png"), dpi=110)
    print("overlays written;", [len(r["blobs"]) for r in res])


if __name__ == "__main__":
    main()
