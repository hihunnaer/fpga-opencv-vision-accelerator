#!/usr/bin/env python3
import json, os, re, sys
d, out, seeds = sys.argv[1], sys.argv[2], sys.argv[3].split()
rep = {"gate": {}, "target": {}}
for s in seeds:
    for kind, pre in (("gate", "pnr_s"), ("target", "pnr75_s")):
        p = os.path.join(d, pre + s + ".log")
        if not os.path.exists(p):
            continue
        t = open(p).read()
        fm = re.findall(r"Max frequency for clock\s+'[^']*':\s+([\d.]+) MHz", t)
        rc = open(os.path.join(d, pre + s + ".rc")).read().strip() if os.path.exists(os.path.join(d, pre + s + ".rc")) else "?"
        util = dict((m.group(1), (int(m.group(2)), int(m.group(3)))) for m in
                    re.finditer(r"Info:\s+(\w+):\s+(\d+)/\s*(\d+)", t))
        rep[kind][s] = dict(fmax=float(fm[-1]) if fm else None, rc=rc,
                            util={k: v for k, v in util.items() if k in ("TRELLIS_COMB", "TRELLIS_FF", "DP16KD", "MULT18X18D", "TRELLIS_RAMW")})
json.dump(rep, open(out, "w"), indent=1)
print(json.dumps(rep, indent=1))
bad = [s for s, v in rep["gate"].items() if v["rc"] != "0"]
if bad or not rep["gate"]:
    print("G7 FAIL: gate seeds failing:", bad)
    sys.exit(1)
print("G7 PASS: all gate seeds met timing")
