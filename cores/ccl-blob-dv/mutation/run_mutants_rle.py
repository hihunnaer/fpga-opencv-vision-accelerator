#!/usr/bin/env python3
"""Mutation campaign for the 2 px/clk run-length RTL (rtl/rle/*.sv), source-level mutants (mutation/mutants_rle.py).

Per mutant (build/mutation_rle/m<id>/<file> = patched copy of one file), three Verilator builds of rle_top and four
kill columns:
  exhaustive  every 4x4 and every 5x3 (odd width) frame back to back vs the C++ BFS oracle [MAX_W 64, MAX_LABELS 256,
              run FIFO 8]; every 4x4 frame with random gaps / back-pressure on the small build [MAX_W 8, MAX_LABELS 4
              (overflow reachable), run FIFO 2]
  vl_random   random frames (malformed, gaps, back-pressure), a back-to-back stream, the register stress (--regtest)
              [64 / 256 / 8] and 3,000 random frames on the small build (overflow, FIFO-full stalls)
  model       154 frames (odd widths, MIN_AREA, deep chains, staircase finds of 4..11 hops, overflow, capacity) through file mode vs
              golden/rle_model.py: exact record order, labels_used, overflow, STALL_CYCLES; with TVALID = TREADY = 1
              also the input stall cycles and the accept span vs the cycle model; then again with gaps / back-pressure
  sva         the exhaustive 4x4 (gaps / back-pressure), random and register runs with tb/sva/rle_sva.sv: killed only if
              an a_* assertion fires (or the run hangs)
Mutant 0 = unmodified RTL, must pass every column. Results are cached in build/mutation_rle/m<id>/result.json under a
sha256 key of the mutated source and of every other input (all rle / reused RTL, harness, SVA, Makefile, model,
this runner, the mutant list); a result with another key is never reported, m0 always reruns.
-> reports/rle/kill_matrix.csv, reports/rle/mutation.json, reports/rle/mutation.md (equivalence arguments from
mutation/equivalent_rle.md: lines '- m<id>: <argument>').
Usage: run_mutants_rle.py [--jobs 3] [--ids 0,3,5-9] [--report-only]
"""
import argparse, csv, hashlib, json, os, re, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "mutation"), os.path.join(ROOT, "tb", "verilator")]
from mutants_rle import MUTANTS  # noqa: E402
from golden import rle_model as R  # noqa: E402
from golden import stimgen as G  # noqa: E402
import vlio  # noqa: E402
import vlio_rle  # noqa: E402
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import rle_directed  # noqa: E402

BUILD = os.path.join(ROOT, "build", "mutation_rle")
RLE = ["rle_guard.sv", "rle_runs.sv", "cca_rle_core.sv", "rle_top.sv"]
SHARED = ["sdp_ram.sv", "axis_skid.sv", "record_fifo.sv", "fwft_fifo.sv", "eof_scanner.sv", "axil_regs.sv"]
KEY_FILES = ([f"rtl/{f}" for f in SHARED] + [f"rtl/rle/{f}" for f in RLE] +
             ["tb/verilator/harness_rle.cpp", "tb/verilator/bfs_oracle.cpp", "tb/verilator/bfs_oracle.h",
              "tb/verilator/frameio.h", "tb/verilator/pixproc.h", "tb/verilator/Makefile", "tb/sva/rle_sva.sv",
              "golden/rle_model.py", "golden/ccl_model.py", "tb/verilator/vlio_rle.py", "mutation/run_mutants_rle.py",
              "mutation/mutants_rle.py", "scripts/rle_directed.py"])
MW, ML, AW = 64, 256, 3
RUNS_EXH = {"exh44": ["--exhaustive", "4", "4"], "exh53": ["--exhaustive", "5", "3"]}
RUNS_SMALL_EXH = {"s_exh44": ["--exhaustive", "4", "4", "--gap", "0.2", "--bp", "0.5", "--seed", "5"]}
RUNS_RND = {
    "rnd1": ["--random", "1500", "--seed", "1", "--gap", "0.2", "--bp", "0.3", "--malformed", "0.1", "--maxw", "64", "--maxh", "48"],
    "rnd2": ["--random", "1000", "--seed", "2", "--stream", "--gap", "0.1", "--bp", "0.5", "--malformed", "0.05", "--maxw", "64", "--maxh", "48"],
    "reg": ["--regtest", "150", "--seed", "3"],
}
RUNS_SMALL_RND = {"s_rnd": ["--random", "3000", "--seed", "4", "--maxw", "8", "--maxh", "8", "--gap", "0.2", "--bp", "0.3", "--malformed", "0.05"]}
RUNS_SVA = {"v_exh44": ["--exhaustive", "4", "4", "--gap", "0.3", "--bp", "0.3"], "v_rnd": RUNS_RND["rnd1"], "v_reg": RUNS_RND["reg"]}
T_RUN, T_BUILD = 300, 1800
COLUMNS = ["exhaustive", "vl_random", "model", "sva"]


def sha(path):
    return hashlib.sha256(open(os.path.join(ROOT, path), "rb").read()).hexdigest()


def base_key():
    return hashlib.sha256("".join(f"{f}:{sha(f)}" for f in KEY_FILES).encode()).hexdigest()


def mutate(mid):
    if mid == 0:
        return None, None
    _, f, _, _, old, new = next(m for m in MUTANTS if m[0] == mid)
    s = open(os.path.join(ROOT, "rtl", "rle", f)).read()
    assert s.count(old) == 1, f"mutant {mid}: pattern occurs {s.count(old)} times in {f}"
    return f, s.replace(old, new)


def sh(cmd, log, timeout=T_BUILD):
    with open(log, "w") as fh:
        try:
            return subprocess.run(cmd, cwd=ROOT, stdout=fh, stderr=subprocess.STDOUT, timeout=timeout).returncode
        except subprocess.TimeoutExpired:
            return -999


def rtl_list(d, mfile):
    out = [os.path.join(ROOT, "rtl", f) for f in SHARED]
    for f in RLE:
        out.append(os.path.join(d, f) if f == mfile else os.path.join(ROOT, "rtl", "rle", f))
    return " ".join(out)


def build(d, mfile):
    rtl = rtl_list(d, mfile)
    rc = {}
    for tag, mw, ml, aw, extra in (("top", MW, ML, AW, []), ("top_sva", MW, ML, AW, ["ASSERT=1"]), ("small", 8, 4, 1, [])):
        rc[tag] = sh(["make", "-C", "tb/verilator", "rle", f"MDIR={os.path.join(d, tag)}", f"HMAX_LABELS={ml}",
                      f"HMAX_W={mw}", f"RUN_AW={aw}", "JOBS=1", f"RLE_RTL={rtl}",
                      "EXTRA_VFLAGS=-Wno-lint -Wno-UNOPTFLAT -O1"] + extra, os.path.join(d, f"build_{tag}.log"))
    ok = all(os.path.exists(os.path.join(d, t, "harness")) for t in ("top", "top_sva", "small"))
    return ok, rc


def run_harness(exe, args, log):
    t0 = time.time()
    try:
        r = subprocess.run([exe] + args + ["--quiet", "--max-print", "5"], capture_output=True, text=True,
                           timeout=T_RUN, cwd=os.path.dirname(exe))
        out, rc = r.stdout + r.stderr, r.returncode
    except subprocess.TimeoutExpired as e:
        out = (e.stdout.decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")) + "\nWALL TIMEOUT\n"
        rc = -999
    open(log, "w").write(out)
    res = {"rc": rc, "secs": round(time.time() - t0, 2)}
    m = re.search(r"RESULT .*?mismatches=(\d+) errors=(\d+)", out)
    if m:
        res["mismatches"], res["errors"] = int(m.group(1)), int(m.group(2))
    labels = sorted(set(re.findall(r"Assertion failed in [\w.$]*\.(a_\w+)", out)))
    res["asserts"] = labels
    if rc == -999:
        res["status"] = "timeout"
    elif labels:
        res["status"] = "assert"
    elif "Assertion failed" in out:
        res["status"] = "netlist-assert"
    elif "watchdog" in out:
        res["status"] = "watchdog"
    elif rc == 0 and m and res["mismatches"] == 0 and res["errors"] == 0:
        res["status"] = "pass"
    elif m:
        res["status"] = "mismatch"
    else:
        res["status"] = f"crash(rc={rc})"
    return res


# ------------------------------------------------------------------ model column
def model_frames():
    rng = np.random.default_rng(77)
    names = list(G.SHAPES)
    fr = []
    for i in range(130):
        h, w = int(rng.integers(1, 40)), int(rng.integers(1, 65))
        m = G.shape(names[i % len(names)], h, w, 500 + i) if i % 2 else G.random_density(h, w, float(rng.uniform(0.05, 0.95)), 500 + i)
        fr.append(dict(img=m, mask_mode=1, min_area=int(i % 7 == 3) * 3))
    for i in range(8):     # gray path: threshold / polarity
        g = G.blobs_gray(24, 33 + 2 * i, 900 + i)
        fr.append(dict(img=g, mask_mode=0, thresh=int(rng.integers(40, 200)), polarity=i % 2))
    k = 20                 # deep union-find chain (find depth up to k-1)
    m = np.zeros((k + 3, 3 * k + 3), np.uint8)
    for i in range(k):
        m[k - 1 - i:k + 1, 3 * i + 1] = 1
    m[k + 1, :] = 1
    m[k + 2, 0] = 1
    fr.append(dict(img=m, mask_mode=1))
    lat = np.zeros((40, 64), np.uint8); lat[::2, ::2] = 1             # 640 runs > 255: overflow
    fr.append(dict(img=lat, mask_mode=1))
    cap = np.zeros((16, 64), np.uint8); cap[0:16:2, 0:64:2] = 1      # 256 runs: overflow by one
    c255 = cap.copy(); c255[14, 62] = 0                              # 255 runs: exactly at capacity
    fr += [dict(img=c255, mask_mode=1), dict(img=cap, mask_mode=1), dict(img=G.random_rects(20, 63, 5, n=12), mask_mode=1)]
    for w in (1, 2, 3):
        fr.append(dict(img=G.random_density(30, w, 0.5, 950 + w), mask_mode=1))
    fr.append(dict(img=np.ones((48, 64), np.uint8), mask_mode=1))
    fr.append(dict(img=np.zeros((5, 63), np.uint8), mask_mode=1))
    # directed staircases (scripts/rle_directed.py): finds of 4..11 hops, then 1-hop finds after the compression
    for _, m, _ in rle_directed.frames():
        fr.append(dict(img=m, mask_mode=1))
    return fr


def expected():
    path = os.path.join(BUILD, "model_frames.bin")
    fr = model_frames()
    vlio.write_frames(path, fr)
    exp = []
    for f in fr:
        mask = R.binarize(f["img"], f.get("thresh", 127), f.get("polarity", 0), f.get("mask_mode", 0))
        r = R.rle_label(mask, max_labels=ML, min_area=f.get("min_area", 0))
        c = R.pipeline_cycles(mask, run_aw=AW, res=r)
        exp.append(dict(blobs=[list(b) for b in r["blobs"]], labels_used=r["labels_used"], overflow=int(r["overflow"]),
                        stall=r["stall_cycles"], in_stall=c["in_stall"], span=c["span"]))
    return path, exp


def run_model(d, frames_bin, exp, gap, bp, tag):
    out = os.path.join(d, f"model_{tag}.bin")
    t0 = time.time()
    try:
        p = subprocess.run([os.path.join(d, "top", "harness"), "--file", frames_bin, "--out", out, "--gap", str(gap),
                            "--bp", str(bp), "--seed", "9", "--quiet"], capture_output=True, text=True, timeout=T_RUN)
        res = vlio_rle.read_results_rle(out)
        rc = p.returncode
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "secs": round(time.time() - t0, 2)}
    except (ValueError, OSError) as e:
        return {"status": f"crash({e})", "secs": round(time.time() - t0, 2)}
    byidx = {}
    for r in res:
        byidx.setdefault(r["idx"], []).append(r)
    bad = []
    for i, e in enumerate(exp):
        rr = byidx.get(i, [])
        if len(rr) != 1:
            bad.append(f"frame {i}: {len(rr)} markers")
            continue
        r = rr[0]
        if ([list(b) for b in r["blobs"]] != e["blobs"] or r["labels_used"] != e["labels_used"]
                or r["overflow"] != e["overflow"] or r["reg_stall_cycles"] != e["stall"]):
            bad.append(f"frame {i}: records / labels / overflow / STALL_CYCLES")
        elif gap == 0 and bp == 0 and (r["in_stall"] != e["in_stall"] or r["accept_span"] != e["span"]):
            bad.append(f"frame {i}: in_stall {r['in_stall']} vs {e['in_stall']}, span {r['accept_span']} vs {e['span']}")
    st = "pass" if (rc == 0 and not bad and len(res) == len(exp)) else ("watchdog" if rc == 3 else "mismatch")
    return {"status": st, "rc": rc, "bad": bad[:5], "secs": round(time.time() - t0, 2)}


def verdict(statuses, sva=False):
    if sva:
        if any(s == "assert" for s in statuses):
            return "killed"
        if any(s in ("timeout", "watchdog") for s in statuses):
            return "killed-timeout"
        return "survived"
    if all(s == "pass" for s in statuses):
        return "survived"
    if all(s in ("pass", "timeout", "watchdog") for s in statuses):
        return "killed-timeout"
    return "killed"


def do_mutant(mid, key, frames_bin, exp):
    d = os.path.join(BUILD, f"m{mid}")
    rj = os.path.join(d, "result.json")
    mfile, src = mutate(mid)
    k = hashlib.sha256((key + (src or "")).encode()).hexdigest()
    if mid != 0 and os.path.exists(rj):
        res = json.load(open(rj))
        if res.get("key") == k:
            return res
    os.makedirs(d, exist_ok=True)
    if mfile:
        open(os.path.join(d, mfile), "w").write(src)
    t0 = time.time()
    ok, brc = build(d, mfile)
    res = {"id": mid, "file": mfile, "build_ok": ok, "build_rc": brc}
    if ok:
        Rr = {}
        for n, a in RUNS_EXH.items():
            Rr[n] = run_harness(os.path.join(d, "top", "harness"), a, os.path.join(d, f"{n}.log"))
        for n, a in RUNS_SMALL_EXH.items():
            Rr[n] = run_harness(os.path.join(d, "small", "harness"), a, os.path.join(d, f"{n}.log"))
        for n, a in RUNS_RND.items():
            Rr[n] = run_harness(os.path.join(d, "top", "harness"), a, os.path.join(d, f"{n}.log"))
        for n, a in RUNS_SMALL_RND.items():
            Rr[n] = run_harness(os.path.join(d, "small", "harness"), a, os.path.join(d, f"{n}.log"))
        Rr["model_t"] = run_model(d, frames_bin, exp, 0, 0, "t")
        Rr["model_r"] = run_model(d, frames_bin, exp, 0.3, 0.5, "r")
        for n, a in RUNS_SVA.items():
            Rr[n] = run_harness(os.path.join(d, "top_sva", "harness"), a, os.path.join(d, f"{n}.log"))
        res["runs"] = Rr
        res["columns"] = {
            "exhaustive": verdict([Rr[n]["status"] for n in list(RUNS_EXH) + list(RUNS_SMALL_EXH)]),
            "vl_random": verdict([Rr[n]["status"] for n in list(RUNS_RND) + list(RUNS_SMALL_RND)]),
            "model": verdict([Rr["model_t"]["status"], Rr["model_r"]["status"]]),
            "sva": verdict([Rr[n]["status"] for n in RUNS_SVA], sva=True),
        }
        res["sva_asserts"] = sorted({x for n in RUNS_SVA for x in Rr[n].get("asserts", [])})
    res["secs"] = round(time.time() - t0, 1)
    res["key"] = k
    json.dump(res, open(rj, "w"), indent=1)
    return res


def load_equiv():
    p = os.path.join(ROOT, "mutation", "equivalent_rle.md")
    eq = {}
    if os.path.exists(p):
        for ln in open(p):
            m = re.match(r"^- m(\d+): (.*)$", ln.strip())
            if m:
                eq[int(m.group(1))] = m.group(2)
    return eq


def report(results, key):
    eq = load_equiv()
    rows = []
    for mid, f, area, desc, _, _ in MUTANTS:
        r = results.get(mid, {})
        cols = r.get("columns", {})
        killers = [c for c in COLUMNS if cols.get(c, "").startswith("killed")]
        rows.append(dict(mutant=mid, file=f, area=area, description=desc, **{c: cols.get(c, "not-run") for c in COLUMNS},
                         first_killer=killers[0] if killers else ("build-fail" if r and not r.get("build_ok", True) else "none"),
                         n_killers=len(killers), sva_assertions=" ".join(r.get("sva_asserts", [])),
                         equivalent="yes" if (not killers and mid in eq) else "", note=eq.get(mid, "") if not killers else ""))
    od = os.path.join(ROOT, "reports", "rle")
    os.makedirs(od, exist_ok=True)
    with open(os.path.join(od, "kill_matrix.csv"), "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    total = len(rows)
    equiv = sum(1 for r in rows if r["equivalent"] == "yes")
    killed = sum(1 for r in rows if r["n_killers"] > 0)
    surv_ne = [r["mutant"] for r in rows if r["n_killers"] == 0 and r["equivalent"] != "yes"]
    not_run = [r["mutant"] for r in rows if r["first_killer"] in ("none",) and results.get(r["mutant"]) is None]
    per = {c: sum(1 for r in rows if r[c].startswith("killed")) for c in COLUMNS}
    only = {c: [r["mutant"] for r in rows if r["n_killers"] == 1 and r[c].startswith("killed")] for c in COLUMNS}
    r0 = results.get(0, {})
    out = dict(total=total, killed=killed, equivalent=equiv, non_equivalent=total - equiv,
               score_pct=round(100.0 * killed / max(1, total - equiv), 1), survivors_non_equivalent=surv_ne,
               not_run=not_run, per_method=per, only_killer=only,
               reference_ok=bool(r0.get("columns")) and all(v == "survived" for v in r0["columns"].values()),
               key=key, rtl_sha256={f: sha(f) for f in KEY_FILES if f.startswith("rtl/")})
    json.dump(out, open(os.path.join(od, "mutation.json"), "w"), indent=1)
    with open(os.path.join(od, "mutation.md"), "w") as fh:
        fh.write("# Mutation campaign, 2 px/clk run-length RTL (rtl/rle/*.sv, source-level mutants)\n\n")
        fh.write(f"{total} mutants, {killed} killed, {equiv} argued equivalent (mutation/equivalent_rle.md), score "
                 f"{out['score_pct']} % of non-equivalent; surviving non-equivalent: {surv_ne or 'none'}; not run: "
                 f"{not_run or 'none'}. Reference (m0) passes every column: {out['reference_ok']}. Kill columns: "
                 f"docstring of mutation/run_mutants_rle.py.\n\n| method | killed | only killer of |\n|---|---|---|\n")
        for c in COLUMNS:
            fh.write(f"| {c} | {per[c]} | {only[c] or '-'} |\n")
        fh.write("\n| # | file | area | mutation | " + " | ".join(COLUMNS) + " | SVA assertions | equivalent |\n|"
                 + "---|" * (len(COLUMNS) + 6) + "\n")
        for r in rows:
            fh.write(f"| {r['mutant']} | {r['file']} | {r['area']} | {r['description']} | " + " | ".join(r[c] for c in COLUMNS)
                     + f" | {r['sva_assertions']} | {r['equivalent']} |\n")
    print(json.dumps({k: v for k, v in out.items() if k != "rtl_sha256"}, indent=1))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--ids", default="")
    ap.add_argument("--report-only", action="store_true")
    a = ap.parse_args()
    os.makedirs(BUILD, exist_ok=True)
    for m in MUTANTS:
        mutate(m[0])
    key = base_key()
    ids = [0] + [m[0] for m in MUTANTS]
    if a.ids:
        ids = []
        for part in a.ids.split(","):
            x, _, y = part.partition("-")
            ids += list(range(int(x), int(y or x) + 1))
    if not a.report_only:
        frames_bin, exp = expected()
        t0 = time.time()
        if 0 in ids:
            r0 = do_mutant(0, key, frames_bin, exp)
            print("m0 (reference):", r0.get("columns"), flush=True)
            if not r0["build_ok"] or any(v != "survived" for v in r0["columns"].values()):
                print("REFERENCE DOES NOT PASS -- aborting", file=sys.stderr)
                return 2
        with ThreadPoolExecutor(a.jobs) as ex:
            futs = [ex.submit(do_mutant, i, key, frames_bin, exp) for i in ids if i != 0]
            for f in as_completed(futs):
                r = f.result()
                print(f"m{r['id']:>3} {r['secs']:>6}s build_ok={r['build_ok']} {r.get('columns')} asserts={r.get('sva_asserts')}",
                      flush=True)
        print(f"campaign {round(time.time() - t0)} s", flush=True)
    results = {}
    for mid in [0] + [m[0] for m in MUTANTS]:
        p = os.path.join(BUILD, f"m{mid}", "result.json")
        if os.path.exists(p):
            r = json.load(open(p))
            _, src = mutate(mid)
            if r.get("key") == hashlib.sha256((key + (src or "")).encode()).hexdigest():
                results[mid] = r
    out = report(results, key)
    return 0 if out["reference_ok"] and not out["survivors_non_equivalent"] and not out["not_run"] and out["score_pct"] >= 95 else 1


if __name__ == "__main__":
    sys.exit(main())
