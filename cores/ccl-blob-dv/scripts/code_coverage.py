"""Summarise Verilator line / toggle / user(cover property) coverage from a merged coverage.dat.
Usage: code_coverage.py merged.dat  -> reports/coverage/code_coverage.md + .json
Line coverage counts line/branch/expression points of rtl/*.sv; toggle points of rtl/*.sv signals;
'user' points are the SVA cover properties of tb/sva/ccl_sva.sv (each must be hit)."""
import collections
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def parse(path):
    pts = []
    for line in open(path, encoding="latin-1"):
        if not line.startswith("C '"):
            continue
        key, cnt = line[3:].rsplit("' ", 1)
        d = {}
        for item in key.split("\x01")[1:]:
            if "\x02" in item:
                k, v = item.split("\x02", 1)
                d[k] = v
        d["count"] = int(cnt)
        pts.append(d)
    return pts


def main():
    pts = parse(sys.argv[1])
    agg = collections.defaultdict(lambda: [0, 0])
    tot = collections.defaultdict(lambda: [0, 0])
    missed = collections.defaultdict(list)
    covers = []
    for p in pts:
        f = os.path.basename(p.get("f", "?"))
        page = p.get("page", "")
        typ = page.split("/")[0].replace("v_", "")
        if typ == "user":
            covers.append((p.get("o", "?"), p.get("h", ""), p["count"]))
            continue
        if not p.get("f", "").startswith(os.path.join(ROOT, "rtl")) and "/rtl/" not in p.get("f", ""):
            continue
        if f == "pnr_wrapper.sv":
            continue
        typ = "toggle" if typ == "toggle" else "line"
        agg[(f, typ)][1] += 1
        tot[typ][1] += 1
        if p["count"] > 0:
            agg[(f, typ)][0] += 1
            tot[typ][0] += 1
        else:
            missed[(f, typ)].append(f"{p.get('l', '?')}:{p.get('o', '')}")
    out = dict(total={t: dict(hit=v[0], points=v[1], pct=round(100.0 * v[0] / max(1, v[1]), 2)) for t, v in tot.items()},
               per_file={f"{f}:{t}": dict(hit=v[0], points=v[1], pct=round(100.0 * v[0] / max(1, v[1]), 2))
                         for (f, t), v in sorted(agg.items())},
               covers=[dict(name=n, hier=h, hits=c) for n, h, c in sorted(covers)],
               covers_unhit=[n for n, h, c in covers if c == 0],
               missed={f"{f}:{t}": v[:40] for (f, t), v in missed.items()})
    os.makedirs(os.path.join(ROOT, "reports", "coverage"), exist_ok=True)
    json.dump(out, open(os.path.join(ROOT, "reports", "coverage", "code_coverage.json"), "w"), indent=1)
    with open(os.path.join(ROOT, "reports", "coverage", "code_coverage.md"), "w") as fh:
        fh.write("# Verilator code coverage (product params, SVA on, merged over volume + random + stream + exhaustive 4x4)\n\n")
        fh.write("| scope | line hit/points | line % | toggle hit/points | toggle % |\n|---|---|---|---|---|\n")
        files = sorted({k[0] for k in agg})
        for f in files:
            l = agg.get((f, "line"), [0, 0]); t = agg.get((f, "toggle"), [0, 0])
            fh.write(f"| {f} | {l[0]}/{l[1]} | {100*l[0]/max(1,l[1]):.2f} | {t[0]}/{t[1]} | {100*t[0]/max(1,t[1]):.2f} |\n")
        l = tot["line"]; t = tot["toggle"]
        fh.write(f"| **total** | {l[0]}/{l[1]} | **{100*l[0]/max(1,l[1]):.2f}** | {t[0]}/{t[1]} | **{100*t[0]/max(1,t[1]):.2f}** |\n\n")
        fh.write("## SVA cover properties\n\n| cover | instance | hits |\n|---|---|---|\n")
        for n, h, c in sorted(covers):
            fh.write(f"| {n} | {h} | {c} |\n")
        fh.write(f"\nUnhit covers: {out['covers_unhit'] or 'none'}\n\n## Missed points\n")
        for k, v in sorted(missed.items()):
            fh.write(f"\n**{k[0]} {k[1]}**: " + ", ".join(v[:40]) + "\n")
    print(json.dumps(out["total"]), "unhit covers:", out["covers_unhit"])
    ok = out["total"]["line"]["pct"] >= 98.0 and out["total"]["toggle"]["pct"] >= 90.0 and not out["covers_unhit"]
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
