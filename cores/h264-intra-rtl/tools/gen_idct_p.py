#!/usr/bin/env python3
"""Derive rtl/h264_idct4x4_p.sv (row pass registered) from rtl/h264_idct4x4.sv."""
import os
R = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'rtl')
s = open(os.path.join(R, 'h264_idct4x4.sv')).read()
s = s.replace('module h264_idct4x4 (\n    input  logic [16*16-1:0] d,', 'module h264_idct4x4_p (\n    input  logic             clk,\n    input  logic [16*16-1:0] d,')
s = s.replace('    logic [16*FW-1:0] f;', '    logic [16*FW-1:0] f, f_r;\n    always_ff @(posedge clk) f_r <= f;    // pipeline register between the two 1-D passes')
for i, o in ((0, 0), (1, 4), (2, 8), (3, 12)):
    s = s.replace("assign f%d = HW'($signed(f[(%d+k)*FW +: FW]));" % (i, o), "assign f%d = HW'($signed(f_r[(%d+k)*FW +: FW]));" % (i, o))
hdr = ("// h264_idct4x4_p -- same arithmetic as h264_idct4x4 (generated from it by\n// tools/gen_idct_p.py) with a register between the horizontal and vertical pass:\n"
       "// latency 1 cycle from d to r. Equivalence is checked by tb/unit/tq/test_idct4x4_p.py.\n")
open(os.path.join(R, 'h264_idct4x4_p.sv'), 'w').write(hdr + s)
