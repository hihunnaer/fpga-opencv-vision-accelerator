#!/usr/bin/env python3
"""Parse syn/bfm_synth.sh outputs into build/reports/bfm_synth.{json,md}."""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from parse_reports import yosys_stats, pnr_stats  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=os.path.join(ROOT, "build", "syn_bfm"))
    ap.add_argument("--freq", type=float, default=75)
    ap.add_argument("--out", default=os.path.join(ROOT, "build", "reports", "bfm_synth"))
    a = ap.parse_args()
    res = {"dut": "fbe_bfm (MAX_T = MAX_Q = 1024, OFIFO_DEPTH 16) in syn/bfm_syn_wrap.sv (all I/O registered)",
           "tool": {"yosys": "0.33 (apt)", "nextpnr": "nextpnr-ecp5 0.6 (apt)"},
           "device": "LFE5U-85F CABGA381", "target_mhz": a.freq,
           "gate": "nextpnr --freq target WITHOUT --timing-allow-fail (rc 0 = fits and meets timing)",
           "builds": {}}
    for b in sorted(os.listdir(a.dir)) if os.path.isdir(a.dir) else []:
        d = os.path.join(a.dir, b)
        if not os.path.isdir(d):
            continue
        rcp = os.path.join(d, "yosys.rc")
        e = {"lanes": int(b.split("_l")[-1]) if "_l" in b else None,
             "yosys_rc": open(rcp).read().strip() if os.path.exists(rcp) else "?",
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
        res["builds"][b] = e
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    json.dump(res, open(a.out + ".json", "w"), indent=1)
    L = ["# fbe_bfm (v3 matcher engine) ECP5 synthesis / P&R", "",
         f"Yosys 0.33 `synth_ecp5`, nextpnr-ecp5 0.6, LFE5U-85F CABGA381, `--freq {a.freq:g}` WITHOUT "
         "`--timing-allow-fail` (gate = nextpnr exit code), nextpnr seed 1. Registered wrapper "
         "`syn/bfm_syn_wrap.sv` (out of context: I/O register-to-register).", "",
         "| build | LANES | LUT4 (yosys) | FF (yosys) | DP16KD | MULT18X18D | speed | TRELLIS_COMB used (%) | "
         "FF used (%) | DP16KD (%) | Fmax (MHz) | P&R s | rc |",
         "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for b, e in res["builds"].items():
        c = e["yosys_cells"] or {}
        for g, p in sorted(e["pnr"].items()):
            u = p.get("util") or {}

            def f(k):
                v = u.get(k)
                return f"{v['used']} ({v.get('pct', '-')}%)" if v else "-"
            fm = f"{p['fmax_mhz']:.2f}" if p.get("fmax_mhz") else "-"
            L.append(f"| {b} | {e['lanes']} | {c.get('LUT4', '-')} | {c.get('TRELLIS_FF', '-')} | {c.get('DP16KD', '-')} | "
                     f"{c.get('MULT18X18D', '-')} | -{g} | {f('TRELLIS_COMB')} | {f('TRELLIS_FF')} | {f('DP16KD')} | "
                     f"{fm} | {p.get('seconds', '-')} | {p['rc']} |")
    open(a.out + ".md", "w").write("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    main()
