"""Summarize a yosys synth_ecp5 log: cell counts of the final `stat` (top module)."""
import re
import sys

txt = open(sys.argv[1]).read()
# last stat block
blocks = txt.split("Printing statistics.")
last = blocks[-1]
cells = dict(re.findall(r"^\s+(\S+)\s+(\d+)\s*$", last, re.M))
keys = ["MULT18X18D", "ALU54B", "DP16KD", "TRELLIS_DPR16X4", "LUT4", "CCU2C", "TRELLIS_FF", "PFUMX", "L6MUX21"]
print("ECP5 utilization (yosys synth_ecp5, " + sys.argv[1] + ")")
for k in keys:
    if k in cells:
        print(f"  {k:16s} {cells[k]}")
m = re.search(r"Number of cells:\s+(\d+)", last)
if m:
    print(f"  {'total cells':16s} {m.group(1)}")
latch = len(re.findall(r"\$_DLATCH|\$dlatch", last))
print(f"  latches          {latch}")
probs = re.findall(r"Found and reported (\d+) problems", txt)
print(f"  check problems   {probs[-1] if probs else 'n/a (check -assert passed)'}")
