#!/usr/bin/env python3
"""Coverage run of dtof_top (Verilator --coverage-line --coverage-toggle build).

Runs a representative subset (all directed cases with seeds 0 and 1, plus a few data cases with the
stall-heavy seed 2), merges the coverage databases, annotates the sources into
reports/coverage/annotated/, writes reports/coverage/coverage.info (lcov), reports/coverage/summary.md
and reports/json/coverage.json. Line coverage = Verilator line + branch points; toggle separately.
Exit 1 if the line coverage of rtl/ is below --min-line (default 95).
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import shutil
import subprocess
import sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def parse_dat(path):
    """-> list of (file, line, page_type, name, count)"""
    pts = []
    with open(path, encoding="latin-1") as f:
        for ln in f:
            if not ln.startswith("C '"):
                continue
            body, cnt = ln[3:].rsplit("' ", 1)
            kv = {}
            for item in body.split("\x01"):
                if "\x02" in item:
                    k, v = item.split("\x02", 1)
                    kv[k] = v
            page = kv.get("page", "")
            typ = page.split("/")[0].replace("v_", "")
            pts.append((kv.get("f", ""), int(kv.get("l", 0)), typ, kv.get("o", ""), int(cnt)))
    return pts


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--harness", required=True)
    ap.add_argument("--data", required=True)
    ap.add_argument("--directed", required=True)
    ap.add_argument("--out", default=os.path.join(ROOT, "reports", "coverage"))
    ap.add_argument("--json", default=os.path.join(ROOT, "reports", "json", "coverage.json"))
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--min-line", type=float, default=95.0)
    ap.add_argument("--title", default="dtof_top")
    a = ap.parse_args(argv)
    harness = os.path.abspath(a.harness)
    work = os.path.join(ROOT, "build", "verilator", "cov_run_" + os.path.basename(os.path.normpath(a.out)))
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)

    runs = []
    with open(os.path.join(a.directed, "manifest.json")) as f:
        for c in json.load(f)["cases"]:
            for s in (0, 1):
                runs.append((os.path.join(a.directed, c["name"]), s))
    man = os.path.join(a.data, "manifest.json")
    if os.path.exists(man):
        with open(man) as f:
            dc = json.load(f)["cases"]
        picked = {}
        for c in sorted(dc, key=lambda c: c.get("n_beats", 0)):
            picked.setdefault(c["set"], c)          # smallest case of each set
        for c in picked.values():
            p = c["prefix"] if os.path.isabs(c["prefix"]) else os.path.join(ROOT, c["prefix"])
            runs.append((p, 2))

    def one(i_run):
        i, (base, seed) = i_run
        tag = f"{i:03d}_{os.path.basename(base)}_s{seed}"
        cmd = [harness, "--evt", base + ".evt", "--out", os.path.join(work, tag + ".out"),
               "--hout", os.path.join(work, tag + ".hout"), "--seed", str(seed),
               "--cov", os.path.join(work, tag + ".dat")]
        if os.path.exists(base + ".regs"):
            cmd += ["--regs", base + ".regs"]
        p = subprocess.run(cmd, capture_output=True, text=True)
        return tag, p.returncode, p.stdout + p.stderr

    bad = 0
    with cf.ThreadPoolExecutor(a.jobs) as ex:
        for tag, rc, out in ex.map(one, enumerate(runs)):
            if rc != 0:
                bad += 1
                print(f"coverage run failed: {tag}\n{out[-2000:]}")
    dats = sorted(os.path.join(work, f) for f in os.listdir(work) if f.endswith(".dat"))
    merged = os.path.join(work, "merged.dat")
    subprocess.run(["verilator_coverage", "--write", merged] + dats, check=True, capture_output=True)
    shutil.rmtree(a.out, ignore_errors=True)
    os.makedirs(a.out)
    ann = os.path.join(a.out, "annotated")
    subprocess.run(["verilator_coverage", "--annotate", ann, "--annotate-min", "1", merged], check=True,
                   capture_output=True)
    subprocess.run(["verilator_coverage", "--write-info", os.path.join(a.out, "coverage.info"), merged],
                   check=True, capture_output=True)

    pts = parse_dat(merged)
    rtl = os.path.join(ROOT, "rtl") + os.sep
    per = defaultdict(lambda: defaultdict(lambda: [0, 0]))   # file -> kind -> [hit, total]
    missed = defaultdict(list)
    # a source line counts once per instance hierarchy; aggregate points as Verilator does
    for f, l, typ, name, cnt in pts:
        if not f.startswith(rtl):
            continue
        kind = "line" if typ in ("line", "branch") else typ
        rel = os.path.relpath(f, ROOT)
        per[rel][kind][1] += 1
        if cnt > 0:
            per[rel][kind][0] += 1
        elif kind == "line":
            missed[rel].append(f"{l} ({name})")
    tot = defaultdict(lambda: [0, 0])
    for f in per:
        for k, (h, t) in per[f].items():
            tot[k][0] += h
            tot[k][1] += t

    def pct(h, t):
        return 100.0 * h / t if t else 100.0

    line_pct = pct(*tot["line"])
    tog_pct = pct(*tot["toggle"])
    L = [f"# Coverage: {a.title} (Verilator line + toggle)\n",
         f"Build: `verilator --coverage-line --coverage-toggle` (no SIM_ASSERT). Runs: {len(runs)} "
         f"(all directed cases with seeds 0 and 1, the smallest case of each data set with seed 2 "
         f"= heavy random stalls). Line coverage = Verilator line + branch points. "
         f"Annotated sources: `reports/coverage/annotated/`, lcov: `reports/coverage/coverage.info`.\n",
         f"**rtl/ line coverage: {line_pct:.2f}% ({tot['line'][0]}/{tot['line'][1]}), "
         f"toggle coverage: {tog_pct:.2f}% ({tot['toggle'][0]}/{tot['toggle'][1]})**\n",
         "| file | line+branch | toggle |", "|---|---:|---:|"]
    for f in sorted(per):
        lh, lt = per[f]["line"]
        th, tt = per[f]["toggle"]
        L.append(f"| {f} | {pct(lh, lt):.2f}% ({lh}/{lt}) | {pct(th, tt):.2f}% ({th}/{tt}) |")
    L.append("")
    if any(missed.values()):
        L.append("## Uncovered line/branch points\n")
        for f in sorted(missed):
            L.append(f"- {f}: " + ", ".join(missed[f][:40]))
        L.append("")
    L.append("Toggle coverage counts every bit of every signal (0->1 and 1->0); upper bits of 32-bit "
             "counters, wide configuration registers and products cannot all toggle in a bounded run.\n")
    with open(os.path.join(a.out, "summary.md"), "w") as f:
        f.write("\n".join(L) + "\n")
    os.makedirs(os.path.dirname(a.json), exist_ok=True)
    with open(a.json, "w") as f:
        json.dump(dict(line_pct=round(line_pct, 2), toggle_pct=round(tog_pct, 2),
                       line=tot["line"], toggle=tot["toggle"], runs=len(runs), failed_runs=bad,
                       per_file={k: {kk: vv for kk, vv in v.items()} for k, v in per.items()}), f, indent=1)
    print("\n".join(L))
    if bad:
        return 1
    if line_pct < a.min_line:
        print(f"coverage: line coverage {line_pct:.2f}% below {a.min_line}%")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
