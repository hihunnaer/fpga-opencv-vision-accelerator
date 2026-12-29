#!/usr/bin/env python3
"""Feature-tracking GIF: this engine's keypoints + frame-to-frame matches on a synthetic
camera-motion sequence with exact ground-truth homographies.

* base image: scikit-image `astronaut` (grayscale 512x512), no downloads
* 24 frames, 320x240: a virtual camera pans, zooms (1.0 -> 1.15), rolls a little
  (+-3 deg: the BRIEF descriptor is not rotation-invariant, see quality.md) and tilts slightly
* features: FAST-9 t=20 + NMS + BRIEF-256 PATCH=25 (RTL simulation if available, else golden)
* matches frame t-1 -> t: BFMatcher Hamming knn k=2 + ratio 0.8; a match is green if the
  matched keypoint is within 3 px of the ground-truth projection, red otherwise.
Outputs docs/img/tracking.gif and docs/img/tracking_frame.png (+ build/reports/tracking.json).
"""
import argparse
import json
import os
import sys

import cv2
import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "model"))
from features import get_features_batch, resolve_source  # noqa: E402
from datasets import _to_gray  # noqa: E402

FW, FH = 320, 240
NFR = 24
EPS = 3.0
GREEN = (60, 200, 90)
RED = (235, 60, 50)
KPC = (255, 210, 0)


def camera_h(i, n):
    """Homography base -> frame i (smooth path)."""
    s = i / (n - 1)
    cx = 250 + 70 * np.sin(2 * np.pi * s * 0.9) * 0.8 + 40 * s
    cy = 230 + 50 * np.sin(2 * np.pi * s * 0.6)
    zoom = 1.0 + 0.15 * s
    ang = np.deg2rad(3.0 * np.sin(2 * np.pi * s))
    px, py = 1.5e-4 * np.sin(np.pi * s), 1.0e-4 * np.cos(np.pi * s)
    T1 = np.array([[1, 0, -cx], [0, 1, -cy], [0, 0, 1]], float)
    R = np.array([[zoom * np.cos(ang), -zoom * np.sin(ang), 0],
                  [zoom * np.sin(ang), zoom * np.cos(ang), 0], [0, 0, 1]], float)
    P = np.array([[1, 0, 0], [0, 1, 0], [px, py, 1]], float)
    T2 = np.array([[1, 0, FW / 2], [0, 1, FH / 2], [0, 0, 1]], float)
    return T2 @ P @ R @ T1


def project(H, pts):
    p = np.c_[pts, np.ones(len(pts))] @ H.T
    return p[:, :2] / p[:, 2:3]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default="auto", choices=["auto", "golden", "rtl"])
    ap.add_argument("--scale", type=int, default=2, help="display upscaling of the GIF")
    ap.add_argument("--outdir", default=os.path.join(ROOT, "docs", "img"))
    a = ap.parse_args()
    src = resolve_source(a.source)
    import skimage.data as sd
    base = _to_gray(sd.astronaut())
    Hs = [camera_h(i, NFR) for i in range(NFR)]
    frames = [cv2.warpPerspective(base, H, (FW, FH), flags=cv2.INTER_LINEAR,
                                  borderMode=cv2.BORDER_REFLECT) for H in Hs]
    feats = get_features_batch(frames, 20, True, 25, src)

    bf = cv2.BFMatcher(cv2.NORM_HAMMING)
    S = a.scale
    out_frames, stats = [], []
    best_png = None
    for i in range(NFR):
        kps, desc, valid = feats[i]
        img = cv2.cvtColor(cv2.resize(frames[i], (FW * S, FH * S), interpolation=cv2.INTER_NEAREST),
                           cv2.COLOR_GRAY2RGB)
        img = (img.astype(np.float32) * 0.75).astype(np.uint8)       # dim to make overlays pop
        nm = nok = 0
        if i > 0:
            pk, pd, pv = feats[i - 1]
            q_idx, t_idx = np.nonzero(pv)[0], np.nonzero(valid)[0]
            if len(q_idx) >= 2 and len(t_idx) >= 2:
                km = bf.knnMatch(pd[q_idx], desc[t_idx], k=2)
                Hrel = Hs[i] @ np.linalg.inv(Hs[i - 1])
                for m in km:
                    if len(m) < 2 or not m[0].distance < 0.8 * m[1].distance:
                        continue
                    p0 = pk[q_idx[m[0].queryIdx], :2].astype(float)
                    p1 = kps[t_idx[m[0].trainIdx], :2].astype(float)
                    gt = project(Hrel, p0[None])[0]
                    ok = np.hypot(*(gt - p1)) <= EPS
                    nm += 1
                    nok += int(ok)
                    c = GREEN if ok else RED
                    a0 = tuple(int(v * S + S // 2) for v in p0)
                    a1 = tuple(int(v * S + S // 2) for v in p1)
                    cv2.line(img, a0, a1, c, 1 if ok else 2, cv2.LINE_AA)
        for x, y, _ in kps:
            cv2.circle(img, (int(x * S + S // 2), int(y * S + S // 2)), S, KPC, -1)
        prec = nok / nm if nm else float("nan")
        txt = [f"frame {i:2d}/{NFR - 1}   kp {len(kps)}",
               f"matches {nm}   correct {nok}" + (f"   precision {prec:.2f}" if nm else ""),
               f"FAST-9 t=20 + NMS + BRIEF-256 P25 ({src})"]
        bh = 18 * S // 2 * len(txt) + 8
        cv2.rectangle(img, (0, 0), (FW * S, bh), (0, 0, 0), -1)
        for k, t in enumerate(txt):
            cv2.putText(img, t, (6, 16 + k * 9 * S), cv2.FONT_HERSHEY_SIMPLEX, 0.25 * S,
                        (255, 255, 255), 1, cv2.LINE_AA)
        out_frames.append(Image.fromarray(img))
        stats.append({"frame": i, "kp": int(len(kps)), "desc_valid": int(valid.sum()),
                      "matches": nm, "correct": nok,
                      "precision": None if not nm else round(prec, 4)})
        if i == NFR // 2:
            best_png = img
    os.makedirs(a.outdir, exist_ok=True)
    gif = os.path.join(a.outdir, "tracking.gif")
    pal = [f.convert("P", palette=Image.ADAPTIVE, colors=64) for f in out_frames]
    pal[0].save(gif, save_all=True, append_images=pal[1:], duration=150, loop=0, optimize=True)
    Image.fromarray(best_png).save(os.path.join(a.outdir, "tracking_frame.png"), optimize=True)
    tm = sum(s["matches"] for s in stats)
    tc = sum(s["correct"] for s in stats)
    summ = {"feature_source": src, "frames": NFR, "size": [FW, FH], "base_image": "skimage astronaut",
            "total_matches": tm, "total_correct": tc, "precision": tc / max(tm, 1),
            "gif_bytes": os.path.getsize(gif), "per_frame": stats}
    os.makedirs(os.path.join(ROOT, "build", "reports"), exist_ok=True)
    json.dump(summ, open(os.path.join(ROOT, "build", "reports", "tracking.json"), "w"), indent=1)
    print(f"[gif] {gif}: {summ['gif_bytes'] / 1e6:.2f} MB, matches {tm}, correct {tc}, "
          f"precision {summ['precision']:.3f}, source {src}")


if __name__ == "__main__":
    main()
