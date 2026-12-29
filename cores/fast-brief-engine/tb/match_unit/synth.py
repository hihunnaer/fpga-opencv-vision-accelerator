#!/usr/bin/env python3
"""Out-of-context ECP5 synthesis + P&R of fbe_match (Hamming matcher).

  yosys syn/match_only.ys             (top syn/match_syn_wrap.sv, all I/O registered)
  nextpnr-ecp5 --85k --package CABGA381 --speed {6,8} --freq 75 --timing-allow-fail
Report: build/reports/match_synth.json  {yosys cells, LUT4/FF/DP16KD, per-speed Fmax, util}

usage: python3 tb/match_unit/synth.py [--speeds 6 8] [--parallel 1] [--skip-yosys]
"""
import argparse
import json
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
OUT = os.path.join(ROOT, "build", "match_syn")
REPORT = os.path.join(ROOT, "build", "reports", "match_synth.json")
YCELLS = ["LUT4", "TRELLIS_FF", "CCU2C", "PFUMX", "L6MUX21", "DP16KD", "MULT18X18D",
          "TRELLIS_DPR16X4"]


def yosys():
    t0 = time.time()
    r = subprocess.run(["yosys", "-q", "-l", os.path.join(OUT, "yosys.log"), "syn/match_only.ys"],
                       cwd=ROOT, capture_output=True, text=True)
    if r.returncode:
        raise SystemExit("yosys failed:\n" + r.stdout[-3000:] + r.stderr[-3000:])
    txt = open(os.path.join(OUT, "stat.txt")).read()
    last = txt.split("Number of cells:")[-1]
    cells = {}
    for c in YCELLS:
        m = re.search(r"^\s+" + re.escape(c) + r"\s+(\d+)\s*$", last, re.M)
        cells[c] = int(m.group(1)) if m else 0
    return cells, round(time.time() - t0, 1)


def pnr(speed, freq, seed):
    t0 = time.time()
    log = os.path.join(OUT, f"pnr_s{speed}.log")
    rep = os.path.join(OUT, f"pnr_s{speed}.json")
    cmd = ["nextpnr-ecp5", "--85k", "--package", "CABGA381", "--speed", str(speed),
           "--freq", str(freq), "--timing-allow-fail", "--seed", str(seed),
           "--json", os.path.join(OUT, "match_only.json"), "--report", rep, "--log", log, "-q"]
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    res = {"speed": speed, "rc": r.returncode, "seconds": round(time.time() - t0)}
    if os.path.exists(rep):
        j = json.load(open(rep))
        res["util"] = {k: v for k, v in j.get("utilization", {}).items()
                       if k in ("TRELLIS_COMB", "TRELLIS_FF", "TRELLIS_SLICE", "DP16KD",
                                "TRELLIS_IO", "DCCA")}
        fm = j.get("fmax", {})
        if fm:
            res["fmax_mhz"] = round(min(v.get("achieved", 0) for v in fm.values()), 2)
    if os.path.exists(log):
        txt = open(log, errors="replace").read()
        ms = re.findall(r"Max frequency for clock\s+'([^']+)':\s+([\d.]+) MHz \((PASS|FAIL)", txt)
        if ms:
            res["timing_75mhz"] = ms[-1][2]
            res.setdefault("fmax_mhz", float(ms[-1][1]))
        cp = re.findall(r"Critical path report for clock.*?\n((?:Info:.*\n)+)", txt)
        if cp:
            lines = [ln for ln in cp[-1].splitlines() if "Net" in ln or "Source" in ln or "Sink" in ln]
            res["critical_path_head"] = [ln.replace("Info:", "").strip() for ln in lines[:3]] + \
                                        [ln.replace("Info:", "").strip() for ln in lines[-2:]]
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--speeds", nargs="*", type=int, default=[6, 8])
    ap.add_argument("--freq", type=float, default=75)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--parallel", type=int, default=1)
    ap.add_argument("--skip-yosys", action="store_true")
    a = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    rep = {"dut": "fbe_match MAX_REF=512 LANES=8 OFIFO_DEPTH=16 (wrapper: syn/match_syn_wrap.sv, "
                  "all I/O registered)",
           "tool": {"yosys": subprocess.run(["yosys", "-V"], capture_output=True, text=True).stdout.strip(),
                    "nextpnr": "nextpnr-ecp5 0.6"},
           "device": "LFE5U-85F CABGA381", "target_mhz": a.freq}
    if a.skip_yosys and os.path.exists(REPORT):
        old = json.load(open(REPORT))
        rep["yosys_cells"], rep["yosys_seconds"] = old.get("yosys_cells"), old.get("yosys_seconds")
    else:
        rep["yosys_cells"], rep["yosys_seconds"] = yosys()
    with ThreadPoolExecutor(max_workers=max(1, a.parallel)) as ex:
        rs = list(ex.map(lambda g: pnr(g, a.freq, a.seed), a.speeds))
    rep["pnr"] = {str(r["speed"]): r for r in rs}
    c = rep["yosys_cells"]
    rep["summary"] = {"LUT4": c["LUT4"], "FF": c["TRELLIS_FF"], "CCU2C": c["CCU2C"],
                      "DP16KD": c["DP16KD"], "TRELLIS_DPR16X4": c["TRELLIS_DPR16X4"],
                      "fmax_mhz": {k: v.get("fmax_mhz") for k, v in rep["pnr"].items()}}
    os.makedirs(os.path.dirname(REPORT), exist_ok=True)
    json.dump(rep, open(REPORT, "w"), indent=1)
    print(json.dumps(rep["summary"], indent=1))


if __name__ == "__main__":
    main()
