#!/usr/bin/env python3
"""Summarise the clock-to-clock critical path of a nextpnr-ecp5 log (polyfit-pnr helper)."""
import re
import sys
lines = open(sys.argv[1]).read().splitlines()
start = [i for i, l in enumerate(lines) if "Critical path report for clock" in l]
if not start:
    sys.exit("no critical path")
i = start[-1]
names = []
for l in lines[i + 1:]:
    if "Critical path report" in l or l.startswith("Info: Max frequency") or not l.startswith("Info:"):
        break
    m = re.search(r"(Source|Sink) (\S+)", l)
    if m:
        names.append((m.group(1), m.group(2)[:110]))
    m = re.search(r"([0-9.]+) ns logic, ([0-9.]+) ns routing", l)
    if m:
        print("total:", l.strip())
print("start:", names[0][1])
print("end  :", names[-1][1])
print("cells on path:", sum(1 for n in names if n[0] == "Source"))
for n in names[::max(1, len(names) // 12)]:
    print("   ", n[1])
for l in lines:
    if "Max frequency" in l:
        last = l
print(last)
