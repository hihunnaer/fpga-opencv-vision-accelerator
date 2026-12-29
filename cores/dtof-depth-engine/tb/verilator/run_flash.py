#!/usr/bin/env python3
"""Bit-exact regression of dtof_flash_top (flash-array mode, stretch 4) against the per-lane golden.

  run_flash.py --group P:HARNESS:DATA_DIR:SEEDS[:SETS] [--group ...] --jobs N --report R.md --json R.json

DATA_DIR is a build/flash<P> directory written by scripts/gen_flash_cases.py. For every case and seed the
harness (tb/verilator/flash_harness.cpp) writes one .out / .hout per lane; each is compared word by word with
the lane's golden .exp / .hexp. Independently, the lanes' depth words are re-interleaved in raster order and
compared with the ORIGINAL single-pixel golden .exp of the whole image (TDATA bits 31:0; lane P-1's TLAST =
the image EOL). Exit 1 on any mismatch, violation or harness failure.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
M32 = np.uint64(0xFFFFFFFF)


def run_one(job):
    P, harness, c, seed, outdir = job[:5]
    gi = job[5] if len(job) > 5 else 0
    pre = os.path.join(ROOT, c["prefix"])
    out = os.path.join(outdir, f"{c['set']}_{c['name']}.s{seed}")
    t0 = time.time()
    r = subprocess.run([harness, "--case", pre, "--out", out, "--seed", str(seed), "--stats", out + ".json"],
                       capture_output=True, text=True)
    dt = time.time() - t0
    res = dict(g=gi, P=P, case=c["name"], set=c["set"], seed=seed, rc=r.returncode, seconds=round(dt, 2),
               words=0, word_mismatch=0, hist_words=0, hist_mismatch=0, raster_mismatch=0, violations=None)
    try:
        st = json.load(open(out + ".json"))
        res.update(cycles=st["cycles"], violations=st["violations"], readback_ok=st["readback_ok"],
                   pixels=st["pixels_per_lane"] * P)
    except Exception:  # noqa: BLE001
        res["violations"] = -1
    if r.returncode != 0:
        res["stderr"] = r.stderr[-2000:]
    outs = []
    for k in range(P):
        exp = np.fromfile(f"{pre}.L{k}.exp", dtype="<u8")
        got = np.fromfile(f"{out}.L{k}.out", dtype="<u8") if os.path.exists(f"{out}.L{k}.out") else np.zeros(0, "<u8")
        n = min(len(exp), len(got))
        res["words"] += len(exp)
        res["word_mismatch"] += int((exp[:n] != got[:n]).sum()) + abs(len(exp) - len(got))
        hexp = np.fromfile(f"{pre}.L{k}.hexp", dtype="<u4")
        hgot = np.fromfile(f"{out}.L{k}.hout", dtype="<u4") if os.path.exists(f"{out}.L{k}.hout") else np.zeros(0, "<u4")
        n = min(len(hexp), len(hgot))
        res["hist_words"] += len(hexp)
        res["hist_mismatch"] += int((hexp[:n] != hgot[:n]).sum()) + abs(len(hexp) - len(hgot))
        outs.append(got)
    # raster order vs the single-pixel golden of the whole image
    orig = np.fromfile(os.path.join(ROOT, c["orig_prefix"]) + ".exp", dtype="<u8")
    if all(len(o) == len(orig) // P for o in outs) and len(orig) % P == 0:
        inter = np.stack(outs, axis=1).ravel()
        mm = (inter & M32) != (orig & M32)
        eol = ((outs[P - 1] >> np.uint64(33)) & np.uint64(1)) != ((orig[P - 1::P] >> np.uint64(33)) & np.uint64(1))
        res["raster_mismatch"] = int(mm.sum()) + int(eol.sum())
    else:
        res["raster_mismatch"] = len(orig)
    for k in range(P):
        for ext in (".out", ".hout"):
            p = f"{out}.L{k}{ext}"
            if os.path.exists(p) and res["word_mismatch"] == 0 and res["hist_mismatch"] == 0:
                os.remove(p)
    res["pass"] = (r.returncode == 0 and res["violations"] == 0 and res["word_mismatch"] == 0
                   and res["hist_mismatch"] == 0 and res["raster_mismatch"] == 0 and res.get("readback_ok", False))
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--group", action="append", required=True)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--report", required=True)
    ap.add_argument("--json", required=True)
    ap.add_argument("--title", default="dtof_flash_top bit-exact regression")
    a = ap.parse_args(argv)
    jobs, groups = [], []
    t0 = time.time()
    for g in a.group:
        f = g.split(":")
        P, harness, data, seeds = int(f[0]), f[1], f[2], [int(s) for s in f[3].split(",")]
        sets = set(f[4].split(",")) if len(f) > 4 and f[4] else None
        man = json.load(open(os.path.join(data, "manifest.json")))
        assert man["P"] == P, f"{data} was generated for P={man['P']}"
        outdir = os.path.join(ROOT, "build", "flash_out", f"p{P}")
        os.makedirs(outdir, exist_ok=True)
        cs = [c for c in man["cases"] if not sets or c["set"] in sets]
        groups.append(dict(P=P, data=os.path.relpath(data, ROOT), seeds=seeds, sets=sorted(sets) if sets else "all",
                           n_cases=len(cs), skipped=man["skipped"]))
        jobs += [(P, harness, c, s, outdir, len(groups) - 1) for c in cs for s in seeds]
    with ThreadPoolExecutor(a.jobs) as ex:
        res = list(ex.map(run_one, jobs))
    wall = time.time() - t0
    tot = {}
    for gi, g in enumerate(groups):
        rs = [r for r in res if r["g"] == gi]
        g.update(runs=len(rs), runs_pass=sum(r["pass"] for r in rs), depth_words=sum(r["words"] for r in rs),
                 word_mismatch=sum(r["word_mismatch"] for r in rs), hist_words=sum(r["hist_words"] for r in rs),
                 hist_mismatch=sum(r["hist_mismatch"] for r in rs),
                 raster_mismatch=sum(r["raster_mismatch"] for r in rs),
                 violations=sum(max(r["violations"] or 0, 0) for r in rs) + sum(r["violations"] == -1 for r in rs),
                 readback_ok=sum(bool(r.get("readback_ok")) for r in rs))
        s0 = [r for r in rs if r["seed"] == 0 and r.get("cycles")]
        g.update(seed0_cycles=sum(r["cycles"] for r in s0), seed0_pixels=sum(r.get("pixels", 0) for r in s0))
        bl = [r for r in s0 if r["set"] == "bulk"]      # pixel period source (scripts/pnr_flash.py)
        g.update(bulk_seed0_cycles=sum(r["cycles"] for r in bl), bulk_seed0_pixels=sum(r.get("pixels", 0) for r in bl))
    for key in ("runs", "runs_pass", "depth_words", "word_mismatch", "hist_words", "hist_mismatch",
                "raster_mismatch", "violations", "readback_ok"):
        tot[key] = sum(g[key] for g in groups)
    ok = tot["runs"] > 0 and tot["runs"] == tot["runs_pass"]
    os.makedirs(os.path.dirname(os.path.join(ROOT, a.json)), exist_ok=True)
    out = dict(title=a.title, pass_=ok, wall_s=round(wall, 1), totals=tot, groups=groups,
               failures=[r for r in res if not r["pass"]][:20],
               note="lane k of the P-wide output vs lane k golden (golden/dtof_ref.py on the lane stream); "
                    "raster = re-interleaved lanes vs the single-pixel golden .exp of the whole image")
    out["pass"] = out.pop("pass_")
    json.dump(out, open(os.path.join(ROOT, a.json), "w"), indent=1)
    with open(os.path.join(ROOT, a.report), "w") as f:
        f.write(f"# {a.title}\n\n")
        f.write(f"Result: **{'PASS' if ok else 'FAIL'}** — {tot['runs_pass']}/{tot['runs']} runs, "
                f"{tot['depth_words']:,} depth words, {tot['word_mismatch']} mismatches, "
                f"{tot['hist_words']:,} debug-hist words, {tot['hist_mismatch']} mismatches, raster check "
                f"{tot['raster_mismatch']} mismatches, {tot['violations']} violations (wall {wall:.0f} s).\n\n")
        f.write("Stimulus: every scenario case of build/data split column-interleaved into P lanes "
                "(scripts/gen_flash_cases.py); golden = golden/dtof_ref.py per lane. Harness: "
                "tb/verilator/flash_harness.cpp (seed 0 full speed; seeds > 0 independent random TVALID gaps per lane, "
                "random stalls of the P-wide depth TREADY and of each lane's hist TREADY, random AXI-Lite timing); "
                "dtof_chk bound into every lane; per-lane AXI-Lite read-back of CNT_FRAMES / CNT_PHOTONS / CNT_PIXELS / "
                "ERR_FLAGS / W through the lane select ARADDR[8+].\n\n")
        f.write("| P | sets | seeds | cases | runs pass | depth words | mismatches | hist words | mismatches | "
                "raster mismatches | violations | read-back ok |\n|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|\n")
        for g in groups:
            f.write(f"| {g['P']} | {g['sets'] if isinstance(g['sets'], str) else ','.join(g['sets'])} | "
                    f"{','.join(map(str, g['seeds']))} | {g['n_cases']} | {g['runs_pass']}/{g['runs']} | "
                    f"{g['depth_words']:,} | {g['word_mismatch']} | {g['hist_words']:,} | {g['hist_mismatch']} | "
                    f"{g['raster_mismatch']} | {g['violations']} | {g['readback_ok']}/{g['runs']} |\n")
        sk = sorted({(s["name"], s["why"]) for g in groups for s in g["skipped"]})
        if sk:
            f.write("\nSkipped cases (not splittable): " + "; ".join(f"{n} ({w})" for n, w in sk) + "\n")
        for r in out["failures"]:
            f.write(f"\nFAIL P={r['P']} {r['set']}/{r['case']} seed {r['seed']}: rc={r['rc']} "
                    f"mismatch={r['word_mismatch']} hist={r['hist_mismatch']} raster={r['raster_mismatch']} "
                    f"viol={r['violations']} {r.get('stderr', '')[:300]}\n")
    print(open(os.path.join(ROOT, a.report)).read().split("\n\n")[1])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
