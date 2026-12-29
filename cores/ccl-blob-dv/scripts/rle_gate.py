"""Gates of the 2 px/clk run-length model (golden/rle_model.py, docs/spec_rle.md):
  * model == cv2.connectedComponentsWithStats (8-connectivity) on 400 images (multiset of area, bbox, sums),
    sizes 1..320 incl. odd widths;
  * model emission order == the v1 model (golden/ccl_model.py) on the same images (identical record stream);
  * labels_used == count_run_labels (direct definition) and <= the v1 label count on every image;
  * pipeline cycle model consistency: span >= beats - 1, in_stall == span - (beats - 1).
Writes reports/rle/gates.json; exit 1 on any failure."""
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from golden import ccl_model as M  # noqa: E402
from golden import rle_model as R  # noqa: E402
from golden import stimgen as G  # noqa: E402


def main(n=400):
    names = list(G.SHAPES)
    out = dict(images=0, blobs=0, mismatching_images=0, order_mismatch_vs_v1=0, label_count_mismatch=0,
               labels_rle=0, labels_v1=0, odd_width_images=0, cycle_model_inconsistent=0, fails=[])
    for i in range(n):
        name = names[i % len(names)]
        rng = np.random.default_rng(3000 + i)
        h, w = int(rng.integers(1, 97)), int(rng.integers(1, 129))
        if i % 10 == 0:
            h, w = int(rng.integers(100, 241)), int(rng.integers(100, 321))
        m = G.shape(name, h, w, 3000 + i) if i % 3 else (rng.random((h, w)) < rng.uniform(0.02, 0.98)).astype(np.uint8)
        r = R.rle_label(m, max_labels=1 << 20)
        v = M.ccl_stream(m, max_labels=1 << 20)
        ref = M.opencv_blobs(m)
        out["images"] += 1
        out["blobs"] += len(ref)
        out["odd_width_images"] += w % 2
        if not M.multiset_equal(r["blobs"], ref):
            out["mismatching_images"] += 1
            out["fails"].append(f"cv2 mismatch image {i} {name} {h}x{w}")
        if r["blobs"] != v["blobs"]:
            out["order_mismatch_vs_v1"] += 1
            out["fails"].append(f"order != v1 image {i}")
        cnt = R.count_run_labels(m)
        out["labels_rle"] += r["labels_used"]
        out["labels_v1"] += v["labels_used"]
        if r["labels_used"] != cnt or r["labels_used"] > v["labels_used"]:
            out["label_count_mismatch"] += 1
            out["fails"].append(f"label count image {i}: {r['labels_used']} vs {cnt} (v1 {v['labels_used']})")
        if i % 4 == 0:
            c = R.pipeline_cycles(m, res=R.rle_label(m))
            if c["span"] < c["beats"] - 1 or c["in_stall"] != c["span"] - (c["beats"] - 1):
                out["cycle_model_inconsistent"] += 1
                out["fails"].append(f"cycle model image {i}: {c}")
    out["pass"] = (out["images"] >= 300 and out["mismatching_images"] == 0 and out["order_mismatch_vs_v1"] == 0
                   and out["label_count_mismatch"] == 0 and out["cycle_model_inconsistent"] == 0)
    os.makedirs(os.path.join(ROOT, "reports", "rle"), exist_ok=True)
    json.dump(out, open(os.path.join(ROOT, "reports", "rle", "gates.json"), "w"), indent=1)
    print(json.dumps({k: v for k, v in out.items() if k != "fails"}), out["fails"][:5])
    return 0 if out["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
