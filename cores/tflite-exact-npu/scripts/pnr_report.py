"""Parse nextpnr logs -> reports/ppa.md + reports/pnr/pnr.json. Exit 1 if the gate frequency fails on any seed."""
import json
import os
import re
import statistics
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
gate, target = int(sys.argv[1]), int(sys.argv[2])
seeds = sys.argv[3:]


def parse(f, s):
    log = os.path.join(ROOT, "reports", "pnr", f"nextpnr_{f}MHz_seed{s}.log")
    txt = open(log).read() if os.path.exists(log) else ""
    fm = re.findall(r"Max frequency for clock\s+'[^']*':\s*([\d.]+) MHz", txt)
    util = {}
    for name in ("TRELLIS_COMB", "TRELLIS_FF", "MULT18X18D", "DP16KD", "TRELLIS_SLICE", "TRELLIS_IO"):
        m = re.findall(rf"{name}:\s+(\d+)/\s*(\d+)", txt)
        if m:
            util[name] = [int(m[-1][0]), int(m[-1][1])]
    rcf = os.path.join(ROOT, "build", "pnr", f"rc_{f}_{s}")
    rc = int(open(rcf).read().strip()) if os.path.exists(rcf) else -1
    return dict(fmax=float(fm[-1]) if fm else None, rc=rc, util=util)


res = {f"{f}": {s: parse(f, s) for s in seeds} for f in (gate, target)}
g = res[str(gate)]
gate_ok = all(v["rc"] == 0 and v["fmax"] and v["fmax"] >= gate for v in g.values())
fm_t = [v["fmax"] for v in res[str(target)].values() if v["fmax"]]
fm_g = [v["fmax"] for v in g.values() if v["fmax"]]
util = next((v["util"] for v in g.values() if v["util"]), {})
summary = dict(variant=os.environ.get('VARIANT', 'B'), gate_mhz=gate, target_mhz=target, gate_pass=gate_ok, seeds=seeds, runs=res,
               fmax_gate_max=max(fm_g) if fm_g else None, fmax_gate_median=statistics.median(fm_g) if fm_g else None,
               fmax_target_max=max(fm_t) if fm_t else None,
               fmax_target_median=statistics.median(fm_t) if fm_t else None, util=util)
json.dump(summary, open(os.path.join(ROOT, "reports", "pnr", "pnr.json"), "w"), indent=1)
with open(os.path.join(ROOT, "reports", "ppa.md"), "w") as f:
    f.write(f"# PPA — array Variant {os.environ.get('VARIANT', 'B')}, LFE5U-85F-6 CABGA381 (yosys 0.33 synth_ecp5 + nextpnr-ecp5 0.6)\n\n")
    f.write("| run | seed | exit code | Max frequency (last report line) |\n|---|---|---|---|\n")
    for fr, runs in res.items():
        for s, v in runs.items():
            tag = "gate (no --timing-allow-fail)" if fr == str(gate) else "target (--timing-allow-fail)"
            f.write(f"| {fr} MHz {tag} | {s} | {v['rc']} | {v['fmax']} MHz |\n")
    f.write(f"\nGate {gate} MHz on all seeds: **{'PASS' if gate_ok else 'FAIL'}**. "
            f"{target} MHz attempt: max {summary['fmax_target_max']} MHz, median {summary['fmax_target_median']} MHz.\n\n")
    f.write("| resource | used | available |\n|---|---|---|\n")
    for k, (u, a) in util.items():
        f.write(f"| {k} | {u} | {a} |\n")
print(json.dumps({k: summary[k] for k in ("gate_pass", "fmax_gate_median", "fmax_target_max", "fmax_target_median", "util")}))
sys.exit(0 if gate_ok else 1)
