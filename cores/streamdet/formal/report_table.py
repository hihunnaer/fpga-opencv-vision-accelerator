#!/usr/bin/env python3
"""Markdown table of a formal/run_formal.sh summary (build/formal/run/results.tsv), v2.3.

usage: python3 formal/report_table.py [results.tsv] [--variants | --main]
Prints one table row per task (job, task, expected, result, time, first failing assertion, description).
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
args = [a for a in sys.argv[1:] if not a.startswith("--")]
tsv = Path(args[0]) if args else ROOT / "build" / "formal" / "run" / "results.tsv"
rows = [ln.split("\t") for ln in tsv.read_text().splitlines()[1:] if ln.strip()]
if "--variants" in sys.argv:          # v2.3 variant tasks (v2.5 tasks: --v25)
    rows = [r for r in rows if r[6].startswith("[v2.3")]
if "--v25" in sys.argv:
    rows = [r for r in rows if r[6].startswith("[v2.5")]
if "--main" in sys.argv:
    rows = [r for r in rows if not r[6].startswith(("[v2.3", "[v2.5"))]


def t(s):
    if not s.isdigit():
        return s
    v = int(s)
    return f"{v} s" if v < 120 else f"{v} s ({v / 60:.1f} min)"


print("| job | task | expected | result | time | first failing assertion | what |")
print("|---|---|---|---|---|---|---|")
n = {"ok": 0, "bad": 0, "skip": 0}
for job, task, exp, res, sec, loc, desc in rows:
    if res == "SKIPPED":
        n["skip"] += 1
    elif res == exp:
        n["ok"] += 1
    else:
        n["bad"] += 1
    loc = f"`{loc}`" if loc not in ("-", "") else "-"
    print(f"| {job} | `{task}` | {exp} | **{res}** | {t(sec)} | {loc} | {desc} |")
print(f"\n{n['ok']} tasks as expected, {n['bad']} unexpected, {n['skip']} skipped (slow, quick mode).")
