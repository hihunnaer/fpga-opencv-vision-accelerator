"""Summarise the critical path of nextpnr-ecp5 logs: source / sink cells and the total delay (item 1 analysis).
Usage: v2_crit_path.py log [log ...]"""
import re
import sys

for p in sys.argv[1:]:
    txt = open(p).read()
    i = txt.find("Critical path report for clock")
    if i < 0:
        print(p, "no critical path")
        continue
    seg = txt[i:].split("\n")
    rows = [ln for ln in seg[:400] if re.search(r"Info:\s+[\d.]+\s+[\d.]+\s+(Source|Net)", ln)]
    srcs = [re.sub(r"\s+", " ", ln.split("Source", 1)[1]).strip() for ln in rows if "Source" in ln]
    tot = [float(re.split(r"\s+", ln.split("Info:")[1].strip())[1]) for ln in rows]
    fmax = re.findall(r"Max frequency for clock[^:]*: ([\d.]+) MHz", txt)
    print(p.split("/")[-1], "Fmax", fmax[-1] if fmax else "?", "path", tot[-1] if tot else "?", "ns")
    print("   from", srcs[0] if srcs else "?")
    keep = [s for s in srcs if not ("CCU2" in s and "$CCU2_COMB1" in s)]
    for s in keep[1:12]:
        print("   ", s[:150])
