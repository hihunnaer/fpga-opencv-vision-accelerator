#!/usr/bin/env python3
"""Choice of TAN_ALPHA (ground chain angle) on DEV seeds 1000..1009, disjoint from the quality test seeds 500..549
(scripts/v2_quality.py). Model-level (golden/rimg_model.py fe_frame == RTL class stream, reports/v2/regress.json).
Writes reports/v2/tune_ground.json. The register reset value is 12 deg (TAN_ALPHA_Q10 = 218): the sweep shows
precision and recall both >= 0.97 for 8..20 deg; 12 deg was picked as a middle value, not as the optimum."""
import json
import math
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from golden import lidar_sim as L  # noqa: E402
from golden import rimg_model as M  # noqa: E402


def main():
    rows = []
    for ang in (6, 8, 10, 12, 15, 20, 25):
        cfg = M.Cfg(tan_alpha_q10=round(math.tan(math.radians(ang)) * 1024))
        tp = fp = fn = 0
        for s in range(1000, 1010):
            sc, fr = L.scan(s)
            fe = M.fe_frame(L.to_stream(fr["range_q"], fr["intensity"]), cfg)
            v = fr["range_q"].T > 0
            pg = fe["cls"] == 1
            gg = fr["gt_ground"].T
            tp += int((pg & gg & v).sum()); fp += int((pg & ~gg & v).sum()); fn += int((~pg & gg & v).sum())
        rows.append(dict(alpha_deg=ang, tan_alpha_q10=cfg.tan_alpha_q10, precision=round(tp / (tp + fp), 4),
                         recall=round(tp / (tp + fn), 4)))
        print(rows[-1])
    os.makedirs(os.path.join(ROOT, "reports", "v2"), exist_ok=True)
    json.dump(dict(dev_seeds="1000..1009", sweep=rows, chosen_deg=12), open(os.path.join(ROOT, "reports", "v2", "tune_ground.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
