"""v2 golden gates against external oracles (must pass before RTL):
  1. pyr_golden.pyr_down == cv2.pyrDown (8U, BORDER_REFLECT_101) on >= 20 images incl. odd sizes
  2. FAST golden on each golden pyramid level == cv2.FastFeatureDetector on the cv2.pyrDown image
     (TYPE_9_16, NMS on/off) -- i.e. the per-level keypoint gate
  3. integer angle bin vs exact floor(atan2) (reported) and vs cv2.ORB angles (reported, +-1 bin)
  4. steered tables: |coord| <= 15, bin-centre rotation with round-half-even (cvRound)
"""
import json, math, os, sys
import numpy as np
import cv2
sys.path.insert(0, os.path.dirname(__file__))
from pyr_golden import pyr_down
from fast_golden import fast_detect, cv2_detect
from orb_golden import angle_bin, describe_v2, steered_tables, umax_table
from datasets import frames, base_images

res = {"cv2_version": cv2.__version__}
# 1 + 2
fr = frames(80, seed=21, min_hw=7, max_h=480, max_w=640)
for nm, im in list(base_images().items())[:12]:
    fr.append((nm, im))
pyr_bad = pyr_n = fast_bad = fast_n = kp_n = 0
for nm, img in fr:
    a, b = img, img
    for lv in range(1, 3):
        a = cv2.pyrDown(a); b = pyr_down(b)
        pyr_n += 1
        if a.shape != b.shape or not np.array_equal(a, b):
            pyr_bad += 1; print("PYR MISMATCH", nm, lv, img.shape)
            break
        if min(a.shape) < 7:
            continue
        for t in (5, 20, 40):
            for nms in (True, False):
                g, _ = fast_detect(b, t, nms); c = cv2_detect(a, t, nms)
                fast_n += 1; kp_n += len(c)
                if not np.array_equal(g, c):
                    fast_bad += 1; print("FAST-on-pyr MISMATCH", nm, lv, t, nms)
rng = np.random.default_rng(0)
for h in range(2, 24):
    for w in range(2, 24):
        im = rng.integers(0, 256, (h, w), dtype=np.uint8)
        pyr_n += 1
        if not np.array_equal(cv2.pyrDown(im), pyr_down(im)):
            pyr_bad += 1; print("PYR tiny", h, w)
res.update(pyr_cases=pyr_n, pyr_mismatch=pyr_bad, fast_on_pyr_cases=fast_n,
           fast_on_pyr_keypoints=kp_n, fast_on_pyr_mismatch=fast_bad)
# 3
N = 300000
X = rng.integers(-3_000_000, 3_000_000, N); Y = rng.integers(-3_000_000, 3_000_000, N)
X[:3000] = rng.integers(-4, 5, 3000); Y[:3000] = rng.integers(-4, 5, 3000)
dis = sum(angle_bin(x, y) != int(math.floor((math.degrees(math.atan2(y, x)) % 360) / 11.25)) % 32
          for x, y in zip(X, Y))
res["bin_vs_float_atan2_disagree"] = int(dis); res["bin_vs_float_atan2_n"] = N
tot = ex = w1 = 0
for nm in ["camera", "astronaut", "coffee", "chelsea", "brick", "rocket", "china", "flower"]:
    img = base_images()[nm]
    orb = cv2.ORB_create(nfeatures=100000, nlevels=1, edgeThreshold=31, fastThreshold=20, patchSize=31)
    kp = orb.detect(img, None)
    xy = np.array([[int(round(k.pt[0])), int(round(k.pt[1]))] for k in kp])
    ang = np.array([k.angle for k in kp])
    bins, _, valid, _, _ = describe_v2(img, xy)
    cb = np.floor(ang / 11.25).astype(int) % 32
    d = np.minimum((bins - cb) % 32, (cb - bins) % 32)[valid]
    tot += int(valid.sum()); ex += int((d == 0).sum()); w1 += int((d <= 1).sum())
res.update(orb_angle_n=tot, orb_angle_exact_bin=ex / tot, orb_angle_within1=w1 / tot)
# 4
T = steered_tables()
res["steered_max_abs"] = int(np.abs(T).max()); res["umax"] = umax_table()
ok = pyr_bad == 0 and fast_bad == 0 and res["steered_max_abs"] <= 15 and pyr_n >= 20
res["pass"] = bool(ok)
os.makedirs("build/reports", exist_ok=True)
json.dump(res, open("build/reports/golden_v2.json", "w"), indent=1)
print(json.dumps(res))
sys.exit(0 if ok else 1)
