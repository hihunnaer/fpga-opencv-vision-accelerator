#!/usr/bin/env python3
"""Run every SymbiYosys task of the formal gate, then the RTL mutants.

  python formal/run_formal.py [-j 2] [--no-mutants] [--only TARGET]

Work directories go to build/formal/<target>_<task>.  Each task's result is
read from its `status` file ("<STATUS> <rc> <secs>"); rc == 0 means "as
expected" (sby compares against the task's `expect` option).  Writes the
gate reports/gates/formal.json via scripts/gate.py::write_gate.
"""
import argparse, os, re, shutil, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, HERE)
from gate import write_gate          # noqa: E402
from mutants import MUTANTS          # noqa: E402

SBY = os.path.join(ROOT, "tools", "sby", "bin", "sby")
WORK = os.path.join(ROOT, "build", "formal")
TIMEOUT = 900                        # s per task

# (target, task, role) -- role: proof | cover | xfail (expected FAIL, a documented finding)
# Long tasks first so that two workers stay balanced.
JOBS = [
    ("frame_guard", "bmc",        "proof"),
    ("frame_guard", "emb_bmc",    "proof"),
    ("skid_buffer", "emb_bmc",    "proof"),
    ("frame_guard", "cover",      "cover"),
    ("frame_guard", "prove",      "proof"),
    ("frame_guard", "prove_bb",   "proof"),
    ("frame_guard", "kind",       "proof"),
    ("frame_guard", "emb_prove",  "proof"),
    ("frame_guard", "rst_quiet",  "proof"),
    ("frame_guard", "drop_ready", "xfail"),
    ("frame_guard", "cfg_oob",    "proof"),
    ("frame_guard", "cfg_big",    "proof"),
    ("skid_buffer", "bmc",        "proof"),
    ("skid_buffer", "prove",      "proof"),
    ("skid_buffer", "kind",       "proof"),
    ("skid_buffer", "cover",      "cover"),
    ("shadow_regs", "bmc",        "proof"),
    ("shadow_regs", "prove",      "proof"),
    ("shadow_regs", "kind",       "proof"),
    ("shadow_regs", "cover",      "cover"),
    ("shadow_regs", "emb_bmc",    "proof"),
    ("shadow_top",  "prove",      "proof"),
    ("shadow_top",  "bmc",        "proof"),
    ("shadow_top",  "cover",      "cover"),
]


def task_cfg(sby_file, task):
    """mode / depth / engine of one task, from `sby --dumpcfg`."""
    out = subprocess.run([SBY, "--dumpcfg", sby_file, task], capture_output=True,
                         text=True, cwd=os.path.dirname(sby_file)).stdout
    sect, mode, depth, engine = None, None, None, None
    for line in out.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"\[(\w+)\]", line)
        if m:
            sect = m.group(1)
            continue
        if sect == "options":
            k, _, v = line.partition(" ")
            if k == "mode":
                mode = v.strip()
            elif k == "depth":
                depth = int(v)
        elif sect == "engines" and engine is None:
            engine = line
    if engine and engine.startswith("abc pdr"):
        depth = None                  # unbounded; depth is not used by pdr
    elif mode == "prove" and depth is None:
        depth = 20                    # sby default induction depth
    elif mode in ("bmc", "cover") and depth is None:
        depth = 20
    return mode, depth, engine


def run_sby(sby_file, task, workdir):
    t0 = time.time()
    log = os.path.join(WORK, os.path.basename(workdir) + ".log")
    with open(log, "w") as f:
        try:
            subprocess.run([SBY, "-f", "-d", workdir, sby_file, task], stdout=f,
                           stderr=subprocess.STDOUT, cwd=os.path.dirname(sby_file),
                           timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            subprocess.run(["pkill", "-f", workdir])
            return "TIMEOUT", -1, time.time() - t0
    secs = time.time() - t0
    try:
        st = open(os.path.join(workdir, "status")).read().split()
        return st[0], int(st[1]), secs
    except (OSError, IndexError, ValueError):
        return "ERROR", -1, secs


def run_job(job):
    target, task, role = job
    sby_file = os.path.join(HERE, target + ".sby")
    mode, depth, engine = task_cfg(sby_file, task)
    status, rc, secs = run_sby(sby_file, task, os.path.join(WORK, f"{target}_{task}"))
    ok = rc == 0 and (status == "FAIL" if role == "xfail" else status == "PASS")
    return dict(target=target, task=task, role=role, mode=mode, depth=depth, engine=engine,
                status=status, expected="FAIL" if role == "xfail" else "PASS", ok=ok,
                seconds=round(secs, 1))


def make_mutant_sby(m):
    """Scratch RTL copy + .sby pointing at it (absolute paths)."""
    src = os.path.join(ROOT, "rtl", m["file"])
    txt = open(src).read()
    if txt.count(m["old"]) != 1:
        return None
    d = os.path.join(WORK, "mutants", m["name"])
    os.makedirs(d, exist_ok=True)
    mfile = os.path.join(d, m["file"])
    with open(mfile, "w") as f:
        f.write(txt.replace(m["old"], m["new"]))
    sby = open(os.path.join(HERE, m["target"] + ".sby")).read()
    head, _, files = sby.partition("[files]")
    out = []
    for line in files.splitlines():
        s = line.strip()
        if s == "../rtl/" + m["file"]:
            out.append(mfile)
        elif s and not s.startswith("#"):
            out.append(os.path.join(HERE, s))
        else:
            out.append(line)
    path = os.path.join(d, m["target"] + ".sby")
    with open(path, "w") as f:
        f.write(head + "[files]" + "\n".join(out) + "\n")
    return path


def run_mutant(m):
    path = make_mutant_sby(m)
    if path is None:
        return dict(name=m["name"], target=m["target"], desc=m["desc"], result="stale", seconds=0)
    wd = os.path.join(WORK, "mutants", m["name"], "run")
    status, rc, secs = run_sby(path, m["check"], wd)
    result = {"FAIL": "killed", "PASS": "SURVIVED"}.get(status, status.lower())
    # which assertions caught it (file:line)
    by = []
    try:
        for line in open(os.path.join(wd, "logfile.txt")):
            # "Assert failed in <mod>: <file>:<l0>.<c0>-<l1>.<c1>": the statement is on l1
            mm = re.search(r"Assert failed in \S+ (\S+?):\d+\.\d+-(\d+)\.", line)
            if mm and f"{mm.group(1)}:{mm.group(2)}" not in by:
                by.append(f"{mm.group(1)}:{mm.group(2)}")
    except OSError:
        pass
    return dict(name=m["name"], target=m["target"], desc=m["desc"], task=m["check"],
                result=result, killed_by=by, seconds=round(secs, 1))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-j", type=int, default=2, help="parallel solver runs (default 2)")
    ap.add_argument("--no-mutants", action="store_true")
    ap.add_argument("--only", help="run only this target (no gate written)")
    a = ap.parse_args()
    os.makedirs(WORK, exist_ok=True)
    t0 = time.time()
    jobs = [j for j in JOBS if not a.only or j[0] == a.only]
    with ThreadPoolExecutor(a.j) as ex:
        res = list(ex.map(run_job, jobs))
    muts = []
    if not a.no_mutants:
        ms = [m for m in MUTANTS if not a.only or m["target"] == a.only]
        shutil.rmtree(os.path.join(WORK, "mutants"), ignore_errors=True)
        with ThreadPoolExecutor(a.j) as ex:
            muts = list(ex.map(run_mutant, ms))
    total = time.time() - t0

    print(f"\n{'target':12} {'task':11} {'role':6} {'mode':6} {'depth':>5} {'engine':16} "
          f"{'status':8} {'secs':>6}")
    for r in res:
        print(f"{r['target']:12} {r['task']:11} {r['role']:6} {r['mode']:6} "
              f"{str(r['depth'] or '-'):>5} {r['engine']:16} {r['status']:8} {r['seconds']:6.1f}"
              f"{'' if r['ok'] else '   <-- expected ' + r['expected']}")
    if muts:
        print(f"\n{'mutant':24} {'target':12} {'result':9} {'secs':>5}  description")
        for m in muts:
            print(f"{m['name']:24} {m['target']:12} {m['result']:9} {m['seconds']:5.1f}  {m['desc']}"
                  + (f"  [{' '.join(m.get('killed_by', []))}]" if m.get('killed_by') else ""))
    print(f"\ntotal {total:.0f} s")

    if a.only:
        return 0 if all(r["ok"] for r in res) else 1

    metrics = {}
    for r in res:
        metrics.setdefault(r["target"], {})[r["task"]] = {
            k: r[k] for k in ("role", "mode", "depth", "engine", "status", "expected", "seconds")}
    killed = sum(m["result"] == "killed" for m in muts)
    applied = [m for m in muts if m["result"] != "stale"]
    stale = [m["name"] for m in muts if m["result"] == "stale"]
    survived = [m["name"] for m in applied if m["result"] != "killed"]
    metrics["mutation"] = dict(total=len(muts), applied=len(applied), killed=killed,
                               survived=survived, stale=stale,
                               per_mutant={m["name"]: dict(result=m["result"], killed_by=m.get("killed_by", []))
                                           for m in muts})
    metrics["total_seconds"] = round(total, 1)
    bad = [f"{r['target']}.{r['task']}={r['status']}" for r in res if not r["ok"]]
    per_target_mut = {t: sum(m["result"] == "killed" for m in muts if m["target"] == t)
                      for t in ("skid_buffer", "frame_guard", "shadow_regs", "shadow_top")}
    # every mutant must apply and be killed: a stale mutant (RTL edited so that its `old` text no longer
    # matches) silently shrinks the mutation set, so it fails the gate (review round 1, F9)
    # --no-mutants (quick iteration) never yields a passing gate: the gate requires the mutants to run
    # (review round 2, N9)
    mut_ok = (not a.no_mutants and not survived and not stale and len(applied) == len(MUTANTS)
              and all(v > 0 for v in per_target_mut.values()))
    metrics["mutation"]["mutants_run"] = not a.no_mutants
    passed = not bad and mut_ok
    xf = [f"{r['target']}.{r['task']}" for r in res if r["role"] == "xfail"]
    note = (f"{sum(r['ok'] for r in res)}/{len(res)} tasks as expected; "
            f"mutants killed {killed}/{len(applied)}"
            + (f" (STALE -> gate FAIL: {', '.join(stale)})" if stale else "")
            + (f"; unexpected: {', '.join(bad)}" if bad else "")
            + (f"; survived: {', '.join(survived)}" if survived else "")
            + ("; MUTANTS NOT RUN (--no-mutants) -> gate FAIL" if a.no_mutants else "")
            + f"; expected-FAIL findings: {', '.join(xf)}")
    write_gate("formal", passed, metrics=metrics, note=note)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
