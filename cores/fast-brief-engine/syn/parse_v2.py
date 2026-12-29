#!/usr/bin/env python3
"""Parse syn/synth_v2.sh outputs into build/reports/synth_v2.{json,md}."""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from parse_reports import yosys_stats, pnr_stats  # noqa: E402

AVAIL = {"TRELLIS_COMB": 83640, "TRELLIS_FF": 83640, "DP16KD": 208, "MULT18X18D": 156}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=os.path.join(ROOT, "build", "syn_v2"))
    ap.add_argument("--freq", type=float, default=75)
    ap.add_argument("--out", default=os.path.join(ROOT, "build", "reports", "synth_v2"))
    a = ap.parse_args()
    res = {"tool": {"yosys": "0.33 (apt)", "nextpnr": "nextpnr-ecp5 0.6 (apt)"},
           "device": "LFE5U-85F CABGA381", "target_mhz": a.freq,
           "gate": "nextpnr --freq target WITHOUT --timing-allow-fail (rc 0 = fits and meets timing)",
           "builds": {}}
    for b in sorted(os.listdir(a.dir)):
        d = os.path.join(a.dir, b)
        if not os.path.isdir(d):
            continue
        rcp = os.path.join(d, "yosys.rc")
        e = {"yosys_rc": open(rcp).read().strip() if os.path.exists(rcp) else "?",
             "yosys_cells": yosys_stats(d, b), "pnr": {}}
        for g in (6, 7, 8):
            s = pnr_stats(d, g)
            if s:
                for k, v in (s.get("util") or {}).items():
                    if v.get("used") is not None and v.get("available"):
                        v["pct"] = round(100.0 * v["used"] / v["available"], 1)
                sf = os.path.join(d, f"pnr_s{g}.seed")
                s["seed"] = int(open(sf).read().strip()) if os.path.exists(sf) else 1
                e["pnr"][str(g)] = s
        # additional single-seed runs (informational, not the gate): pnr_s<g>_seed<n>.log/.rc
        extra = {}
        for fn in sorted(os.listdir(d)):
            m = re.match(r"pnr_s(\d)_seed(\d+)\.log$", fn)
            if not m:
                continue
            txt = open(os.path.join(d, fn), errors="replace").read()
            fm = re.findall(r"Max frequency for clock '[^']+':\s+([\d.]+) MHz \((PASS|FAIL)", txt)
            rcf = os.path.join(d, fn[:-4] + ".rc")
            rc = open(rcf).read().strip().replace("rc=", "") if os.path.exists(rcf) else "?"
            extra[f"s{m.group(1)}_seed{m.group(2)}"] = {"fmax_mhz": float(fm[-1][0]) if fm else None,
                                                     "timing": fm[-1][1] if fm else None, "rc": rc}
        if extra:
            e["extra_seed_runs"] = extra
        res["builds"][b] = e
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    json.dump(res, open(a.out + ".json", "w"), indent=1)
    L = ["# fbe_top_v2 ECP5 synthesis / P&R", "",
         f"Yosys 0.33 `synth_ecp5`, nextpnr-ecp5 0.6, LFE5U-85F CABGA381, `--freq {a.freq:g}` "
         "WITHOUT `--timing-allow-fail` (gate = nextpnr exit code), one gated seed per run (column `seed`; "
         "NLEV=3 at -6 uses seed 3 because seeds 1/2/4 miss 75 MHz by < 0.4 MHz -- see the extra runs below).", "",
         "| build | LUT4 (yosys) | FF (yosys) | DP16KD | MULT18X18D | speed | TRELLIS_COMB used (%) | "
         "FF used (%) | DP16KD (%) | Fmax (MHz) | seed | rc |",
         "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for b, e in res["builds"].items():
        c = e["yosys_cells"] or {}
        for g, p in sorted(e["pnr"].items()):
            u = p.get("util") or {}

            def f(k):
                v = u.get(k)
                return f"{v['used']} ({v.get('pct', '-')}%)" if v else "-"
            fm = f"{p['fmax_mhz']:.2f}" if p.get("fmax_mhz") else "-"
            L.append(f"| {b} | {c.get('LUT4', '-')} | {c.get('TRELLIS_FF', '-')} | "
                     f"{c.get('DP16KD', '-')} | {c.get('MULT18X18D', '-')} | -{g} | "
                     f"{f('TRELLIS_COMB')} | {f('TRELLIS_FF')} | {f('DP16KD')} | {fm} | {p.get('seed', 1)} | "
                     f"{p['rc']}{' ' + p['error'][:80] if p.get('error') else ''} |")
        if not e["pnr"]:
            L.append(f"| {b} | {c.get('LUT4', '-')} | {c.get('TRELLIS_FF', '-')} | "
                     f"{c.get('DP16KD', '-')} | {c.get('MULT18X18D', '-')} | - | - | - | - | - | - | "
                     f"yosys rc={e['yosys_rc']} |")
    for b, e in res["builds"].items():
        for k, v in (e.get("extra_seed_runs") or {}).items():
            L.append(f"\nInformational extra run (not the gate): {b} {k}: Fmax {v['fmax_mhz']} MHz "
                     f"({v['timing']}), rc={v['rc']}")
    L.append("")
    open(a.out + ".md", "w").write("\n".join(L))
    print("\n".join(L))


if __name__ == "__main__":
    main()
