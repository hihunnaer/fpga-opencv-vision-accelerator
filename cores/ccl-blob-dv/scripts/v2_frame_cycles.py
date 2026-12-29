"""Worst-case frame cycles of cca_link_core with the debug stream OFF at full rate (the environment of the formal
frame tasks), every contract-valid frame, per geometry: sets the depth of formal/v2 lk_bmc_2x2_d160 (2 x 77 < 160).
Builds core_tb in build/v2_frame_cycles. From the independent review (build/review_v2/frame_cycles.py)."""
import os, struct, subprocess, sys
import numpy as np
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, ROOT + "/scripts")
import v2_core_exhaustive as CE
from golden import rimg_model as M
for (R, C, ML) in [(2, 2, 8), (3, 2, 8), (2, 3, 8), (3, 2, 4)]:
    d = f"{ROOT}/build/v2_frame_cycles/core_r{R}c{C}m{ML}"
    if not os.path.exists(d + "/core_tb"):
        assert CE.build(R, C, ML, d) == 0
    frames = list(CE.enum_frames(R, C))
    inp, outp = d + "/nodbg.in", d + "/nodbg.out"
    CE.write_in(inp, R, C, frames)
    raw = bytearray(open(inp, "rb").read())
    raw[20:24] = struct.pack("<I", 0)          # dbg_en = 0
    open(inp, "wb").write(raw)
    p = subprocess.run([d + "/core_tb", "--in", inp, "--out", outp, "--seed", "1", "--gap", "0", "--bp", "0"],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    a = CE.read_out(outp)
    cyc = [int(r[1]) for r in a if r[0] == 4]
    objs = [(int(r[1]), int(r[2] & 1), int((r[2] >> 1) & 1)) for r in a if r[0] == 1]
    of, cur = [], []
    for b in objs:
        cur.append(b)
        if b[1] and b[2]:
            of.append(cur); cur = []
    core = M.Core(M.Cfg(rings=R, cols=C, max_labels=ML, n_min=1, dbg_en=0))
    mism = sum(1 for i, fr in enumerate(frames) if of[i] != M.obj_stream(core.frame(CE.fe_of(R, C, fr))))
    i = int(np.argmax(cyc))
    print(f"{R}x{C} ML{ML} dbg off: rc {p.returncode} frames {len(frames)} footers {len(of)} model mism {mism} "
          f"max cycles {max(cyc)} (frame {i}) min {min(cyc)}; sum of the two longest {sum(sorted(cyc)[-2:])}")
