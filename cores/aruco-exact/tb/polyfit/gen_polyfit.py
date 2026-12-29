#!/usr/bin/env python3
"""Stimulus + expected-result generator for the ae_polyfit Verilator test.

Contours come from the golden tracer (golden/aexact/contours.py trace_all) run on
golden adaptive-threshold images (golden/aexact/athresh.py) of
  * blurred random noise,
  * synthetic marker-like scenes (random perspective quads, nested, blurred, noisy),
  * a few large squares (contours longer than MAX_PTS, max_pix raised),
plus hand-made tiny contours (1..3 points) and degenerate ones.
Expected results: golden/aexact/approx.py quad_from_contour(c, qp, early_exit=True).

Output file (text):
  F w h min_pix max_pix acc_hex corner_hex border ncontours
  C n reason x0 y0 x1 y1 x2 y2 x3 y3 near_border      (reason 0 ok 1 size 2 poly 3 corner)
  P x y x y ...                                      (n points)
The harness converts reason to 4 (overflow) when n > MAX_PTS and the size test passed.
usage: gen_polyfit.py OUT [MIN_CONTOURS] [SEED]
"""
import os
import sys
import numpy as np
import cv2

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "golden"))
from aexact import approx, athresh, contours, fp64  # noqa: E402

REASON = {"ok": 0, "size": 1, "poly": 2, "corner": 3}


class QP:
    def __init__(self, W, H, min_pix, max_pix, acc, corner):
        self.W, self.H, self.min_pix, self.max_pix = W, H, min_pix, max_pix
        self.acc, self.corner = acc, corner


def near_border(q, W, H, d):
    return int(any(x < d or y < d or x > W - 1 - d or y > H - 1 - d for x, y in q))


def noise_img(rng, W, H):
    img = rng.integers(0, 256, (H, W)).astype(np.uint8)
    s = rng.choice([0.0, 0.8, 1.5, 3.0, 6.0])
    if s > 0:
        img = cv2.GaussianBlur(img, (0, 0), s)
    return img


def quad_scene(rng, W, H):
    bg = int(rng.integers(150, 256))
    img = np.full((H, W), bg, np.uint8)
    nq = int(rng.integers(3, 25))
    for _ in range(nq):
        s = float(rng.uniform(6, min(W, H) * 0.45))
        cx = float(rng.uniform(-0.1 * W, 1.1 * W))
        cy = float(rng.uniform(-0.1 * H, 1.1 * H))
        a = float(rng.uniform(0, np.pi))
        pts = []
        for k in range(4):
            r = s * float(rng.uniform(0.55, 1.0)) if rng.random() < 0.6 else s
            ang = a + k * np.pi / 2 + float(rng.normal(0, 0.15))
            pts.append((cx + r * np.cos(ang), cy + r * np.sin(ang)))
        pts = np.array(pts)
        col = int(rng.integers(0, 90))
        cv2.fillPoly(img, [np.round(pts * 16).astype(np.int32)], col, cv2.LINE_AA, 4)
        if rng.random() < 0.7:     # inner bits (marker-like)
            c = pts.mean(0)
            for _ in range(int(rng.integers(1, 5))):
                f = float(rng.uniform(0.15, 0.6))
                off = (pts - c) * f + c + rng.normal(0, s * 0.1, 2)
                cv2.fillPoly(img, [np.round(off * 16).astype(np.int32)], 255 - col, cv2.LINE_AA, 4)
    if rng.random() < 0.5:
        img = cv2.GaussianBlur(img, (0, 0), float(rng.uniform(0.5, 2.0)))
    nz = rng.normal(0, float(rng.uniform(0, 12)), img.shape)
    return np.clip(img + nz, 0, 255).astype(np.uint8)


def marker_grid(rng, W, H):
    """Non-overlapping perspective-distorted marker-like quads (black border, white
    inner cells) on a light background: many clean 4-point accepts of all sizes."""
    img = np.full((H, W), int(rng.integers(170, 256)), np.uint8)
    cell = int(rng.integers(30, max(31, min(W, H) // 2)))
    for gy in range(0, H - cell + 1, cell):
        for gx in range(0, W - cell + 1, cell):
            if rng.random() < 0.15:
                continue
            c = np.array([gx + cell / 2, gy + cell / 2])
            s = cell * float(rng.uniform(0.25, 0.45))
            a = float(rng.uniform(0, np.pi / 2))
            pts = np.array([[np.cos(a + k * np.pi / 2), np.sin(a + k * np.pi / 2)] for k in range(4)]) * s
            pts = pts * rng.uniform(0.7, 1.0, (4, 1)) + c          # perspective-ish
            cv2.fillPoly(img, [np.round(pts * 16).astype(np.int32)], int(rng.integers(0, 60)), cv2.LINE_AA, 4)
            for _ in range(int(rng.integers(0, 4))):
                f = float(rng.uniform(0.2, 0.55))
                o = (pts - c) * f + c + rng.normal(0, s * 0.15, 2)
                cv2.fillPoly(img, [np.round(o * 16).astype(np.int32)], 255, cv2.LINE_AA, 4)
    if rng.random() < 0.5:
        img = cv2.GaussianBlur(img, (0, 0), float(rng.uniform(0.4, 1.2)))
    nz = rng.normal(0, float(rng.uniform(0, 6)), img.shape)
    return np.clip(img + nz, 0, 255).astype(np.uint8)


def big_square(rng, W, H, side):
    img = np.full((H, W), 255, np.uint8)
    x0 = int(rng.integers(2, W - side - 2))
    y0 = int(rng.integers(2, H - side - 2))
    img[y0:y0 + side, x0:x0 + side] = 0
    if rng.random() < 0.5:
        M = cv2.getRotationMatrix2D((W / 2, H / 2), float(rng.uniform(-30, 30)), 1.0)
        img = cv2.warpAffine(img, M, (W, H), borderValue=255)
    return img


def main():
    out = sys.argv[1]
    want = int(sys.argv[2]) if len(sys.argv) > 2 else 20000
    seed = int(sys.argv[3]) if len(sys.argv) > 3 else 1
    rng = np.random.default_rng(seed)
    frames = []
    total = 0
    stat = {}
    fi = 0
    tiny_done = False
    big_ok = 0
    def need():
        return (total < want or not tiny_done or stat.get("ok", 0) < want // 6 or big_ok < want // 10
                or stat.get("corner", 0) < want // 50 or stat.get("poly", 0) < want // 5)
    while need():
        kind = fi % 6
        if kind == 0:
            W, H = int(rng.integers(20, 200)), int(rng.integers(16, 150))
            img = noise_img(rng, W, H)
        elif kind == 5 and fi % 12 == 5:
            W, H = int(rng.choice([1280, 1600, 2048])), int(rng.choice([960, 1200, 2048]))
            img = big_square(rng, W, H, int(rng.integers(380, 900)))
        elif kind in (1, 4):
            W, H = int(rng.integers(120, 1000)), int(rng.integers(90, 800))
            img = marker_grid(rng, W, H)
        else:
            W, H = int(rng.integers(120, 800)), int(rng.integers(90, 600))
            img = quad_scene(rng, W, H)
        k = int(rng.choice([3, 13, 23, 5, 7]))
        C = float(rng.choice([7.0, 7.0, 3.0, 12.0]))
        binimg = athresh.adaptive_threshold(img, k, C)
        cs = contours.trace_all(binimg)["contours"]
        m = max(W, H)
        # configuration
        acc = float(rng.choice([0.03, 0.03, 0.03, 0.01, 0.1, 0.05, 0.02]))
        corner = float(rng.choice([0.05, 0.05, 0.01, 0.1, 0.2, 0.25, 0.3]))
        r = rng.random()
        if r < 0.25:
            min_pix = int(rng.integers(0, 4))          # tiny contours go through the DP
        else:
            min_pix = int(0.03 * m)
        max_pix = int(4.0 * m) if rng.random() < 0.7 else int(rng.integers(4 * m, 20000))
        if kind == 5 and fi % 12 == 5:
            max_pix = 100000
        border = int(rng.choice([3, 0, 1, 10]))
        cl = [np.asarray(c, np.int64) for c in cs]
        if not tiny_done and fi >= 3:
            # hand-made tiny / degenerate contours
            extra = [np.array([[5, 5]]), np.array([[5, 5], [6, 5]]), np.array([[5, 5], [6, 6], [5, 7]]),
                     np.array([[0, 0], [0, 0], [0, 0]]), np.array([[3, 3], [4, 3], [3, 3], [4, 3]]),
                     np.array([[10, 10], [11, 10], [12, 10], [11, 10]])]
            sq = [[x, 10] for x in range(10, 30)] + [[30, y] for y in range(10, 30)] + \
                 [[x, 30] for x in range(30, 10, -1)] + [[10, y] for y in range(30, 10, -1)]
            extra.append(np.array(sq))
            extra.append(np.array(sq[::-1]))
            cl = extra + cl
            min_pix = 0
            tiny_done = True
        qp = QP(W, H, min_pix, max_pix, acc, corner)
        recs = []
        for c in cl:
            st, q = approx.quad_from_contour(c, qp, early_exit=True)
            # also confirm the early exit does not change the decision (sanity of the golden)
            if st == "poly" and len(c) <= 4000:
                st2, _ = approx.quad_from_contour(c, qp, early_exit=False)
                assert st2 == "poly", "early exit changed result"
            stat[st] = stat.get(st, 0) + 1
            if st == "poly" and min_pix <= len(c) <= max_pix and \
                    approx.approx_poly_dp_closed(c, float(len(c)) * acc, max_out=8) is None:
                r9 = approx.approx_poly_dp_closed(c, float(len(c)) * acc, max_out=9)
                if r9 is not None:      # reached 9 written points (new bound path)
                    stat["dp9_path"] = stat.get("dp9_path", 0) + 1
            if st == "ok" and approx.approx_poly_dp_closed(c, float(len(c)) * acc, max_out=8) is None:
                stat["ok_needs_bound9"] = stat.get("ok_needs_bound9", 0) + 1
            if st == "ok" and len(c) >= 40:
                big_ok += 1
            if q is None:
                q = [(0, 0)] * 4
                nb = 0
            else:
                nb = near_border(q, W, H, border)
            recs.append((c, REASON[st], q, nb))
        frames.append((W, H, min_pix, max_pix, fp64.f2b(acc), fp64.f2b(corner), border, recs))
        total += len(recs)
        fi += 1
    lens = [len(r[0]) for f in frames for r in f[7]]
    with open(out, "w") as fo:
        for W, H, mn, mx, a, co, b, recs in frames:
            fo.write(f"F {W} {H} {mn} {mx} {a:016x} {co:016x} {b} {len(recs)}\n")
            for c, rs, q, nb in recs:
                qs = " ".join(f"{x} {y}" for x, y in q)
                fo.write(f"C {len(c)} {rs} {qs} {nb}\n")
                fo.write("P " + " ".join(f"{int(x)} {int(y)}" for x, y in c) + "\n")
    print(f"gen_polyfit: {len(frames)} frames, {total} contours, status {stat}, "
          f"len min {min(lens)} max {max(lens)} >2048: {sum(1 for x in lens if x > 2048)} "
          f"1..3 pts: {sum(1 for x in lens if x <= 3)}, accepts with n>=40: {big_ok}")


if __name__ == "__main__":
    main()
