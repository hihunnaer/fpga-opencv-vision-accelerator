"""Coverage closure: merge the cocotb-coverage YAML exports of all seeded runs, write the functional coverage
report, the closure curves (coverage % vs frames per strategy) and the pyuvm results summary.

Inputs : reports/coverage/runs/<Test>_s<seed>.{yml,json,_curve.csv}
Outputs: reports/coverage/merged.yml, functional.txt, functional.json, closure_curve.csv, closure_curve.png,
         reports/pyuvm.json
Exit status 1 if merged coverage < 100 % (over non-excluded bins) or any run has mismatches.
"""
from __future__ import annotations

import csv
import glob
import json
import logging
import os
import sys

import yaml
from cocotb_coverage.coverage import merge_coverage

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from ccl_coverage import EXCLUDED  # noqa: E402

ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
COV = os.path.join(ROOT, "reports", "coverage")
RUNS = os.path.join(COV, "runs")
STRATEGY = {"RandomTest": "pure random", "ConstrainedTest": "constrained-random", "DirectedTest": "directed"}
COLORS = {"RandomTest": "#257de0", "ConstrainedTest": "#f47230", "DirectedTest": "#00b894"}  # palette slots 1-3


def main():
    ymls = sorted(glob.glob(f"{RUNS}/*_s*.yml"))
    if not ymls:
        print("no runs found in", RUNS)
        return 1
    merged = f"{COV}/merged.yml"
    merge_coverage(logging.getLogger("closure").info, merged, *ymls)
    db = yaml.safe_load(open(merged))

    # ---------------- functional.txt / .json
    leaves = {k: v for k, v in db.items() if "bins:_hits" in v}
    tot_bins = sum(len(v["bins:_hits"]) for v in leaves.values())
    hit_bins = sum(sum(1 for h in v["bins:_hits"].values() if h >= v["at_least"]) for v in leaves.values())
    pct = 100.0 * hit_bins / tot_bins
    runs = [json.load(open(j)) for j in sorted(glob.glob(f"{RUNS}/*_s*.json"))]
    lines = ["ccl_top functional coverage (pyuvm + cocotb-coverage), build MAX_W=64 MAX_LABELS=256",
             f"merged runs: {', '.join(os.path.basename(y)[:-4] for y in ymls)}",
             f"TOTAL: {hit_bins}/{tot_bins} bins = {pct:.2f} %   (excluded bins: {len(EXCLUDED)})", ""]
    for name in sorted(db):
        v = db[name]
        ind = "  " * name.count(".")
        lines.append(f"{ind}{name}: {v['coverage']}/{v['size']} = {v['cover_percentage']} %")
        if name in leaves:
            for b, h in v["bins:_hits"].items():
                mark = "" if h >= v["at_least"] else "   <-- HOLE"
                lines.append(f"{ind}    bin {b!s:<22} hits={h}{mark}")
    lines += ["", "Excluded bins: " + ("none - every bin is reachable and was hit." if not EXCLUDED else "")]
    for b, why in EXCLUDED.items():
        lines.append(f"  {b}: {why}")
    lines += ["", "Notes:",
              "  chain_depth = max find depth in the frame (golden model find_depths); '0' = no chain.",
              "  Depth 3, 4 and 5 are reached by hand-made constructions (tb/pyuvm/seq_lib.py MOTIFS, found by a",
              "  hill-climbing search on the golden model); depth >= 4 is therefore reachable, not excluded.",
              "  backpressure = record-agent TREADY knob active when the frame's marker was accepted.",
              "  size bins are non-exclusive: min = 1xN/Nx1, odd = an odd dimension > 1, max = 64 wide or tall."]
    open(f"{COV}/functional.txt", "w").write("\n".join(lines) + "\n")
    json.dump({"total_pct": round(pct, 2), "bins_hit": hit_bins, "bins_total": tot_bins, "excluded": EXCLUDED,
               "items": db}, open(f"{COV}/functional.json", "w"), indent=1, default=str)

    # ---------------- closure curves
    curves = {}
    for c in sorted(glob.glob(f"{RUNS}/*_curve.csv")):
        stem = os.path.basename(c)[:-len("_curve.csv")]
        rows = list(csv.DictReader(open(c)))
        curves[stem] = [(int(r["frames"]), float(r["coverage_pct"])) for r in rows]
    with open(f"{COV}/closure_curve.csv", "w") as f:
        f.write("run,strategy,frames,coverage_pct\n")
        for stem, pts in curves.items():
            for n, p in pts:
                f.write(f"{stem},{STRATEGY.get(stem.split('_s')[0], '?')},{n},{p}\n")
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(8, 4.8), dpi=130)
    seen = set()
    for stem, pts in curves.items():
        test = stem.split("_s")[0]
        if not pts:
            continue
        xs, ys = zip(*pts)
        fin = [p[-1][1] for k, p in curves.items() if k.split("_s")[0] == test and p]
        lbl = (f"{STRATEGY.get(test, test)} (final {', '.join(f'{v:.1f}' for v in fin)} %)"
               if test not in seen else None)
        seen.add(test)
        ax.plot(xs, ys, color=COLORS.get(test, "#666666"), lw=2, label=lbl)
    ax.axhline(100, color="#bbbbbb", lw=1, ls="--", zorder=0)
    ax.set_xscale("log")
    ax.set_xlim(1, None)
    ax.set_xlabel("frames checked (log scale); one line per seeded run")
    ax.set_ylabel("functional coverage of the whole model (%)")
    ax.set_ylim(0, 103)
    ax.set_title("ccl_top coverage closure by stimulus strategy", loc="left", fontsize=11, color="#191919")
    ax.grid(axis="y", color="#eeeeee")
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    ax.legend(frameon=False, loc="lower right")
    fig.tight_layout()
    fig.savefig(f"{COV}/closure_curve.png")

    # ---------------- reports/pyuvm.json
    tests = []
    for r in runs:
        tests.append({k: r.get(k) for k in ("test", "strategy", "seed", "frames", "frames_ok", "frames_aborted",
                                            "mismatches", "reg_checks", "reg_mismatches", "stall_mismatches",
                                            "blobs_checked", "opencv_checks", "opencv_mismatches", "coverage_pct",
                                            "sim_cycles", "wall_s", "cycles_per_s", "first_errors")})
    summary = {"dut": "ccl_top", "build": {"MAX_W": 64, "MAX_LABELS": 256, "simulator": "Icarus 12",
                                            "framework": "pyuvm 5.0.0 / cocotb 2.1.0 / cocotb-coverage 2.0"},
               "tests": tests,
               "total_frames": sum(t["frames"] for t in tests),
               "total_mismatches": sum(t["mismatches"] for t in tests),
               "merged_coverage_pct": round(pct, 2), "bins_hit": hit_bins, "bins_total": tot_bins,
               "excluded_bins": EXCLUDED,
               "holes": [f"{k}:{b}" for k, v in leaves.items() for b, h in v["bins:_hits"].items()
                         if h < v["at_least"]]}
    json.dump(summary, open(os.path.join(ROOT, "reports", "pyuvm.json"), "w"), indent=1)
    print("\n".join(lines[:3]))
    print(f"total frames {summary['total_frames']}, mismatches {summary['total_mismatches']}")
    return 0 if (pct >= 100.0 and summary["total_mismatches"] == 0) else 1


if __name__ == "__main__":
    sys.exit(main())
