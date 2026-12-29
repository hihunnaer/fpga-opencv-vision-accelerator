#!/usr/bin/env python3
"""Demo GIF from RTL output.

  make_demo.py gen OUTDIR          -> moving-marker sequence (sysvec list.txt / meta.json format)
  make_demo.py render OUTDIR BEATS GIF
      BEATS = m_axis_cand beats written by the Verilator system model for OUTDIR.
      Each GIF frame: input | adaptive threshold (k=13) | RTL candidate quads | driver result,
      with a check mark only if RTL+driver == cv2.aruco detectMarkers for that frame.
"""
import json, math, os, sys
import numpy as np
import cv2
from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "golden"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tests"))
from aexact import scenes, athresh, fp64                                   # noqa: E402
from aexact.driver import DictInfo, detect_from_candidates, same_as_opencv  # noqa: E402
import sysvec                                                               # noqa: E402

W, H, N = 320, 240, 24
DICT = "4x4_50"


def marker_img(d, mid, px=120):
    m = cv2.aruco.generateImageMarker(d, mid, px, borderBits=1)
    pad = px // 6
    return cv2.copyMakeBorder(m, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=255)


def frame(t, d, bg):
    g = bg.copy()
    specs = [  # (id, cx, cy, size, angle, tilt) as functions of t in [0, 1)
        (7, 70 + 180 * t, 80, 70, 360 * t, 0.10),
        (23, 230, 150 - 60 * math.sin(2 * math.pi * t), 60 + 25 * math.sin(2 * math.pi * t), -90 * t, 0.25),
        (42, 90 + 40 * math.cos(2 * math.pi * t), 175, 50, 30, 0.35 * math.sin(2 * math.pi * t)),
    ]
    for mid, cx, cy, s, ang, tilt in specs:
        src = marker_img(d, mid)
        h, w = src.shape
        a = math.radians(ang)
        pts = []
        for k, (ux, uy) in enumerate(((-1, -1), (1, -1), (1, 1), (-1, 1))):
            sx = s / 2 * (1 + tilt * uy) * ux
            sy = s / 2 * uy
            pts.append((cx + sx * math.cos(a) - sy * math.sin(a), cy + sx * math.sin(a) + sy * math.cos(a)))
        M = cv2.getPerspectiveTransform(np.float32([[0, 0], [w, 0], [w, h], [0, h]]), np.float32(pts))
        warped = cv2.warpPerspective(src, M, (W, H), flags=cv2.INTER_LINEAR, borderValue=0)
        mask = cv2.warpPerspective(np.full_like(src, 255), M, (W, H), flags=cv2.INTER_LINEAR, borderValue=0)
        al = mask.astype(np.float32) / 255
        g = (g * (1 - al) + (warped * 0.75 + 30) * al).astype(np.uint8)
    rng = np.random.default_rng(int(t * 1000))
    return np.clip(g.astype(np.int16) + rng.normal(0, 2, g.shape), 0, 255).astype(np.uint8)


def gen(out):
    os.makedirs(out, exist_ok=True)
    d = scenes.get_dict(DICT)
    yy, xx = np.mgrid[0:H, 0:W]
    bg = (90 + 60 * xx / W + 25 * np.sin(yy / 23.0)).astype(np.uint8)
    lines, meta = [], []
    for i in range(N):
        g = frame(i / N, d, bg)
        c = sysvec.cfg_of(g, {})
        raw = "f%04d.raw" % i
        g.tofile(os.path.join(out, raw))
        lines.append("%s %d %d %d %d %d %d %d %d %016x %016x %d %d" % (
            raw, W, H, c.windows[0], c.windows[1], c.windows[2], math.floor(c.C), c.min_pix, c.max_pix,
            fp64.f2b(c.accuracy_rate), fp64.f2b(c.min_corner_rate), c.min_dist_border, c.win_en))
        meta.append(dict(over={}, kind="demo", dict=DICT))
    open(os.path.join(out, "list.txt"), "w").write("\n".join(lines) + "\n")
    json.dump(meta, open(os.path.join(out, "meta.json"), "w"))
    print("wrote", N, "frames to", out)


def label(img, txt, col=(255, 255, 255)):
    cv2.rectangle(img, (0, 0), (W, 16), (0, 0, 0), -1)
    cv2.putText(img, txt, (4, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.4, col, 1, cv2.LINE_AA)
    return img


def render(out, beats_path, gif):
    lst = [l.split() for l in open(os.path.join(out, "list.txt")) if l.strip()]
    got = sysvec.parse_beats(beats_path)
    d = scenes.get_dict(DICT)
    frames, n_same = [], 0
    for i, l in enumerate(lst):
        g = np.fromfile(os.path.join(out, l[0]), np.uint8).reshape(H, W)
        per = [[c["quad"] for c in got[i]["cands"] if c["win"] == w] for w in range(3)]
        mine = detect_from_candidates(g, per, DictInfo(d))
        ref = cv2.aruco.ArucoDetector(d, cv2.aruco.DetectorParameters()).detectMarkers(g)
        same = same_as_opencv(mine, ref)[0]
        n_same += same
        p0 = label(cv2.cvtColor(g, cv2.COLOR_GRAY2BGR), "input 320x240")
        b = athresh.adaptive_threshold(g, 13, 7)
        p1 = label(cv2.cvtColor(b, cv2.COLOR_GRAY2BGR), "adaptive threshold k=13")
        p2 = cv2.cvtColor(g // 3, cv2.COLOR_GRAY2BGR)
        for w, col in zip(range(3), ((255, 163, 74), (0, 176, 255), (255, 96, 192))):
            for q in per[w]:
                cv2.polylines(p2, [np.int32(q)], True, col, 1, cv2.LINE_AA)
        label(p2, "RTL candidates: %d (k=3/13/23)" % sum(len(p) for p in per))
        p3 = cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)
        corners, ids, _ = mine
        for c, mid in zip(corners, [] if ids is None else ids.ravel()):
            c = c.reshape(4, 2)
            cv2.polylines(p3, [np.int32(np.round(c))], True, (0, 224, 96), 2, cv2.LINE_AA)
            cv2.putText(p3, "id %d" % mid, (int(c[0, 0]), int(c[0, 1]) - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.45,
                        (0, 255, 112), 1, cv2.LINE_AA)
        label(p3, "driver: %d IDs, %s" % (len(corners), "== OpenCV (bit-exact)" if same else "MISMATCH"),
              (112, 255, 112) if same else (0, 0, 255))
        tile = np.vstack([np.hstack([p0, p1]), np.hstack([p2, p3])])
        frames.append(Image.fromarray(cv2.cvtColor(tile, cv2.COLOR_BGR2RGB)).quantize(64, dither=Image.Dither.NONE))
    frames[0].save(gif, save_all=True, append_images=frames[1:], duration=160, loop=0, optimize=True)
    print("wrote", gif, "frames", len(frames), "identical to OpenCV", n_same)
    frames[len(frames) // 3].save(os.path.splitext(gif)[0] + "_still.png")
    return n_same == len(frames)


if __name__ == "__main__":
    if sys.argv[1] == "gen":
        gen(sys.argv[2])
    else:
        sys.exit(0 if render(sys.argv[2], sys.argv[3], sys.argv[4]) else 1)
