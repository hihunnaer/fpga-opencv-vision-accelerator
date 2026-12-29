#!/usr/bin/env python3
"""Vectors for tb/unit/tb_isp_top_icarus.sv: two back-to-back 16x12 frames
(random config incl. gamma tables), expected beats from golden/isp_ref.py."""
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path[:0] = [ROOT, os.path.join(ROOT, "golden"), os.path.join(ROOT, "tb", "verilator")]
import isp_ref as R  # noqa: E402
from regmap_gen import ADDR  # noqa: E402
from run_bitexact import frame_beats, random_cfg, reg_values, scene  # noqa: E402

out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "build", "unit_top")
os.makedirs(out, exist_ok=True)
rng = np.random.default_rng(int(sys.argv[2]) if len(sys.argv) > 2 else 11)
W, H = 16, 12
cfg = random_cfg(rng, W, H, phase=1, raw_bits=10, mode=0)
regs = [(ADDR[k], v) for k, v in reg_values(cfg).items()]
for i in range(3):
    regs += [(ADDR["GAMMA_SEL"], i), (ADDR["GAMMA_ADDR"], 0)] + [(ADDR["GAMMA_DATA"], int(v)) for v in cfg["GAMMA"][i]]
ins, exp, stats = [], [], []
for f in range(2):
    raw = scene(rng, W, H, 10)[0]
    b = frame_beats(raw, 10, rng)
    ins += [int(d) | (int(s) << 16) | (int(e) << 17) for d, s, e in b]
    t = R.run_chain(raw, cfg)
    stats.append(t["stats"])
    td = t["tdata"].reshape(-1)
    exp += [int(td[i]) | (int(i == 0) << 24) | (int(i % W == W - 1) << 25) for i in range(W * H)]
chk = [(ADDR["FRAMES_IN"], 2), (ADDR["FRAMES_OUT"], 2), (ADDR["FRAMES_DROPPED"], 0), (ADDR["ERRORS"], 0),
       (ADDR["STATUS"], (1 << 9) | (1 << 4))]
s = stats[0]      # frame 2 completes while stats_ready=1: its statistics are discarded, bank frozen
for i, c in enumerate("RGB"):
    chk += [(ADDR[f"AWB_SUM_{c}_LO"], s["SUM"][i] & 0xFFFFFFFF), (ADDR[f"AWB_CNT_{c}"], s["CNT"][i])]
with open(os.path.join(out, "regs.hex"), "w") as f:
    f.writelines(f"{a:02x}{v & 0xFFFFFFFF:08x}\n" for a, v in regs)
with open(os.path.join(out, "chk.hex"), "w") as f:
    f.writelines(f"{a:02x}{v & 0xFFFFFFFF:08x}\n" for a, v in chk)
with open(os.path.join(out, "in.hex"), "w") as f:
    f.writelines(f"{v:05x}\n" for v in ins)
with open(os.path.join(out, "exp.hex"), "w") as f:
    f.writelines(f"{v:07x}\n" for v in exp)
with open(os.path.join(out, "sizes.txt"), "w") as f:
    f.write(f"{len(regs)} {len(ins)} {len(exp)} {len(chk)}\n")
print(f"vectors: {len(regs)} writes, {len(ins)} beats in, {len(exp)} out, {len(chk)} reg checks -> {out}")
