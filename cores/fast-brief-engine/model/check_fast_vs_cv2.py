"""Cross-check: NumPy FAST golden vs cv2.FastFeatureDetector (oracle).

Gate: 0 mismatching keypoints over N frames x thresholds x NMS on/off,
with OpenCV IPP/optimisations on and off.
"""
import argparse, json, os, sys
import numpy as np
import cv2
sys.path.insert(0, os.path.dirname(__file__))
from fast_golden import fast_detect, cv2_detect
from datasets import frames

ap = argparse.ArgumentParser()
ap.add_argument("--frames", type=int, default=200)
ap.add_argument("--out", default="build/reports/golden_vs_cv2.json")
a = ap.parse_args()

TS = [0, 1, 5, 10, 20, 40, 80, 254, 255]   # gate grid + clamp/edge thresholds
fr = frames(a.frames, seed=7)
tot = {"combos": 0, "keypoints": 0, "mismatch_combos": 0, "cv2_version": cv2.__version__}
for useopt in (True, False):
    cv2.setUseOptimized(useopt)
    cv2.ipp.setUseIPP(useopt)
    for name, img in fr:
        for t in TS:
            for nms in (True, False):
                g, _ = fast_detect(img, t, nms)
                c = cv2_detect(img, t, nms)
                tot["combos"] += 1
                tot["keypoints"] += len(c)
                if g.shape != c.shape or not np.array_equal(g, c):
                    tot["mismatch_combos"] += 1
                    print("MISMATCH", name, img.shape, t, nms, useopt, len(g), len(c))
cv2.setUseOptimized(True)
# full-size frames (MAX_W x MAX_H = 1280x1024) incl. t=0
import numpy as _np
from datasets import base_images, procedural
_b = base_images()
for nm in ("astronaut", "coffee"):
    big = cv2.resize(_b[nm], (1280, 1024), interpolation=cv2.INTER_LINEAR)
    for t in (0, 20):
        for nms in (True, False):
            g, _ = fast_detect(big, t, nms); c = cv2_detect(big, t, nms)
            tot["combos"] += 1; tot["keypoints"] += len(c)
            if g.shape != c.shape or not np.array_equal(g, c):
                tot["mismatch_combos"] += 1; print("MISMATCH big", nm, t, nms)
tot["thresholds"] = TS
os.makedirs(os.path.dirname(a.out), exist_ok=True)
json.dump(tot, open(a.out, "w"), indent=1)
print(json.dumps(tot))
sys.exit(1 if tot["mismatch_combos"] else 0)
