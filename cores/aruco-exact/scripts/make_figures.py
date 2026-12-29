#!/usr/bin/env python3
"""docs/img/pipeline.png : original -> binary (k=13) -> contours -> RTL candidates + driver result
docs/img/cycles.png   : per-frame cycles of the RTL (G2 seed 0) vs contour points
"""
import glob, json, os, sys
import numpy as np
import cv2
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "golden"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tests"))
from aexact import scenes, athresh, contours                      # noqa: E402
from aexact.driver import DictInfo, detect_from_candidates          # noqa: E402
import sysvec                                                       # noqa: E402

os.makedirs("docs/img", exist_ok=True)
B = "build/sys/g2"


def rtl_frame(i):
    lst = [l.split() for l in open(os.path.join(B, "list.txt"))]
    meta = json.load(open(os.path.join(B, "meta.json")))
    W, H = int(lst[i][1]), int(lst[i][2])
    g = np.fromfile(os.path.join(B, lst[i][0]), np.uint8).reshape(H, W)
    beats = sysvec.parse_beats(os.path.join(B, "beats_0.txt"))[i]
    return g, beats, meta[i]


def pipeline_fig(i=3):
    g, beats, meta = rtl_frame(i)
    d = scenes.get_dict(meta["dict"])
    b = athresh.adaptive_threshold(g, 13, 7)
    cs = contours.find_contours_list(b)
    per = [[c["quad"] for c in beats["cands"] if c["win"] == w] for w in range(3)]
    corners, ids, rej = detect_from_candidates(g, per, DictInfo(d))
    ref = cv2.aruco.ArucoDetector(d, cv2.aruco.DetectorParameters()).detectMarkers(g)
    fig, ax = plt.subplots(1, 4, figsize=(16, 3.6))
    ax[0].imshow(g, cmap="gray"); ax[0].set_title("input (320x240)")
    ax[1].imshow(b, cmap="gray"); ax[1].set_title("adaptive threshold, k=13")
    cimg = np.zeros((*g.shape, 3), np.uint8)
    rng = np.random.default_rng(0)
    for c in cs:
        col = tuple(int(v) for v in rng.integers(60, 255, 3))
        cimg[c[:, 1], c[:, 0]] = col
    ax[2].imshow(cimg); ax[2].set_title("%d contours (border following)" % len(cs))
    ax[3].imshow(g, cmap="gray")
    for w, col in zip(range(3), ("#4aa3ff", "#ffb000", "#c060ff")):
        for q in per[w]:
            q = np.array(q + [q[0]])
            ax[3].plot(q[:, 0], q[:, 1], color=col, lw=0.8)
    for c, i_ in zip(corners, [] if ids is None else ids.ravel()):
        c = c.reshape(4, 2)
        ax[3].plot(*np.vstack([c, c[:1]]).T, color="#00e060", lw=2)
        ax[3].text(c[0, 0], c[0, 1] - 3, "id %d" % i_, color="#00ff70", fontsize=9, weight="bold")
    from aexact.driver import same_as_opencv
    same = same_as_opencv((corners, ids, rej), ref)[0]
    ax[3].set_title("RTL cands -> driver: %d IDs, %s" % (len(corners), "bit-identical to OpenCV" if same else "MISMATCH"))
    for a in ax:
        a.axis("off")
    plt.tight_layout()
    plt.savefig("docs/img/pipeline.png", dpi=110)
    print("docs/img/pipeline.png")


def cycles_fig():
    st = json.load(open(os.path.join(B, "stats_0.json")))
    fc = np.diff([st["sof_cycle"][0]] + st["footer_cycle"]) if st["footer_cycle"] else []
    per = np.array(st["footer_cycle"]) - np.array(st["sof_cycle"][:len(st["footer_cycle"])])
    fig, ax = plt.subplots(1, 2, figsize=(10, 3.4))
    ax[0].hist(per / 1e3, bins=30, color="#4a7bd0")
    ax[0].set_xlabel("latency SOF -> footer [kcycles]"); ax[0].set_ylabel("frames")
    ax[0].set_title("G2, 120 frames 320x240, no back-pressure")
    ax[1].plot(np.array(fc) / 1e3, ".", color="#d07a4a")
    ax[1].set_xlabel("frame"); ax[1].set_ylabel("footer-to-footer [kcycles]")
    ax[1].set_title("frame period (throughput)")
    plt.tight_layout()
    plt.savefig("docs/img/cycles.png", dpi=110)
    print("docs/img/cycles.png", "period median", np.median(fc), "max", np.max(fc))


if __name__ == "__main__":
    pipeline_fig()
    cycles_fig()
