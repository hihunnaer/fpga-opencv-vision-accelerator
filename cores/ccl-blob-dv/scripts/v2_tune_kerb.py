#!/usr/bin/env python3
"""v2.1 item 2: kerb handling in the ground chain (docs/spec_v2.md 4), tuned on DEV seeds only.

The ground chain additionally accepts a valid pixel as ground when, relative to the previous ground pixel,
KERB_DRHO_MIN <= d_rho <= KERB_DRHO, d_rho > 0, |d_z| <= KERB_H and z <= Z_MAX_GND, unless the previous ground pixel
was itself accepted by this kerb rule alone (a short rise or drop such as a kerb; no climbing up a vertical face).
Model level (golden/rimg_model.py: fe_frame + Core + resolve == RTL, bit-exact, checked by v2_regress / v2_quality).

  --sweep     grid over (KERB_H, KERB_DRHO, KERB_DRHO_MIN) on dev seeds 1000..1019; selection rule fixed before the
              sweep: maximise cluster precision subject to ground precision >= 0.992 and ground recall >= 0.984 (the
              v2.0 values on the test seeds, used as floors on the dev seeds) and object recall@IoU0.5 not below the
              no-kerb value on the dev seeds; if nothing qualifies, the kerb rule stays off (all zero). The constraints
              and the objective are compared as exact ratios (BUG-25: the rounded report fields let a setting with
              dev ground P 0.99198 pass the 0.992 floor). Note: the two floors are numbers measured on the test seeds
              (v2.0); that is test information in the rule's thresholds, disclosed in tune_kerb.json / STATUS / README.
  --evaluate  before (kerb off) / after (chosen values) on the test seeds 500..549 (never used for the choice)
Writes reports/v2/tune_kerb.json (sweep, choice) and reports/v2/kerb_eval.json (test before / after).
"""
import argparse
import json
import os
import sys
import time
from fractions import Fraction
from multiprocessing import Pool

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from golden import lidar_sim as L  # noqa: E402
from golden import rimg_model as M  # noqa: E402
from v2_quality import seg_metrics  # noqa: E402

DEV = list(range(1000, 1020))
TEST = list(range(500, 550))
KERB_H = (50, 75, 100, 125)                  # 2 mm units: 0.10 .. 0.25 m
KERB_DRHO = (250, 400, 600)                  # 2 mm units: 0.5 .. 1.2 m
KERB_DMIN = (0, 25, 50, 75, 100, 150)        # 2 mm units: 0 .. 0.30 m


def eval_seed(args):
    seed, settings = args
    sc, fr = L.scan(seed)
    words = L.to_stream(fr["range_q"], fr["intensity"])
    valid = fr["range_q"].T > 0
    gg = fr["gt_ground"].T
    out = []
    for kh, kd, km in settings:
        cfg = M.Cfg(kerb_h=kh, kerb_drho=kd, kerb_drho_min=km)
        fe, res = M.run_frame(words, cfg)
        lab = M.resolve(res["labels"], res["dump"])
        ids, cnt = np.unique(lab[lab > 0], return_counts=True)
        keep = ids[cnt >= cfg.n_min]
        lab = np.where(np.isin(lab, keep), lab, 0)
        pg = fe["cls"] == 1
        m = seg_metrics(lab, fr["gt_obj"].T, valid, cfg.n_min, fe["ycm"], sc.kerb_y)
        m.pop("best")
        m.update(tp=int((pg & gg & valid).sum()), fp=int((pg & ~gg & valid).sum()), fn=int((~pg & gg & valid).sum()))
        out.append(((kh, kd, km), m))
    return out


def aggregate(results):
    agg = {}
    for per_seed in results:
        for key, m in per_seed:
            a = agg.setdefault(key, {})
            for k, v in m.items():
                a[k] = a.get(k, 0) + v
    rows = []
    for (kh, kd, km), a in sorted(agg.items()):
        rows.append(dict(kerb_h=kh, kerb_drho=kd, kerb_drho_min=km,
                         ground_precision=round(a["tp"] / max(1, a["tp"] + a["fp"]), 4),
                         ground_recall=round(a["tp"] / max(1, a["tp"] + a["fn"]), 4),
                         object_recall_iou50=round(a["recalled"] / max(1, a["gt_objects"]), 4),
                         cluster_precision_iou50=round(a["precise"] / max(1, a["clusters"]), 4),
                         over_segmentation_rate=round(a["over"] / max(1, a["gt_objects"]), 4),
                         under_segmentation_rate=round(a["under"] / max(1, a["clusters"]), 4),
                         clusters=a["clusters"], gt_objects=a["gt_objects"], recalled=a["recalled"], precise_n=a["precise"],
                         unmatched_mostly_ground=a["unmatched_mostly_ground"],
                         unmatched_ground_at_kerb=a["unmatched_ground_at_kerb"], tp=a["tp"], fp=a["fp"], fn=a["fn"]))
    return rows


def run(seeds, settings, procs):
    with Pool(procs) as p:
        return aggregate(p.map(eval_seed, [(s, settings) for s in seeds]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sweep", action="store_true")
    ap.add_argument("--evaluate", action="store_true")
    ap.add_argument("--procs", type=int, default=4)
    a = ap.parse_args()
    t0 = time.time()
    path = os.path.join(ROOT, "reports", "v2", "tune_kerb.json")
    if a.sweep:
        settings = [(0, 0, 0)] + [(h, d, m) for h in KERB_H for d in KERB_DRHO for m in KERB_DMIN]
        rows = run(DEV, settings, a.procs)
        base = next(r for r in rows if r["kerb_h"] == 0 and r["kerb_drho"] == 0)
        # BUG-25: the rule is applied to the EXACT ratios (integer cross-multiplication), never to the 4-decimal
        # rounded report fields: before the fix, KERB (75, 250, 50) with dev ground P = 0.991983 passed the 0.992
        # floor only because round(0.991983, 4) == 0.992.
        gp = lambda r: Fraction(r["tp"], max(1, r["tp"] + r["fp"]))           # noqa: E731
        gr = lambda r: Fraction(r["tp"], max(1, r["tp"] + r["fn"]))           # noqa: E731
        orc = lambda r: Fraction(r["recalled"], max(1, r["gt_objects"]))      # noqa: E731
        cpr = lambda r: Fraction(r["precise_n"], max(1, r["clusters"]))       # noqa: E731
        ok = [r for r in rows if gp(r) >= Fraction(992, 1000) and gr(r) >= Fraction(984, 1000) and orc(r) >= orc(base)]
        best = max(ok, key=lambda r: (cpr(r), gr(r), -r["kerb_h"])) if ok else base
        json.dump(dict(dev_seeds=f"{DEV[0]}..{DEV[-1]}",
                       rule="max cluster precision s.t. ground P >= 0.992, R >= 0.984, object recall >= no-kerb value "
                            "(dev seeds; exact ratios, not the rounded fields); ties: higher ground recall, smaller KERB_H",
                       floor_provenance="the floors 0.992 / 0.984 are the v2.0 ground P / R measured on the TEST seeds "
                                        "500..549 (reports/v2/quality.json of v2.0): test-set numbers used as fixed "
                                        "thresholds; the parameters themselves are evaluated on the dev seeds only",
                       baseline=base, chosen=best, qualifying=len(ok), sweep=rows, wall_s=round(time.time() - t0, 1)),
                  open(path, "w"), indent=1)
        for r in rows:
            print({k: r[k] for k in ("kerb_h", "kerb_drho", "kerb_drho_min", "ground_precision", "ground_recall",
                                     "object_recall_iou50", "cluster_precision_iou50", "over_segmentation_rate",
                                     "under_segmentation_rate")})
        print("chosen:", best)
    if a.evaluate:
        ch = json.load(open(path))["chosen"]
        key = (ch["kerb_h"], ch["kerb_drho"], ch["kerb_drho_min"])
        rows = run(TEST, [(0, 0, 0), key], a.procs)
        before = next(r for r in rows if (r["kerb_h"], r["kerb_drho"], r["kerb_drho_min"]) == (0, 0, 0))
        after = next(r for r in rows if (r["kerb_h"], r["kerb_drho"], r["kerb_drho_min"]) == key)
        json.dump(dict(test_seeds=f"{TEST[0]}..{TEST[-1]}", before=before, after=after,
                       note="model level (== RTL bit-exact); kerb values chosen on dev seeds only",
                       wall_s=round(time.time() - t0, 1)),
                  open(os.path.join(ROOT, "reports", "v2", "kerb_eval.json"), "w"), indent=1)
        print("before:", before)
        print("after: ", after)


if __name__ == "__main__":
    main()
