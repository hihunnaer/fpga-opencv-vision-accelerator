#!/usr/bin/env python3
"""Mutation campaign for the label-recycling core (rtl/cca_core_rc.sv), source-level mutants (mutation/mutants_rc.py).

Per mutant (build/mutation_rc/m<id>/cca_core_rc.sv = patched copy), four Verilator builds and five kill columns:
  directed      cca_core_rc alone + tb/core_rc/core_rc_tb.cpp vs golden/ccl_model_rc.py (persistent model): exact
                record order, counts, peak, allocations, overflow/abort flags, STALL_CYCLES; 300 random frames
                (W,H <= 64, gaps, back-pressure, aborts) + crafted frames (full candidate queue, H = MAX_W)
                [MAX_W=64, MAX_LABELS=64]
  exhaustive4x4 ccl_top_rc harness, all 65,536 4x4 frames back to back vs the BFS oracle [64/64]
  exh_tight     ccl_top_rc harness with LABEL_CAP = 3 = floor((3*4+1)/4): all 4x4 frames + 2,000 random frames
                <= 4 wide (any allocation refusal is a failure) [MAX_W=8, MAX_LABELS=4]
  exh_under     ccl_top_rc harness deliberately undersized (LABEL_CAP = 2 < bound 3 at W=4): all 4x4 frames +
                3,000 random frames <= 8x8; frames without the overflow flag must be exact [MAX_W=8, MAX_LABELS=4]
  vl_random     ccl_top_rc harness, 2 x 2,000 random frames (malformed frames, gaps, back-pressure, stream) [64/64]
  sva           same three top-level runs with --assert + tb/sva/ccl_sva_rc.sv (verbatim); killed only if an
                a_rc_* assertion fires (or the run hangs); scoreboard-only failures are recorded apart
Mutant 0 = unmodified RTL, must pass every column. A wall timeout or the harness watchdog counts as
"killed-timeout". Results: build/mutation_rc/m<id>/result.json -> reports/kill_matrix_rc.csv, reports/mutation_rc.json
(equivalence arguments from mutation/equivalent_rc.md are merged into the CSV `equivalent`/`note` columns).

Usage: run_mutants_rc.py [--jobs 3] [--ids 0,3,5-9] [--force]
"""
import argparse, csv, json, os, re, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor, as_completed

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "mutation"))
sys.path.insert(0, os.path.join(ROOT, "tb", "core_rc"))
from mutants_rc import MUTANTS  # noqa: E402

BUILD = os.path.join(ROOT, "build", "mutation_rc")
SRC = os.path.join(ROOT, "rtl", "cca_core_rc.sv")
FRONT = ["sdp_ram.sv", "axis_skid.sv", "frame_guard.sv", "morph_open3.sv", "record_fifo.sv", "axil_regs_rc.sv",
         "ccl_top_rc.sv"]
RUNS_TOP = {
    "exh44": ["--exhaustive", "4", "4"],
    "rnd1": ["--random", "2000", "--seed", "1", "--gap", "0.2", "--bp", "0.3", "--malformed", "0.1"],
    "rnd2": ["--random", "2000", "--seed", "2", "--stream", "--gap", "0.1", "--bp", "0.5", "--malformed", "0.05"],
}
RUNS_TIGHT = {
    "texh44": ["--exhaustive", "4", "4"],
    "trnd": ["--random", "2000", "--seed", "3", "--maxw", "4", "--maxh", "8", "--gap", "0.2", "--bp", "0.3",
             "--malformed", "0.05"],
}
RUNS_UNDER = {
    "uexh44": ["--exhaustive", "4", "4"],
    "urnd": ["--random", "3000", "--seed", "4", "--maxw", "8", "--maxh", "8", "--gap", "0.2", "--bp", "0.3",
             "--malformed", "0.05"],
}
T_RUN, T_BUILD = 120, 1200
COLUMNS = ["directed", "exhaustive4x4", "exh_tight", "exh_under", "vl_random", "sva"]


def sh(cmd, log, timeout=T_BUILD):
    with open(log, "w") as f:
        try:
            return subprocess.run(cmd, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT, timeout=timeout).returncode
        except subprocess.TimeoutExpired:
            return -999


def mutate_src(mid):
    s = open(SRC).read()
    if mid == 0:
        return s
    _, _, _, old, new = next(m for m in MUTANTS if m[0] == mid)
    assert s.count(old) == 1, f"mutant {mid}: pattern occurs {s.count(old)} times"
    return s.replace(old, new)


def build(d):
    net = os.path.join(d, "cca_core_rc.sv")
    rc = {}
    rc["core"] = sh(["verilator", "--cc", "--exe", "--build", "-O2", "--x-assign", "fast", "--x-initial", "fast",
                     "-Wno-fatal", "-Wno-lint", "--Mdir", os.path.join(d, "core"), "--top-module", "cca_core_rc",
                     "-GMAX_LABELS=64", "-GMAX_W=64", "-GLABEL_CAP=63", "-j", "1",
                     os.path.join(ROOT, "rtl", "sdp_ram.sv"), net, os.path.join(ROOT, "tb/core_rc/core_rc_tb.cpp"),
                     "-o", "Vcca_core_rc"], os.path.join(d, "build_core.log"))
    rtl = " ".join([os.path.join(ROOT, "rtl", f) for f in FRONT] + [net])
    for tag, ml, mw, cap, extra in (("top", 64, 64, 63, []), ("top_sva", 64, 64, 63, ["ASSERT=1"]),
                                    ("tight", 4, 8, 3, [])):
        rc[tag] = sh(["make", "-C", "tb/verilator", "rc", f"MDIR={os.path.join(d, tag)}", f"HMAX_LABELS={ml}",
                      f"HMAX_W={mw}", f"HCAP={cap}", "JOBS=1", f"RC_RTL={rtl}",
                      "EXTRA_VFLAGS=-Wno-lint -Wno-UNOPTFLAT"] + extra, os.path.join(d, f"build_{tag}.log"))
    exes = [os.path.join(d, "core", "Vcca_core_rc")] + [os.path.join(d, t, "harness") for t in ("top", "top_sva", "tight")]
    return all(os.path.exists(p) for p in exes), rc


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
    labels = sorted(set(re.findall(r"Assertion failed in [\w.$]*\.(a_rc_\w+)", out)))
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


def crafted_frames():
    """Directed corner frames for the 64-wide build: a row with 32 runs whose first run is 2 wide (candidate queue
    exactly full, row-prep path with rawB != 0 and rawC != rawB), H = MAX_W (row counter wraps before the virtual
    row), 1-pixel-wide frames, label reuse within a frame."""
    import numpy as np
    fr = []
    m = np.zeros((6, 64), np.uint8)
    m[1, 0:2] = 1
    m[1, 3:64:2] = 1
    m[3, 0:2] = 1
    m[3, 3:64:2] = 1
    fr.append((m, 0, -1))
    m = np.zeros((64, 64), np.uint8); m[::2, ::2] = 1
    fr.append((m, 0, -1))
    m = np.zeros((64, 7), np.uint8); m[63, :] = 1; m[0, 3] = 1
    fr.append((m, 0, -1))
    fr.append((np.array([[1], [0], [1], [1], [0], [1]], np.uint8), 0, -1))
    # full candidate queue whose first run holds two raw labels (a union inside the run): rows a: "1.1", a+1:
    # "11.1.1.1...1" (32 runs); depending on the free-list order the run's raw labels are (hi, lo), repeated 10x
    m = np.zeros((40, 64), np.uint8)
    for r in range(10):
        a = 4 * r
        m[a, 0] = 1; m[a, 2] = 1
        m[a + 1, 0:2] = 1; m[a + 1, 3:64:2] = 1
    fr.append((m, 0, -1))
    m = np.zeros((9, 9), np.uint8); m[0:9:4, 0:9:4] = 1; m[1, 1] = 1
    fr.append((m, 2, -1))
    return fr


def run_directed(d):
    import run_core_rc as RC
    t0 = time.time()
    try:
        frames = RC.make_frames(300, 1, 64) + crafted_frames()
        rc = RC.run(seed=1, ml=64, mw=64, cap=63, frames=frames, quiet=True,
                    exe=os.path.join(d, "core", "Vcca_core_rc"), workdir=d, timeout=T_RUN)
        st = "pass" if rc == 0 else "mismatch"
    except subprocess.TimeoutExpired:
        st = "timeout"
    except subprocess.CalledProcessError as e:
        st = "watchdog" if e.returncode == 3 else f"crash(rc={e.returncode})"
    except Exception as e:  # noqa: BLE001  (unparsable output of a broken mutant = killed)
        st = f"crash({type(e).__name__})"
    return {"status": st, "secs": round(time.time() - t0, 2)}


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


def build_under(d):
    net = os.path.join(d, "cca_core_rc.sv")
    rtl = " ".join([os.path.join(ROOT, "rtl", f) for f in FRONT] + [net])
    return sh(["make", "-C", "tb/verilator", "rc", f"MDIR={os.path.join(d, 'under')}", "HMAX_LABELS=4", "HMAX_W=8",
               "HCAP=2", "JOBS=1", f"RC_RTL={rtl}", "EXTRA_VFLAGS=-Wno-lint -Wno-UNOPTFLAT"],
              os.path.join(d, "build_under.log"))


def run_under(d, res):
    exe = os.path.join(d, "under", "harness")
    if not os.path.exists(exe):
        build_under(d)
    if not os.path.exists(exe):
        res["columns"]["exh_under"] = "build-fail"
        return
    for k, a in RUNS_UNDER.items():
        res["runs"][k] = run_harness(exe, a, os.path.join(d, f"{k}.log"))
    res["columns"]["exh_under"] = verdict([res["runs"][k]["status"] for k in RUNS_UNDER])


def do_mutant(mid, force):
    d = os.path.join(BUILD, f"m{mid}")
    rj = os.path.join(d, "result.json")
    src = mutate_src(mid)
    if os.path.exists(rj) and not force:
        res = json.load(open(rj))
        if res.get("src") == src and res.get("sva") == open(os.path.join(ROOT, "tb/sva/ccl_sva_rc.sv")).read():
            if res.get("build_ok") and "exh_under" not in res.get("columns", {}):
                run_under(d, res)                       # column added after this mutant first ran
                json.dump(res, open(rj, "w"), indent=1)
            return res
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, "cca_core_rc.sv"), "w").write(src)
    t0 = time.time()
    ok, brc = build(d)
    res = {"id": mid, "build_ok": ok, "build_rc": brc}
    if ok:
        R = {"directed": run_directed(d)}
        for k, a in RUNS_TOP.items():
            R[f"top_{k}"] = run_harness(os.path.join(d, "top", "harness"), a, os.path.join(d, f"top_{k}.log"))
            R[f"sva_{k}"] = run_harness(os.path.join(d, "top_sva", "harness"), a, os.path.join(d, f"sva_{k}.log"))
        for k, a in RUNS_TIGHT.items():
            R[k] = run_harness(os.path.join(d, "tight", "harness"), a, os.path.join(d, f"{k}.log"))
        res["runs"] = R
        res["columns"] = {
            "directed": verdict([R["directed"]["status"]]),
            "exhaustive4x4": verdict([R["top_exh44"]["status"]]),
            "exh_tight": verdict([R["texh44"]["status"], R["trnd"]["status"]]),
            "vl_random": verdict([R["top_rnd1"]["status"], R["top_rnd2"]["status"]]),
            "sva": verdict([R[f"sva_{k}"]["status"] for k in RUNS_TOP], sva=True),
        }
        run_under(d, res)
        res["sva_asserts"] = sorted({x for k in RUNS_TOP for x in R[f"sva_{k}"].get("asserts", [])})
        res["sva_scoreboard"] = any(R[f"sva_{k}"]["status"] == "mismatch" for k in RUNS_TOP)
    res["secs"] = round(time.time() - t0, 1)
    res["src"] = src
    res["sva"] = open(os.path.join(ROOT, "tb/sva/ccl_sva_rc.sv")).read()
    json.dump(res, open(rj, "w"), indent=1)
    for b in ("core", "top", "top_sva", "tight", "under"):      # keep executables, drop objects
        bd = os.path.join(d, b)
        if os.path.isdir(bd):
            for f in os.listdir(bd):
                if f.endswith((".o", ".a", ".d")):
                    os.remove(os.path.join(bd, f))
    return res


def load_equiv():
    """mutation/equivalent_rc.md: lines '- m<id>: <argument>' for mutants argued equivalent."""
    p = os.path.join(ROOT, "mutation", "equivalent_rc.md")
    eq = {}
    if os.path.exists(p):
        for ln in open(p):
            m = re.match(r"^- m(\d+): (.*)$", ln.strip())
            if m:
                eq[int(m.group(1))] = m.group(2)
    return eq


def report(results):
    eq = load_equiv()
    rows = []
    for mid, area, desc, _, _ in MUTANTS:
        r = results.get(mid, {})
        cols = r.get("columns", {})
        killers = [c for c in COLUMNS if cols.get(c, "").startswith("killed")]
        rows.append(dict(mutant=mid, area=area, description=desc, **{c: cols.get(c, "not-run") for c in COLUMNS},
                         first_killer=killers[0] if killers else ("build-fail" if not r.get("build_ok", True) else "none"),
                         n_killers=len(killers), sva_assertions=" ".join(r.get("sva_asserts", [])),
                         sva_build_scoreboard_mismatch=int(bool(r.get("sva_scoreboard"))),
                         equivalent="yes" if (not killers and mid in eq) else "",
                         note=eq.get(mid, "") if not killers else ""))
    with open(os.path.join(ROOT, "reports", "kill_matrix_rc.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    total = len(rows)
    equiv = sum(1 for r in rows if r["equivalent"] == "yes")
    killed = sum(1 for r in rows if r["n_killers"] > 0)
    surv_ne = [r["mutant"] for r in rows if r["n_killers"] == 0 and r["equivalent"] != "yes"]
    per = {c: sum(1 for r in rows if r[c].startswith("killed")) for c in COLUMNS}
    only = {c: [r["mutant"] for r in rows if r["n_killers"] == 1 and r[c].startswith("killed")] for c in COLUMNS}
    out = dict(total=total, killed=killed, equivalent=equiv, non_equivalent=total - equiv,
               score_pct=round(100.0 * killed / max(1, total - equiv), 1), survivors_non_equivalent=surv_ne,
               per_method=per, only_killer=only, reference_ok=results.get(0, {}).get("columns") is not None and
               all(v == "survived" for v in results.get(0, {}).get("columns", {}).values()))
    json.dump(out, open(os.path.join(ROOT, "reports", "mutation_rc.json"), "w"), indent=1)
    with open(os.path.join(ROOT, "reports", "mutation_rc.md"), "w") as f:
        f.write("# Mutation campaign, label-recycling core (rtl/cca_core_rc.sv, source-level mutants)\n\n")
        f.write(f"{total} mutants, {killed} killed, {equiv} argued equivalent (mutation/equivalent_rc.md), score "
                f"{out['score_pct']} % of non-equivalent; surviving non-equivalent: {surv_ne or 'none'}. Reference "
                f"(m0) passes every column: {out['reference_ok']}.\n\n")
        f.write("| method | killed | only killer of |\n|---|---|---|\n")
        for c in COLUMNS:
            f.write(f"| {c} | {per[c]} | {only[c] or '-'} |\n")
        f.write("\n| # | area | mutation | " + " | ".join(COLUMNS) + " | SVA assertions | equivalent |\n|" + "---|" * (len(COLUMNS) + 5) + "\n")
        for r in rows:
            f.write(f"| {r['mutant']} | {r['area']} | {r['description']} | " + " | ".join(r[c] for c in COLUMNS) +
                    f" | {r['sva_assertions']} | {r['equivalent']} |\n")
    print(json.dumps(out, indent=1))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--ids", default="")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--report-only", action="store_true")
    a = ap.parse_args()
    os.makedirs(BUILD, exist_ok=True)
    for mid, _, _, old, _ in MUTANTS:                   # every pattern must apply exactly once
        mutate_src(mid)
    ids = [0] + [m[0] for m in MUTANTS]
    if a.ids:
        ids = []
        for part in a.ids.split(","):
            x, _, y = part.partition("-")
            ids += list(range(int(x), int(y or x) + 1))
    if not a.report_only:
        t0 = time.time()
        if 0 in ids:
            r0 = do_mutant(0, a.force)
            print("m0 (reference):", r0.get("columns"), flush=True)
            if not r0["build_ok"] or any(v != "survived" for v in r0["columns"].values()):
                print("REFERENCE DOES NOT PASS -- aborting", file=sys.stderr)
                return 2
        with ThreadPoolExecutor(a.jobs) as ex:
            futs = [ex.submit(do_mutant, i, a.force) for i in ids if i != 0]
            for f in as_completed(futs):
                r = f.result()
                print(f"m{r['id']:>3} {r['secs']:>6}s build_ok={r['build_ok']} {r.get('columns')} "
                      f"asserts={r.get('sva_asserts')}", flush=True)
        print(f"campaign {round(time.time() - t0)} s", flush=True)
    results = {}
    for mid in [0] + [m[0] for m in MUTANTS]:
        p = os.path.join(BUILD, f"m{mid}", "result.json")
        if os.path.exists(p):
            results[mid] = json.load(open(p))
    out = report(results)
    return 0 if out["reference_ok"] and not out["survivors_non_equivalent"] and out["score_pct"] >= 95 else 1


if __name__ == "__main__":
    sys.exit(main())
