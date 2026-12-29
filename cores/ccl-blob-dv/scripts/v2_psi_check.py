"""v2.1 item 3: up / wrap link test with psi = azimuth step for every ring (v2.0, one A_UP) vs the exact per-ring
inter-beam angle psi = arccos(cos^2(el) cos(d_az) + sin^2(el)) (v2.1 default, CTRL.UP_RING = 1, rimg_aup_rom).

Over the obstacle up-pairs and wrap-pairs of the test scenes (default 500..549; the v2.0 statement used 500..509):
  float_step   atan2 test with psi = azimuth step          (the v2.0 geometry assumption)
  float_exact  atan2 test with the exact per-ring psi      (true geometry)
  fixed_single Q2.14 test with the single A_UP register    (v2.0 RTL)
  fixed_ring   Q2.14 test with the per-ring ROM constant   (v2.1 RTL)
Reports the pairs whose decision changes between float_step and float_exact (the "affected pairs" of v2.0, listed
for seeds 500..509 with their position), and the fixed-vs-float_exact flips before (fixed_single) and after
(fixed_ring). Writes reports/v2/psi_check.json. Model level (fe_frame == RTL class stream, bit-exact)."""
import json
import math
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from golden import lidar_sim as L  # noqa: E402
from golden import rimg_model as M  # noqa: E402

R, C = 32, 1024


def main(seeds=range(500, 550)):
    cfg = M.Cfg()
    th = math.radians(cfg.theta_deg)
    d = 2 * math.pi / C
    psi = np.radians(M.up_psi_deg(R, C))
    a_ring = M.aup_rom(R, C)
    out = dict(seeds=f"{min(seeds)}..{max(seeds)}", a_up_single=cfg.a_up, b_up=cfg.b_up, a_up_ring=[int(v) for v in a_ring],
               psi_ring_deg=[round(float(p), 6) for p in np.degrees(psi)], pairs=0, step_vs_exact=0,
               fixed_single_vs_exact=0, fixed_ring_vs_exact=0, fixed_single_vs_ring=0, affected_500_509=[],
               fixed_ring_flips_list=[])
    for s in seeds:
        sc, fr = L.scan(s)
        fe = M.fe_frame(L.to_stream(fr["range_q"], fr["intensity"]), cfg)
        r = fe["r"].astype(np.int64)
        ob = fe["obst"].astype(bool)
        # up pairs (column c vs c-1) and wrap pairs (column C-1 vs 0), both per ring
        sets = [("up", r[1:], r[:-1], ob[1:] & ob[:-1], 1), ("wrap", r[-1:], r[:1], ob[-1:] & ob[:1], C - 1)]
        for kind, r1, r2, o, c0 in sets:
            mn, mx = np.minimum(r1, r2), np.maximum(r1, r2)
            d1, d2 = mx * 0.002, mn * 0.002
            f_step = np.arctan2(d2 * math.sin(d), d1 - d2 * math.cos(d)) > th
            f_exact = np.arctan2(d2 * np.sin(psi)[None, :], d1 - d2 * np.cos(psi)[None, :]) > th
            x_single = mn * cfg.a_up > mx * cfg.b_up
            x_ring = mn * a_ring[None, :] > mx * cfg.b_up
            out["pairs"] += int(o.sum())
            out["step_vs_exact"] += int((o & (f_step != f_exact)).sum())
            out["fixed_single_vs_exact"] += int((o & (x_single != f_exact)).sum())
            out["fixed_ring_vs_exact"] += int((o & (x_ring != f_exact)).sum())
            out["fixed_single_vs_ring"] += int((o & (x_single != x_ring)).sum())
            for (ci, ri) in zip(*np.nonzero(o & (f_step != f_exact))):
                if 500 <= s <= 509:
                    out["affected_500_509"].append(dict(seed=s, kind=kind, col=int(ci + c0), ring=int(ri),
                                                        r=[int(r1[ci, ri]), int(r2[ci, ri])],
                                                        float_step=bool(f_step[ci, ri]), float_exact=bool(f_exact[ci, ri]),
                                                        fixed_single=bool(x_single[ci, ri]), fixed_ring=bool(x_ring[ci, ri])))
            for (ci, ri) in zip(*np.nonzero(o & (x_ring != f_exact))):
                if len(out["fixed_ring_flips_list"]) < 40:
                    out["fixed_ring_flips_list"].append(dict(seed=s, kind=kind, col=int(ci + c0), ring=int(ri),
                                                             r=[int(r1[ci, ri]), int(r2[ci, ri])],
                                                             fixed_ring=bool(x_ring[ci, ri]), float_exact=bool(f_exact[ci, ri])))
    os.makedirs(os.path.join(ROOT, "reports", "v2"), exist_ok=True)
    json.dump(out, open(os.path.join(ROOT, "reports", "v2", "psi_check.json"), "w"), indent=1)
    print({k: v for k, v in out.items() if k not in ("a_up_ring", "psi_ring_deg", "fixed_ring_flips_list")})


if __name__ == "__main__":
    main()
