#!/usr/bin/env python3
"""Directed unit-level run of cca_core (tb/core/core_tb.cpp) on a pre-built executable, vs golden/ccl_model.py.

Same stimulus and checks as tb/core/run_core.py (exact blob order, labels_used, overflow, blob_count, frame_id,
STALL_CYCLES), but the Verilator executable (built from any cca_core netlist) and the work directory are
arguments, so the mutation runner can point it at a mutant build.

Usage: run_core_mut.py --exe build/mutation/m3/core/Vcca_core --workdir build/mutation/m3 [--n 200] [--seed 1]
       [--max-labels 256] [--timeout 120]
Exit 0 = pass, 1 = mismatch, 3 = TB timeout (core_tb idle watchdog), 4 = wall timeout, 5 = crash/parse error.
"""
import argparse, os, subprocess, sys
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from golden import ccl_model as M, stimgen as G  # noqa: E402


def frames_for(n, seed):
    rng = np.random.default_rng(seed)
    frames, names = [], list(G.SHAPES)
    for i in range(n):
        h, w = int(rng.integers(1, 65)), int(rng.integers(1, 65))
        if i % 7 == 0:
            h, w = int(rng.integers(1, 5)), int(rng.integers(1, 5))
        m = G.shape(names[i % len(names)], h, w, seed * 100000 + i)
        ma = int(rng.integers(0, 6)) if i % 3 == 0 else 0
        frames.append((m, ma))
    return frames


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", required=True)
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--max-labels", type=int, default=256)
    ap.add_argument("--timeout", type=float, default=120)
    a = ap.parse_args()
    frames = frames_for(a.n, a.seed)
    inp = os.path.join(a.workdir, f"core_in_{a.seed}.txt")
    out = os.path.join(a.workdir, f"core_out_{a.seed}.txt")
    with open(inp, "w") as f:
        for m, ma in frames:
            h, w = m.shape
            f.write(f"{w} {h} {ma} -1\n" + "".join(map(str, m.ravel().tolist())) + "\n")
    try:
        r = subprocess.run([a.exe, inp, out, str(a.seed)], capture_output=True, text=True, timeout=a.timeout)
    except subprocess.TimeoutExpired:
        print("core unit: WALL TIMEOUT")
        return 4
    if r.returncode == 3 or "TIMEOUT" in r.stderr:
        print("core unit: TB TIMEOUT (no record-stream progress)")
        return 3
    if r.returncode != 0:
        print(f"core unit: CRASH rc={r.returncode} {r.stderr[-300:]}")
        return 5
    res, cur = [], None
    try:
        for line in open(out):
            p = line.split()
            if p[0] == "F":
                cur = {"fid": int(p[1]), "bc": int(p[2]), "lu": int(p[3]), "ovf": int(p[4]), "ab": int(p[5]),
                       "stall": int(p[6]), "blobs": []}
                res.append(cur)
            else:
                cur["blobs"].append(tuple(int(v) for v in p[1:]))
    except Exception as e:  # malformed output (e.g. a marker group shorter than 2 beats)
        print(f"core unit: PARSE ERROR {e}")
        return 1
    bad = stall_bad = 0
    for i, ((m, ma), r_) in enumerate(zip(frames, res)):
        e = M.ccl_stream(m, max_labels=a.max_labels, min_area=ma)
        ok = (r_["blobs"] == [tuple(b) for b in e["blobs"]] and r_["lu"] == e["labels_used"]
              and r_["ovf"] == int(e["overflow"]) and r_["bc"] == len(e["blobs"]) and r_["fid"] == i % 256)
        if not ok:
            bad += 1
            if bad < 4:
                print("MISMATCH frame", i, m.shape, {k: r_[k] for k in ("fid", "bc", "lu", "ovf")},
                      {k: e[k] for k in ("labels_used", "overflow")})
        if r_["stall"] != e["stall_cycles"]:
            stall_bad += 1
            if stall_bad < 4:
                print("STALL MISMATCH frame", i, m.shape, r_["stall"], e["stall_cycles"])
    if len(res) != len(frames):
        bad += 1
    print(f"core unit: frames={len(res)} mismatches={bad} stall_mismatches={stall_bad}")
    return 1 if (bad or stall_bad) else 0


if __name__ == "__main__":
    sys.exit(main())
