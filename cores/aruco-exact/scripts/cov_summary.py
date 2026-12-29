#!/usr/bin/env python3
"""Line coverage per RTL file, parsed from a (merged) Verilator coverage .dat.
usage: cov_summary.py merged.dat out.json"""
import json, re, sys
dat, out = sys.argv[1], sys.argv[2]
pts = {}
for ln in open(dat, errors="ignore"):
    if not ln.startswith("C "):
        continue
    m = re.match(r"C '(.*)' (\d+)\s*$", ln)
    if not m:
        continue
    kv = dict(x.split("\x02", 1) for x in m.group(1).split("\x01") if "\x02" in x)
    f = kv.get("f", "?").split("/")[-1]
    key = (f, kv.get("l"), kv.get("n", ""), kv.get("page", ""), kv.get("h", ""))
    pts[key] = pts.get(key, 0) + int(m.group(2))
rep = {}
for (f, *_), c in pts.items():
    r = rep.setdefault(f, dict(points=0, hit=0))
    r["points"] += 1
    r["hit"] += c > 0
th = sum(r["hit"] for r in rep.values()); tt = sum(r["points"] for r in rep.values())
for r in rep.values():
    r["pct"] = round(100.0 * r["hit"] / r["points"], 2)
rep["TOTAL"] = dict(points=tt, hit=th, pct=round(100.0 * th / max(tt, 1), 2))
json.dump(rep, open(out, "w"), indent=1)
for k in sorted(rep):
    v = rep[k]
    print("%-22s %5d/%5d  %6.2f%%" % (k, v["hit"], v["points"], v["pct"]))
if rep["TOTAL"]["pct"] < 95.0:
    print("coverage below 95%")
    sys.exit(1)
