#!/usr/bin/env python3
"""Parse Yosys / nextpnr-ecp5 outputs of syn/synth_ecp5.sh into build/reports/synth.{json,md}."""
import argparse
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
YCELLS = ["LUT4", "TRELLIS_FF", "CCU2C", "PFUMX", "L6MUX21", "DP16KD", "MULT18X18D",
          "TRELLIS_DPR16X4"]


def yosys_stats(d, b):
    p = os.path.join(d, "stat.txt")
    if not os.path.exists(p):
        p = os.path.join(d, "yosys.log")
    if not os.path.exists(p):
        return None
    txt = open(p, errors="replace").read()
    # take the last stat block (top-level / design totals)
    blocks = txt.split("Number of cells:")
    if len(blocks) < 2:
        return None
    last = blocks[-1]
    out = {}
    for c in YCELLS:
        m = re.search(r"^\s+" + re.escape(c) + r"\s+(\d+)\s*$", last, re.M)
        out[c] = int(m.group(1)) if m else 0
    return out


def pnr_stats(d, g):
    r = {"speed": g}
    rcp = os.path.join(d, f"pnr_s{g}.rc")
    if not os.path.exists(rcp):
        return None
    r["rc"] = int(open(rcp).read().strip() or 1)
    sec = os.path.join(d, f"pnr_s{g}.sec")
    r["seconds"] = int(open(sec).read().strip()) if os.path.exists(sec) else None
    rep = os.path.join(d, f"pnr_s{g}.json")
    if os.path.exists(rep):
        try:
            j = json.load(open(rep))
            util = j.get("utilization", {})
            r["util"] = {k: {"used": v.get("used"), "available": v.get("available")}
                         for k, v in util.items()
                         if k in ("TRELLIS_COMB", "TRELLIS_FF", "TRELLIS_SLICE", "DP16KD",
                                  "MULT18X18D", "TRELLIS_IO", "DCCA")}
            fm = j.get("fmax", {})
            if fm:
                r["fmax_mhz"] = min(v.get("achieved", 0) for v in fm.values())
                r["fmax_by_clock"] = {k: v.get("achieved") for k, v in fm.items()}
        except Exception as e:
            r["report_error"] = str(e)
    log = os.path.join(d, f"pnr_s{g}.log")
    if os.path.exists(log):
        txt = open(log, errors="replace").read()
        ms = re.findall(r"Max frequency for clock\s+'([^']+)':\s+([\d.]+) MHz \((PASS|FAIL) at ([\d.]+) MHz\)", txt)
        if ms:
            r.setdefault("fmax_mhz", min(float(m[1]) for m in ms[-len(set(x[0] for x in ms)):]))
            r["timing"] = "PASS" if all(m[2] == "PASS" for m in ms[-len(set(x[0] for x in ms)):]) else "FAIL"
        if "ERROR" in txt:
            e = re.findall(r"ERROR:.*", txt)
            r["error"] = e[-1][:300] if e else "ERROR"
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=os.path.join(ROOT, "build", "syn"))
    ap.add_argument("--freq", type=float, default=75)
    ap.add_argument("--builds", nargs="*", default=None)
    ap.add_argument("--brief-param", default="none")
    ap.add_argument("--top-fast", default="n/a")
    ap.add_argument("--out", default=os.path.join(ROOT, "build", "reports", "synth"))
    a = ap.parse_args()
    builds = a.builds or sorted(x for x in os.listdir(a.dir) if os.path.isdir(os.path.join(a.dir, x)))
    res = {"tool": {"yosys": "0.33 (apt)", "nextpnr": "nextpnr-ecp5 0.6 (apt)"},
           "device": "LFE5U-85F CABGA381", "target_mhz": a.freq,
           "fast_only_top": a.top_fast, "brief_disable_param": a.brief_param, "builds": {}}
    for b in builds:
        d = os.path.join(a.dir, b)
        if not os.path.isdir(d):
            continue
        yrc = open(os.path.join(d, "yosys.rc")).read().strip() if os.path.exists(os.path.join(d, "yosys.rc")) else "?"
        e = {"yosys_rc": yrc, "yosys_cells": yosys_stats(d, b), "pnr": {}}
        for g in (6, 7, 8):
            s = pnr_stats(d, g)
            if s:
                e["pnr"][str(g)] = s
        res["builds"][b] = e
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    json.dump(res, open(a.out + ".json", "w"), indent=1)

    L = ["# ECP5 synthesis / P&R results", "",
         f"Yosys 0.33 `synth_ecp5`, nextpnr-ecp5 0.6, LFE5U-85F CABGA381, target {a.freq:g} MHz, "
         f"single seed. FAST-only build top: `{a.top_fast}` (BRIEF-disable parameter on fbe_top: "
         f"{a.brief_param}). FAST-only runs are a timing **gate** (no `--timing-allow-fail`); "
         "full builds are exploratory (`--timing-allow-fail`).", "",
         "| build | LUT4 | TRELLIS_COMB (P&R) | TRELLIS_FF | CCU2C | DP16KD | MULT18X18D | Fmax -6 (MHz) | Fmax -8 (MHz) | P&R status |",
         "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for b, e in res["builds"].items():
        c = e["yosys_cells"] or {}
        f = {}
        st = []
        for g in ("6", "8"):
            p = e["pnr"].get(g)
            if p:
                f[g] = f"{p['fmax_mhz']:.1f}" if p.get("fmax_mhz") else "-"
                st.append(f"-{g}: rc={p['rc']}" + (f" {p.get('timing')}" if p.get("timing") else ""))
            else:
                f[g] = "n/a"
        comb = next((p["util"]["TRELLIS_COMB"]["used"] for p in e["pnr"].values()
                     if p.get("util", {}).get("TRELLIS_COMB")), "-")
        status = ", ".join(st) if st else f"yosys rc={e['yosys_rc']}"
        L.append(f"| {b} | {c.get('LUT4', '-')} | {comb} | {c.get('TRELLIS_FF', '-')} | {c.get('CCU2C', '-')} | "
                 f"{c.get('DP16KD', '-')} | {c.get('MULT18X18D', '-')} | {f['6']} | {f['8']} | {status} |")
    L += ["", "Cell counts are post-synthesis (Yosys `stat`); P&R utilisation (TRELLIS_COMB/FF, "
          "DP16KD) is in synth.json; TRELLIS_COMB counts LUT4s plus carry/packing halves after P&R. Fmax is nextpnr's estimate for the worst clock at the given seed.", ""]
    open(a.out + ".md", "w").write("\n".join(L))
    print("\n".join(L))


if __name__ == "__main__":
    main()
