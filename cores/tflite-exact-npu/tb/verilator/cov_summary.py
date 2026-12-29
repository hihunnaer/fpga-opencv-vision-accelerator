"""Per-file line coverage from `verilator_coverage --annotate` output
(lines prefixed '%NNNNNN' = not hit, ' NNNNNN' = hit)."""
import os
import re
import sys

d = sys.argv[1]
tot_h = tot_n = 0
print("per-file line coverage (rtl/):")
for f in sorted(os.listdir(d)):
    hit = miss = 0
    for line in open(os.path.join(d, f)):
        if re.match(r"^%\d{6}", line):
            miss += 1
        elif re.match(r"^ \d{6}", line):
            hit += 1
    n = hit + miss
    tot_h += hit
    tot_n += n
    if n:
        print(f"  {f:20s} {hit:5d}/{n:5d}  {100.0 * hit / n:6.2f}%")
print(f"  {'TOTAL':20s} {tot_h:5d}/{tot_n:5d}  {100.0 * tot_h / max(tot_n, 1):6.2f}%")
