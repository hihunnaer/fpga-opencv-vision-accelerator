#!/usr/bin/env python3
"""Exhaustive Verilator sweep: every binary WxH frame (2^(W*H) frames) through ccl_top, back-to-back
without reset, each compared in-process with the C++ BFS oracle (harness.cpp --exhaustive).

Splits the index range over --procs processes, aggregates the RESULT lines and merges the outcome into
reports/exhaustive.json (keyed "WxH"); reports/exhaustive.md is regenerated from the JSON.

    python scripts/exhaustive.py 4 4
    python scripts/exhaustive.py 5 5 --procs 4 --build build/vl_product
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RES_RE = re.compile(r"^RESULT (.*)$", re.M)


def parse_result(text):
    m = RES_RE.findall(text)
    if not m:
        return None
    out = {}
    for kv in m[-1].split():
        if "=" in kv:
            k, v = kv.split("=", 1)
            try:
                out[k] = float(v) if "." in v else int(v)
            except ValueError:
                out[k] = v
        else:
            out["flag_" + kv] = True
    return out


def write_md(data, path):
    lines = ["# Exhaustive frame sweep (Verilator, ccl_top vs C++ BFS oracle)", "",
             "Every binary WxH frame (MASK_MODE=1, pixel p = bit p of the frame index, raster order, LSB first),",
             "streamed back-to-back without reset; each EOF marker is checked for blob multiset == BFS oracle,",
             "labels_used/overflow == allocation count, blob_count == #records, frame_id mod 256;",
             "FRAME_COUNT/BLOB_COUNT/LABELS_USED/STATUS registers are checked at the end of each process.", "",
             "| size | frames | mismatches | errors | blobs | cycles | cycles/frame | wall s | frames/s | procs | build | status |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    def _size(k):
        w, h = k.split(" ")[0].split("x")[:2]
        return int(w) * int("".join(ch for ch in h if ch.isdigit()) or 0)
    for key in sorted(data, key=lambda k: (_size(k), k)):
        d = data[key]
        lines.append(f"| {key} | {d['frames']:,} | {d['mismatches']} | {d['errors']} | {d['blobs']:,} | "
                     f"{d['cycles']:,} | {d['cycles'] / max(1, d['frames']):.1f} | {d['wall_s']:.1f} | "
                     f"{d['frames_per_s']:,.0f} | {d['procs']} | {d['build']} | {'PASS' if d['pass'] else 'FAIL'} |")
    fails = [(k, d) for k, d in data.items() if d.get("first_mismatches")]
    for k, d in fails:
        lines += ["", f"## First mismatches {k}", "", "```", *d["first_mismatches"], "```"]
    open(path, "w").write("\n".join(lines) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("w", type=int)
    ap.add_argument("h", type=int)
    ap.add_argument("--procs", type=int, default=4)
    ap.add_argument("--build", default="build/vl_product")
    ap.add_argument("--gap", type=float, default=0.0)
    ap.add_argument("--bp", type=float, default=0.0)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--count", type=int, default=None)
    ap.add_argument("--report", default="reports/exhaustive")
    ap.add_argument("--key", default=None, help="report key (default WxH)")
    a = ap.parse_args()

    exe = os.path.join(ROOT, a.build, "harness")
    if not os.path.exists(exe):
        sys.exit(f"{exe} missing: run make -C tb/verilator product")
    total = 1 << (a.w * a.h)
    count = total - a.start if a.count is None else min(a.count, total - a.start)
    procs = max(1, min(a.procs, count))
    chunk = (count + procs - 1) // procs
    logdir = os.path.join(ROOT, "build", "exhaustive_logs")
    os.makedirs(logdir, exist_ok=True)
    t0 = time.time()
    jobs = []
    for p in range(procs):
        s = a.start + p * chunk
        n = min(chunk, a.start + count - s)
        if n <= 0:
            continue
        log = open(os.path.join(logdir, f"{a.w}x{a.h}_{p}.log"), "w")
        cmd = [exe, "--exhaustive", str(a.w), str(a.h), "--start", str(s), "--count", str(n),
               "--gap", str(a.gap), "--bp", str(a.bp), "--seed", str(a.seed + p), "--max-print", "5"]
        jobs.append((subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT), log, s, n))
    agg = {"frames": 0, "mismatches": 0, "errors": 0, "blobs": 0, "cycles": 0}
    first, ok = [], True
    for proc, log, s, n in jobs:
        rc = proc.wait()
        log.close()
        text = open(log.name).read()
        r = parse_result(text)
        if r is None or rc not in (0, 1) or r.get("flag_FATAL"):
            ok = False
            first.append(f"[{s},{s + n}) rc={rc}: " + (text.strip().splitlines() or ["no output"])[-1])
            if r is None:
                continue
        for k in agg:
            agg[k] += int(r.get(k, 0))
        if r.get("mismatches", 0) or r.get("errors", 0) or rc:
            ok = False
            first += [ln for ln in text.splitlines() if ln.startswith(("MISMATCH", "ERROR", "FATAL", "  "))][:40]
    wall = time.time() - t0
    ok = ok and agg["frames"] == count and agg["mismatches"] == 0 and agg["errors"] == 0
    key = a.key or f"{a.w}x{a.h}"
    entry = {**agg, "total_frames": count, "start": a.start, "wall_s": round(wall, 2),
             "frames_per_s": round(agg["frames"] / wall if wall else 0), "procs": procs,
             "build": a.build, "gap": a.gap, "bp": a.bp, "pass": ok, "first_mismatches": first[:60]}
    jpath = os.path.join(ROOT, a.report + ".json")
    os.makedirs(os.path.dirname(jpath), exist_ok=True)
    data = json.load(open(jpath)) if os.path.exists(jpath) else {}
    data[key] = entry
    with open(jpath, "w") as f:
        json.dump(data, f, indent=2)
    write_md(data, os.path.join(ROOT, a.report + ".md"))
    print(f"exhaustive {key}: frames={agg['frames']}/{count} mismatches={agg['mismatches']} errors={agg['errors']} "
          f"blobs={agg['blobs']} cycles={agg['cycles']} wall={wall:.1f}s -> {'PASS' if ok else 'FAIL'}")
    for ln in first[:20]:
        print(ln)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
