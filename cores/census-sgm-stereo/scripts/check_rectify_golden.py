#!/usr/bin/env python3
"""v2.0 step 1 + 2: golden remap == cv2.remap, and the error of the compressed (node) map.

  A. golden remap with OpenCV's own dense fixed-point map  == cv2.remap   (>= 20 images)
  B. golden remap with the decompressed hardware map       == cv2.remap   (>= 20 images)
  C. adversarial maps (uniform random coordinates far outside the image) == cv2.remap
  D. |decompressed map - cv2 dense map| in 1/32 px for 16x16 and 32x32 cells
Writes reports/rectify_golden.json; exits non-zero on any mismatch or if the map error
of the default grid exceeds 1/8 px (4/32).
"""
import json
import os
import sys

import cv2
import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
from golden import rectify_ref as rr  # noqa: E402
from golden.sgm_ref import load_motorcycle  # noqa: E402

PINNED_CV2 = "5.1.0"
INTER = cv2.INTER_LINEAR


def cv_remap(src, m1, m2):
    return cv2.remap(src, m1, m2, INTER, borderMode=cv2.BORDER_CONSTANT, borderValue=0)


def images(rng):
    gl, gr = load_motorcycle()[:2]
    out = [("motorcycle_l", gl), ("motorcycle_r", gr)]
    for i in range(24):
        h, w = int(rng.integers(20, 500)), int(rng.integers(20, 900))
        kind = i % 3
        if kind == 0:
            im = rng.integers(0, 256, (h, w), dtype=np.uint8)                        # white noise
        elif kind == 1:
            im = (rng.integers(0, 2, (h, w)) * 255).astype(np.uint8)                  # extremes 0/255
        else:
            im = cv2.GaussianBlur(rng.integers(0, 256, (h, w), dtype=np.uint8), (0, 0), 2.0)
        out.append((f"rand{i}", im))
    return out


def main():
    rng = np.random.default_rng(20)
    res = dict(cv2=cv2.__version__, cv2_pinned=PINNED_CV2, interpolation="INTER_LINEAR, CV_16SC2 + CV_16UC1",
               border="BORDER_CONSTANT 0")
    A = B = C = 0
    pix = 0
    imgs = images(rng)
    for i, (name, im) in enumerate(imgs):
        h, w = im.shape
        cam = rr.camera_pair(w, h, None if i < 2 else 1000 + i)[i % 2]
        m1, m2 = rr.cv_fixed_map(cam, w, h)
        A += int((rr.remap(im, rr.from_cv_maps(m1, m2))[0] != cv_remap(im, m1, m2)).sum())
        s = rr.absolute(rr.decompress(rr.nodes_from_camera(cam, w, h), h, w))
        B += int((rr.remap(im, s)[0] != cv_remap(im, *rr.to_cv_maps(s))).sum())
        # adversarial: anywhere in [-3, size+3] with every fraction
        s = np.stack([rng.integers(-96, 32 * (w + 3), (h, w)), rng.integers(-96, 32 * (h + 3), (h, w))], axis=-1)
        C += int((rr.remap(im, s)[0] != cv_remap(im, *rr.to_cv_maps(s))).sum())
        pix += h * w
    res.update(images=len(imgs), pixels_per_map_kind=pix, mismatch_cv_dense_map=A, mismatch_hw_map=B,
               mismatch_random_map=C)

    # D. compression error, fixed evaluation camera and 20 random calibrations, two frame sizes
    rows = []
    for G in (4, 5):
        for label, seeds in (("eval camera", [None]), ("20 random cameras", list(range(20)))):
            mx, tot, n, U, Dn = 0, 0.0, 0, 0, 0
            for sd in seeds:
                for (w, h) in [(741, 500)] if sd is None else [(741, 500), (640, 480)]:
                    for cam in rr.camera_pair(w, h, sd):
                        dense = rr.from_cv_maps(*rr.cv_fixed_map(cam, w, h))
                        hw = rr.absolute(rr.decompress(rr.nodes_from_camera(cam, w, h, G), h, w, G))
                        e = np.abs(hw - dense)
                        mx = max(mx, int(e.max()))
                        tot += float(e.sum())
                        n += e.size
                        u, d = rr.window_params([hw], h)
                        U, Dn = max(U, u), max(Dn, d)
            gh, gw = rr.grid_shape(500, 741, G)
            rows.append(dict(cell=1 << G, cameras=label, max_err_32nds=mx, mean_err_32nds=round(tot / n, 4),
                             max_err_px=mx / 32.0, nodes_741x500=gh * gw, bits_per_camera=gh * gw * 32,
                             dense_map_bits=741 * 500 * 42, U=U, Dn=Dn))
            print(rows[-1])
    res["map_error"] = rows
    res["gate_map_error_le_1_8_px"] = all(r["max_err_32nds"] <= 4 for r in rows if r["cell"] == 16)
    res["pass"] = bool(A == B == C == 0 and len(imgs) >= 20 and res["gate_map_error_le_1_8_px"]
                       and cv2.__version__.startswith(PINNED_CV2))
    with open(os.path.join(ROOT, "reports", "rectify_golden.json"), "w") as f:
        json.dump(res, f, indent=1)
    print({k: v for k, v in res.items() if k != "map_error"})
    return 0 if res["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
