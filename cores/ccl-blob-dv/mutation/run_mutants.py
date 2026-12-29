#!/usr/bin/env python3
"""Mutation runner: builds every mutant netlist (build/mutation/m<id>/cca_core_mut.v, made by gen_mutants.py)
three ways and runs the mandatory kill columns.

  core     : cca_core alone + tb/core/core_tb.cpp                -> directed   (run_core_mut.py, 200 frames,
                                                                     exact compare incl. STALL_CYCLES)
  top      : ccl_top (rtl/ front end + mutant core), harness     -> exhaustive4x4 (--exhaustive 4 4)
                                                                     vl_random (--random 2000, 2 seeds, gap/bp,
                                                                     malformed frames)
  top_sva  : same + --assert + tb/sva/ccl_sva.sv (verbatim)        -> sva (exhaustive 4x4 + both random runs;
                                                                     killed only if an assertion fires or a run
                                                                     hangs; scoreboard mismatches recorded apart)

Every run has a wall timeout; the harness watchdog (no handshake progress for 200k cycles) and core_tb's idle
watchdog count as "killed-timeout" for the method whose run hung. Results: build/mutation/m<id>/result.json,
merged into build/mutation/results.json. Mutant 0 is the unmutated netlist and must PASS every run.

Usage: run_mutants.py --all [--jobs 3] [--formal]        # end-to-end: regenerate mutants from the CURRENT rtl/, fresh
                                               # mutant-0 sanity, all mutants, then for the
                                               # survivors formal_mutants.py + equiv_check.py, then report.py
       run_mutants.py [--jobs 3] [--ids 0,1,5-9] [--force]   # (re)run a subset of the simulation columns
"""
import argparse, hashlib, json, os, re, shutil, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor, as_completed

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(ROOT, "build", "mutation")
PY = sys.executable
FRONT = ["sdp_ram.sv", "axil_regs.sv", "axis_skid.sv", "frame_guard.sv", "morph_open3.sv", "record_fifo.sv",
         "ccl_top.sv"]
MAX_W, MAX_LABELS = 64, 256

RUNS_TOP = {
    "exh44": ["--exhaustive", "4", "4"],
    "rnd1": ["--random", "2000", "--seed", "1", "--gap", "0.2", "--bp", "0.3", "--malformed", "0.1"],
    "rnd2": ["--random", "2000", "--seed", "2", "--stream", "--gap", "0.1", "--bp", "0.5", "--malformed", "0.05"],
}
T_RUN = 90          # wall timeout per harness run (reference: < 2.5 s)
T_CORE = 120        # wall timeout of the directed run (reference: < 1 s)
T_BUILD = 900


def sh(cmd, log, timeout=T_BUILD, cwd=ROOT):
    with open(log, "w") as f:
        try:
            r = subprocess.run(cmd, cwd=cwd, stdout=f, stderr=subprocess.STDOUT, timeout=timeout)
            return r.returncode
        except subprocess.TimeoutExpired:
            return -999


def build(mid, d):
    net = os.path.join(d, "cca_core_mut.v")
    rc = {}
    rc["core"] = sh(["verilator", "--cc", "--exe", "--build", "-O3", "--x-assign", "fast", "-Wno-fatal",
                     "-Wno-lint", "-Wno-UNOPTFLAT", "--Mdir", os.path.join(d, "core"), "--top-module", "cca_core",
                     f"-GMAX_LABELS={MAX_LABELS}", f"-GMAX_W={MAX_W}", "-j", "1", net,
                     os.path.join(ROOT, "tb/core/core_tb.cpp"), "-o", "Vcca_core"],
                    os.path.join(d, "build_core.log"))
    rtl = " ".join([os.path.join(ROOT, "rtl", f) for f in FRONT] + [net])
    rc["top"] = sh(["make", "-C", "tb/verilator", "custom", f"MDIR={os.path.join(d, 'top')}",
                    f"HMAX_LABELS={MAX_LABELS}", f"HMAX_W={MAX_W}", "JOBS=1", f"RTL_FILES={rtl}",
                    "EXTRA_VFLAGS=-Wno-lint -Wno-UNOPTFLAT"], os.path.join(d, "build_top.log"))
    ok = all(os.path.exists(p) for p in (os.path.join(d, "core", "Vcca_core"), os.path.join(d, "top", "harness")))
    return ok, rc


def run_harness(exe, args, log):
    t0 = time.time()
    try:
        r = subprocess.run([exe] + args + ["--quiet", "--max-print", "5"], capture_output=True, text=True,
                           timeout=T_RUN, cwd=os.path.dirname(exe))
        out = r.stdout + r.stderr
        rc = r.returncode
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        out += "\nWALL TIMEOUT\n"
        rc = -999
    open(log, "w").write(out)
    res = {"rc": rc, "secs": round(time.time() - t0, 2)}
    m = re.search(r"RESULT .*?mismatches=(\d+) errors=(\d+)", out)
    if m:
        res["mismatches"], res["errors"] = int(m.group(1)), int(m.group(2))
    asserts = sorted(set(re.findall(r"Assertion failed in \S*?(\w+)['\s:]", out)))
    if not asserts and "Assertion failed" in out:
        asserts = ["?"]
    # Verilator prints e.g. "%Error: ccl_sva.sv:60: Assertion failed in TOP.ccl_top.u_core.u_core_sva.a_ft_root"
    labels = sorted(set(re.findall(r"Assertion failed in [\w.$]*\.(a_\w+)", out)))
    res["asserts"] = labels or asserts
    if rc == -999:
        res["status"] = "timeout"
    elif labels:
        res["status"] = "assert"          # a tb/sva/ccl_sva.sv property fired
    elif "Assertion failed" in out:
        res["status"] = "netlist-assert"  # a Verilator-generated check (e.g. parallel_case), not an SVA kill
    elif "watchdog" in out:
        res["status"] = "watchdog"
    elif rc == 0 and m and res["mismatches"] == 0 and res["errors"] == 0:
        res["status"] = "pass"
    elif m:
        res["status"] = "mismatch"
    else:
        res["status"] = f"crash(rc={rc})"
    return res


def run_core(d):
    log = os.path.join(d, "run_core.log")
    t0 = time.time()
    try:
        r = subprocess.run([PY, os.path.join(ROOT, "mutation", "run_core_mut.py"), "--exe",
                            os.path.join(d, "core", "Vcca_core"), "--workdir", d, "--n", "200", "--seed", "1",
                            "--max-labels", str(MAX_LABELS), "--timeout", str(T_CORE)],
                           capture_output=True, text=True, timeout=T_CORE + 60)
        out, rc = r.stdout + r.stderr, r.returncode
    except subprocess.TimeoutExpired:
        out, rc = "WALL TIMEOUT", 4
    open(log, "w").write(out)
    st = {0: "pass", 1: "mismatch", 3: "watchdog", 4: "timeout"}.get(rc, f"crash(rc={rc})")
    res = {"rc": rc, "status": st, "secs": round(time.time() - t0, 2), "summary": out.strip().splitlines()[-1:]}
    res["stall_only"] = bool(re.search(r"mismatches=0 stall_mismatches=[1-9]", out))
    return res


def verdict(statuses, sva=False):
    """Column verdict from the run statuses of one method."""
    if sva:
        if any(s == "assert" for s in statuses):
            return "killed"
        if any(s in ("timeout", "watchdog") for s in statuses):
            return "killed-timeout"
        return "survived"   # scoreboard-only failures of the SVA build are recorded but are not SVA kills
    if any(s in ("timeout", "watchdog") for s in statuses) and not any(s in ("mismatch",) or s.startswith("crash")
                                                                       for s in statuses):
        return "killed-timeout"
    return "survived" if all(s == "pass" for s in statuses) else "killed"


SVA_SRC = os.path.join(ROOT, "tb", "sva", "ccl_sva.sv")   # used verbatim (checked-in file, no local patching)


def file_hash(paths):
    h = hashlib.sha256()
    for f in paths:
        h.update(f.encode()); h.update(open(os.path.join(ROOT, f), "rb").read())
    return h.hexdigest()[:16]


def rtl_hash():
    """Everything the mutants and the simulation columns depend on, except the SVA file."""
    return file_hash(["rtl/" + f for f in FRONT] + ["rtl/eof_scanner.sv", "rtl/cca_core.sv",
                     "tb/verilator/harness.cpp", "tb/verilator/bfs_oracle.cpp", "tb/core/core_tb.cpp",
                     "golden/ccl_model.py", "mutation/gen_mutants.py"])


def sva_hash():
    return file_hash(["tb/sva/ccl_sva.sv"])


SVA_FLOW = 2   # 2: parallel_case pragma stripped in the --assert build


def non_sva_assert(res):
    return any(not a.startswith("a_") for a in res.get("sva_asserts", []))


def run_sva(d, res):
    """(Re)build the --assert harness from the checked-in SVA file and run the SVA column."""
    shutil.rmtree(os.path.join(d, "top_sva"), ignore_errors=True)
    h = sva_hash()
    # Yosys writes $pmux as `casez ... // synopsys parallel_case`; with --assert Verilator turns that pragma into
    # an assertion of its own, which a mutant that breaks one-hotness fires. That is not an SVA kill, so the
    # --assert build uses a copy without the pragma (identical simulation whenever the pragma check would not fire).
    net = os.path.join(d, "cca_core_mut_sva.v")
    open(net, "w").write(open(os.path.join(d, "cca_core_mut.v")).read().replace("// synopsys parallel_case", ""))
    rtl = " ".join([os.path.join(ROOT, "rtl", f) for f in FRONT] + [net])
    sh(["make", "-C", "tb/verilator", "custom", f"MDIR={os.path.join(d, 'top_sva')}", f"HMAX_LABELS={MAX_LABELS}",
        f"HMAX_W={MAX_W}", "JOBS=1", f"RTL_FILES={rtl}", "EXTRA_VFLAGS=-Wno-lint -Wno-UNOPTFLAT", "ASSERT=1"],
       os.path.join(d, "build_top_sva.log"))
    exe = os.path.join(d, "top_sva", "harness")
    if not os.path.exists(exe):
        res["columns"]["sva"] = "build-fail"
        return
    R = res["runs"]
    for k, a in RUNS_TOP.items():
        R[f"sva_{k}"] = run_harness(exe, a, os.path.join(d, f"sva_{k}.log"))
    res["columns"]["sva"] = verdict([R[f"sva_{k}"]["status"] for k in RUNS_TOP], sva=True)
    res["sva_asserts"] = sorted({x for k in RUNS_TOP for x in R[f"sva_{k}"].get("asserts", [])})
    res["sva_scoreboard"] = any(R[f"sva_{k}"]["status"] == "mismatch" for k in RUNS_TOP)
    res["sva_hash"] = h
    res["sva_flow"] = SVA_FLOW


def cleanup(d):
    # keep disk use bounded: object files are not needed once the runs are done (keep the executables)
    for b in ("core", "top", "top_sva"):
        bd = os.path.join(d, b)
        if os.path.isdir(bd):
            for f in os.listdir(bd):
                if f.endswith((".o", ".a", ".cpp", ".h", ".d")):
                    os.remove(os.path.join(bd, f))


def do_mutant(mid, line, force):
    d = os.path.join(BUILD, f"m{mid}")
    rj = os.path.join(d, "result.json")
    t0 = time.time()
    if os.path.exists(rj) and not force:
        res = json.load(open(rj))
        if not res.get("build_ok") or (res.get("sva_hash") == sva_hash()
                                       and (res.get("sva_flow") == SVA_FLOW or not non_sva_assert(res))):
            return res
        run_sva(d, res)            # SVA file changed since this mutant ran: redo only the SVA column
        res["sva_secs"] = round(time.time() - t0, 1)
        json.dump(res, open(rj, "w"), indent=1)
        cleanup(d)
        return res
    for b in ("core", "top", "top_sva"):
        shutil.rmtree(os.path.join(d, b), ignore_errors=True)
    ok, brc = build(mid, d)
    res = {"id": mid, "mutation": line, "build_ok": ok, "build_rc": brc}
    if ok:
        res["runs"] = {"directed": run_core(d)}
        for k, a in RUNS_TOP.items():
            res["runs"][f"top_{k}"] = run_harness(os.path.join(d, "top", "harness"), a, os.path.join(d, f"top_{k}.log"))
        R = res["runs"]
        res["columns"] = {
            "directed": verdict([R["directed"]["status"]]),
            "exhaustive4x4": verdict([R["top_exh44"]["status"]]),
            "vl_random": verdict([R["top_rnd1"]["status"], R["top_rnd2"]["status"]]),
        }
        run_sva(d, res)
    res["secs"] = round(time.time() - t0, 1)
    json.dump(res, open(rj, "w"), indent=1)
    cleanup(d)
    return res


def run_all(jobs, with_formal=False):
    t0 = time.time()
    meta = {"started": time.strftime("%Y-%m-%d %H:%M:%S"), "rtl_hash": rtl_hash(), "sva_hash": sva_hash()}
    # 1. mutants from the CURRENT rtl/: if rtl/ (or the harness/model) changed since the last campaign, every
    #    mutant dir is dropped (mutant ids are not stable across RTL edits); otherwise resume. A changed SVA file
    #    only re-runs the SVA column (do_mutant compares sva_hash).
    stamp = os.path.join(BUILD, "rtl_hash.txt")
    old = open(stamp).read().strip() if os.path.exists(stamp) else ""
    if old != meta["rtl_hash"]:
        for d in os.listdir(BUILD) if os.path.isdir(BUILD) else []:
            if re.fullmatch(r"m\d+", d):
                shutil.rmtree(os.path.join(BUILD, d))
        shutil.rmtree(os.path.join(BUILD, "formal_ref"), ignore_errors=True)
        subprocess.check_call([PY, os.path.join(ROOT, "mutation", "gen_mutants.py"), "--jobs", str(jobs)])
        os.makedirs(BUILD, exist_ok=True)
        open(stamp, "w").write(meta["rtl_hash"])
        meta["regenerated"] = True
    else:
        meta["regenerated"] = False
        print("rtl/ unchanged since the last campaign: resuming", flush=True)
    t1 = time.time()
    rc = sim_campaign(list(range(len(read_muts()) + 1)), jobs, force=False)
    if rc:
        return rc
    t2 = time.time()
    allr = json.load(open(os.path.join(BUILD, "results.json")))
    surv = [int(i) for i, r in allr.items() if int(i) and r.get("build_ok")
            and all(v == "survived" for v in r["columns"].values())]
    print(f"survivors of the 4 simulation columns: {surv}", flush=True)
    for i in range(1, len(read_muts()) + 1):   # stale second-stage results of mutants that are no longer survivors
        if i not in surv:
            for f in ("formal.json", "equiv.json", "pyuvm.json"):
                p = os.path.join(BUILD, f"m{i}", f)
                if os.path.exists(p):
                    os.remove(p)
    tp = time.time()
    if surv:   # pyuvm column (Icarus, tb/pyuvm copy), survivors only; mutant 0 sanity included
        subprocess.call([PY, os.path.join(ROOT, "mutation", "pyuvm_mutants.py"), "--ids",
                         "0," + ",".join(map(str, surv)), "--jobs", str(jobs)])
    meta["pyuvm_s"] = round(time.time() - tp)
    if surv and not with_formal:
        reason = ("not run: second-stage formal/equivalence is opt-in (--formal); smtbmc/PDR on the 6/16 build "
                  "needs several GB per job and was OOM-killed next to the concurrent formal/ runs")
        for i in [0] + surv:
            for f in ("formal.json", "equiv.json"):
                p = os.path.join(BUILD, f"m{i}", f)
                if os.path.exists(p):
                    os.remove(p)
        meta["formal"] = reason
        t3 = time.time()
    elif surv:
        ids = ",".join(map(str, surv))
        subprocess.call([PY, os.path.join(ROOT, "mutation", "formal_mutants.py"), "--ids", "0," + ids,
                         "--jobs", str(jobs), "--timeout", "600"])
        t3 = time.time()
        subprocess.call([PY, os.path.join(ROOT, "mutation", "equiv_check.py"), "--ids", "0," + ids,
                         "--jobs", str(jobs), "--timeout", "600"])
    else:
        t3 = time.time()
    t4 = time.time()
    meta.update(gen_s=round(t1 - t0), sim_s=round(t2 - t1), formal_s=round(t3 - t2 - meta["pyuvm_s"]), equiv_s=round(t4 - t3),
                total_s=round(time.time() - t0), survivors=surv, jobs=jobs)
    json.dump(meta, open(os.path.join(BUILD, "campaign_meta.json"), "w"), indent=1)
    subprocess.check_call([PY, os.path.join(ROOT, "mutation", "report.py")])
    print(f"campaign done in {meta['total_s']} s: {meta}", flush=True)
    return 0


def read_muts():
    return [l.strip() for l in open(os.path.join(ROOT, "mutation", "mutants.txt")) if l.startswith("mutate")]


def parse_ids(s, n):
    if not s:
        return list(range(n + 1))
    ids = []
    for part in s.split(","):
        if "-" in part:
            a, b = part.split("-"); ids += list(range(int(a), int(b) + 1))
        else:
            ids.append(int(part))
    return ids


def sim_campaign(ids, jobs, force):
    muts = read_muts()
    # mutant 0 (reference) first and alone: every method must pass on it
    if 0 in ids:
        r0 = do_mutant(0, None, force)
        cols = r0.get("columns", {})
        print("mutant 0 (reference):", cols, {k: v["status"] for k, v in r0.get("runs", {}).items()}, flush=True)
        if not r0["build_ok"] or any(v != "survived" for v in cols.values()):
            print("REFERENCE NETLIST DOES NOT PASS -- aborting", file=sys.stderr)
            return 2
        ids = [i for i in ids if i != 0]
    with ThreadPoolExecutor(jobs) as ex:
        futs = {ex.submit(do_mutant, i, muts[i - 1], force): i for i in ids}
        for f in as_completed(futs):
            r = f.result()
            print(f"m{r['id']:>3} {r['secs']:>6}s build_ok={r['build_ok']} {r.get('columns')} "
                  f"asserts={r.get('sva_asserts')}", flush=True)
    allr = {}
    for i in range(len(muts) + 1):
        p = os.path.join(BUILD, f"m{i}", "result.json")
        if os.path.exists(p):
            allr[i] = json.load(open(p))
    json.dump(allr, open(os.path.join(BUILD, "results.json"), "w"), indent=1)
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--formal", action="store_true",
                    help="with --all: also run formal_mutants.py + equiv_check.py on the survivors (memory-heavy)")
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--ids", default="")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    if a.all:
        return run_all(a.jobs, a.formal)
    return sim_campaign(parse_ids(a.ids, len(read_muts())), a.jobs, a.force)


if __name__ == "__main__":
    sys.exit(main())
