#!/usr/bin/env python3
"""Byte-compare RTL outputs against the golden model.

For every <case>.exp found (or given), compares <case>.s<seed>.out vs .exp and
<case>.s<seed>.hout vs .hexp for each requested seed. On a mismatch, prints the first differing
pixel decoded (valid/conf/depth/TUSER/TLAST) together with the golden intermediate values
(k, y0, ym1, yp1, bg, diff, frac) recomputed from <case>.evt/.regs.

usage: compare.py [--seeds 0,1,2] [--log2b-max 10] [--json out.json] case_base ...
       (case_base = path without extension, e.g. build/data/set1/case0)
Exit status 1 on any mismatch or missing file.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "golden"))


def dec(w):
    w = int(w)
    return (f"valid={(w >> 31) & 1} conf={(w >> 16) & 0xFF} depth={w & 0xFFFF} "
            f"tuser={(w >> 32) & 1} tlast={(w >> 33) & 1}")


def golden_detail(base, pix, log2b_max):
    import dtof_ref
    evt = np.fromfile(base + ".evt", dtype="<u2")
    regs = base + ".regs"
    res = dtof_ref.run(evt, dtof_ref.parse_regs(regs if os.path.exists(regs) else None), log2b_max,
                       keep_detail=True)
    for d in res.detail:
        if d["p0"] <= pix < d["p1"]:
            i = pix - d["p0"]
            e = d["eff"]
            keys = ("k", "y0", "ym1", "yp1", "bg", "diff", "frac", "depth", "conf", "valid")
            s = " ".join(f"{k}={int(d[k][i])}" for k in keys)
            return (f"golden: frame-segment pixels [{d['p0']},{d['p1']}) idx {i}: {s} PC={int(d['PC'][i])}"
                    f" | L={e.L} h={e.h} T_DET={e.T_DET} MM={e.MM} OFF={e.OFF} CS={e.CS} W={e.W} DBG={e.DBG}")
    return "golden: pixel beyond expected stream"


def compare_pair(exp_path, out_path, dtype):
    if not os.path.exists(out_path):
        return dict(ok=False, error="missing output", n=0)
    if not os.path.exists(exp_path):
        return dict(ok=False, error="missing expected", n=0)
    e = np.fromfile(exp_path, dtype=dtype)
    o = np.fromfile(out_path, dtype=dtype)
    n = min(len(e), len(o))
    neq = np.flatnonzero(e[:n] != o[:n])
    first = int(neq[0]) if len(neq) else (n if len(e) != len(o) else -1)
    ok = (len(e) == len(o)) and len(neq) == 0
    return dict(ok=ok, n=int(len(e)), n_out=int(len(o)), mismatches=int(len(neq)) + abs(len(e) - len(o)),
                first=first, e=e, o=o)


def compare_case(base, seeds, log2b_max, verbose=True):
    rows = []
    for s in seeds:
        r = compare_pair(base + ".exp", f"{base}.s{s}.out", "<u8")
        h = compare_pair(base + ".hexp", f"{base}.s{s}.hout", "<u4")
        ok = r["ok"] and h["ok"]
        row = dict(case=base, seed=s, ok=ok, pixels=r.get("n", 0), hist_beats=h.get("n", 0),
                   mismatches=r.get("mismatches", 1 if not r["ok"] else 0),
                   hist_mismatches=h.get("mismatches", 1 if not h["ok"] else 0))
        if not ok and verbose:
            print(f"MISMATCH {base} seed {s}")
            if "error" in r:
                print(f"  depth: {r['error']}")
            elif not r["ok"]:
                i = r["first"]
                print(f"  depth: {r['mismatches']} mismatching words (exp {r['n']}, got {r['n_out']}); "
                      f"first at pixel {i}")
                if i < r["n"]:
                    print(f"    expected {dec(r['e'][i])}")
                if i < r["n_out"]:
                    print(f"    got      {dec(r['o'][i])}")
                if i < r["n"]:
                    print("    " + golden_detail(base, i, log2b_max))
            if "error" in h:
                print(f"  hist: {h['error']}")
            elif not h["ok"]:
                i = h["first"]
                print(f"  hist: {h['mismatches']} mismatching beats (exp {h['n']}, got {h['n_out']}); first at {i}")
                if i < h["n"]:
                    print(f"    expected 0x{int(h['e'][i]):05x}")
                if i < h["n_out"]:
                    print(f"    got      0x{int(h['o'][i]):05x}")
        rows.append(row)
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("cases", nargs="+")
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--log2b-max", type=int, default=10)
    ap.add_argument("--json")
    a = ap.parse_args(argv)
    seeds = [int(x) for x in a.seeds.split(",")]
    rows = []
    for c in a.cases:
        base = c[:-4] if c.endswith(".evt") or c.endswith(".exp") else c
        rows += compare_case(base, seeds, a.log2b_max)
    bad = [r for r in rows if not r["ok"]]
    print(f"compare: {len(rows)} runs, {sum(r['pixels'] for r in rows)} pixels, "
          f"{sum(r['mismatches'] for r in rows)} depth mismatches, "
          f"{sum(r['hist_mismatches'] for r in rows)} hist mismatches, {len(bad)} failing runs")
    if a.json:
        with open(a.json, "w") as f:
            json.dump(rows, f, indent=1)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
