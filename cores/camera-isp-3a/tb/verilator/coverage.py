#!/usr/bin/env python3
"""Line coverage of rtl/ from the Verilator --coverage-line harness runs.

  coverage.py [--run]   (--run: build obj_cov and run the coverage subset first)

Merges build/sim/cov_*.dat, annotates sources (verilator_coverage) into
reports/coverage/annotated/, writes reports/coverage/line_coverage.{json,txt}
and gate reports/gates/line_coverage.json (target >= 95 %).

Metric: Verilator line-coverage points (v_line statement blocks and v_branch
if/else/case arms) in rtl/*.sv.  Excluded: points inside `ifndef SYNTHESIS
(simulation-only assertion code) -- `ifdef FORMAL code is not compiled.
"""
from __future__ import annotations

import argparse
import collections
import glob
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from gate import write_gate  # noqa: E402

TARGET = 95.0


def excluded_lines(path):
    """Line numbers inside `ifndef SYNTHESIS / `ifdef FORMAL regions."""
    ex, depth, stack = set(), 0, []
    for i, line in enumerate(open(path), 1):
        s = line.strip()
        if s.startswith("`ifndef SYNTHESIS") or s.startswith("`ifdef FORMAL"):
            stack.append(True)
        elif s.startswith("`ifdef") or s.startswith("`ifndef"):
            stack.append(False)
        elif s.startswith("`endif") and stack:
            if stack.pop():
                ex.add(i)
        if any(stack):
            ex.add(i)
    return ex


def parse(dat):
    pts = collections.defaultdict(int)
    for line in open(dat, encoding="latin-1"):
        if not line.startswith("C '"):
            continue
        key, cnt = line[3:].rsplit("' ", 1)
        f = dict(kv.split("\x02", 1) for kv in key.split("\x01") if "\x02" in kv)
        page = f.get("page", "")
        if not (page.startswith("v_line") or page.startswith("v_branch")):
            continue
        k = (f["f"], int(f["l"]), f.get("n", ""), page, f.get("o", ""), f.get("h", ""))
        pts[k] += int(cnt)
    return pts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--jobs", type=int, default=2)
    a = ap.parse_args()
    obj = os.path.join(ROOT, "build", "verilator", "obj_cov")
    if a.run:
        if not os.path.exists(os.path.join(obj, "Visp_top")):   # mk/rtl.mk rebuilds it when stale
            subprocess.check_call([os.path.join(ROOT, "tb", "verilator", "build.sh"), obj, "--coverage-line"])
        for f in glob.glob(os.path.join(ROOT, "build", "sim", "cov_*.dat")):
            os.remove(f)
        r = subprocess.call([sys.executable, os.path.join(ROOT, "tb", "verilator", "run_bitexact.py"),
                             "--coverage", "--obj", obj, "--jobs", str(a.jobs)])
        if r != 0:
            print("coverage runs had failures")
    dats = sorted(glob.glob(os.path.join(ROOT, "build", "sim", "cov_*.dat")))
    if not dats:
        write_gate("line_coverage", False, {}, "no coverage data")
        return 1
    outd = os.path.join(ROOT, "reports", "coverage")
    os.makedirs(outd, exist_ok=True)
    merged = os.path.join(ROOT, "build", "sim", "coverage_merged.dat")
    subprocess.call(["verilator_coverage", "--write", merged] + dats, stdout=subprocess.DEVNULL)
    subprocess.call(["verilator_coverage", "--annotate", os.path.join(outd, "annotated"), "--annotate-min", "1", merged],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    pts = parse(merged)
    # aggregate over hierarchy instances: a point is covered if any instance hit it
    agg = collections.defaultdict(int)
    for (f, l, n, page, o, h), c in pts.items():
        agg[(f, l, n, page.split("/")[0], o)] += c
    exc = {}
    per = collections.defaultdict(lambda: [0, 0])
    holes = collections.defaultdict(list)
    for (f, l, n, page, o), c in sorted(agg.items()):
        rel = os.path.relpath(f, ROOT)
        if not rel.startswith("rtl/"):
            continue
        if rel not in exc:
            exc[rel] = excluded_lines(f)
        if l in exc[rel]:
            continue
        per[rel][1] += 1
        if c > 0:
            per[rel][0] += 1
        else:
            holes[rel].append(f"{l}:{o}")
    hit = sum(v[0] for v in per.values())
    tot = sum(v[1] for v in per.values())
    pct = 100.0 * hit / max(tot, 1)
    files = {k: dict(hit=v[0], total=v[1], pct=round(100.0 * v[0] / max(v[1], 1), 2), holes=holes[k])
             for k, v in sorted(per.items())}
    with open(os.path.join(outd, "line_coverage.json"), "w") as fp:
        json.dump(dict(pct=round(pct, 2), hit=hit, total=tot, runs=len(dats), files=files), fp, indent=1)
    lines = [f"rtl/ line coverage: {hit}/{tot} points = {pct:.2f} % over {len(dats)} runs"]
    for k, v in files.items():
        lines.append(f"  {k:<24} {v['hit']:>4}/{v['total']:<4} {v['pct']:6.2f} %  holes: {' '.join(v['holes'][:12])}")
    txt = "\n".join(lines)
    print(txt)
    with open(os.path.join(outd, "line_coverage.txt"), "w") as fp:
        fp.write(txt + "\n")
    write_gate("line_coverage", pct >= TARGET, dict(pct=round(pct, 2), hit=hit, total=tot, target=TARGET,
               runs=len(dats), per_file={k: v["pct"] for k, v in files.items()},
               holes={k: v["holes"] for k, v in files.items() if v["holes"]}),
               f"{pct:.2f} % of rtl/ line-coverage points (target {TARGET} %)")
    return 0 if pct >= TARGET else 1


if __name__ == "__main__":
    sys.exit(main())
