#!/usr/bin/env python3
"""Write the small ROM files of the sd_nano_conv formal harness (formal/fv_nano_conv.sv, nano_conv.sby), v2.3.

usage (repo root): python3 formal/nano_conv_roms.py      -> formal/nano_conv_{a,b,c}_{w,q}.hex
Same formats as the generated nano top (romfmt.write_weight_rom_serial / write_qparam_rom). The values are
fixed (int4 weights incl. the extremes -8 / +7, negative and positive biases, M0 > 1, one shift per
configuration = the RQ_SHIFT parameter of the harness).
  a: K 3, CIN 1, COUT 2, POOL 0, shift 4      b: K 3, CIN 1, COUT 1, POOL 1 (2x2), shift 4
  c: K 1, CIN 2, COUT 2, POOL 0, shift 3
"""
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "python"))
from streamdet import romfmt  # noqa: E402

W_A0 = [[1, -2, 3], [0, 7, -8], [2, -1, 4]]
W_A1 = [[-3, 0, 1], [5, -6, 0], [1, 2, -7]]
CFG = {
    "a": (np.array([[W_A0], [W_A1]]), [-100, 37], [3, 5], [4, 4]),
    "b": (np.array([[W_A0]]), [-100], [3], [4]),
    "c": (np.array([[[[3]], [[-5]]], [[[-8]], [[7]]]]), [10, -20], [7, 9], [3, 3]),
}

for name, (w, b, m, s) in CFG.items():
    romfmt.write_weight_rom_serial(os.path.join(HERE, f"nano_conv_{name}_w.hex"), w)
    romfmt.write_qparam_rom(os.path.join(HERE, f"nano_conv_{name}_q.hex"), b, m, s)
    print(name, w.shape)
