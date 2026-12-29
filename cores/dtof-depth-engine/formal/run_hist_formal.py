#!/usr/bin/env python3
"""Run the hist_unit SymbiYosys tasks and write reports/json/formal.json + reports/formal_hist.log.

Pass rule (`required_ok` in the json, exit status): every task that ran must PASS, and the
required tasks (REQUIRED below: k-induction proofs, BMC, covers, incl. the LOG2B_P=5 / free-L
partial-scan tasks) must all have run and PASSed. A cover task with an unreached cover reports
FAIL (sby) and therefore fails the run.

The abc pdr tasks `prove` / `prove_pc` are not run by default: pdr does not converge on this model
(docs/bug_log_hist.md #8). They stay runnable: HIST_FV_TASKS="prove" (or as arguments); when run,
a pdr TIMEOUT is reported as UNKNOWN-style status and is not required.

Tasks run in parallel (HIST_FV_JOBS, default 4).

Environment: HIST_FV_TASKS (task list), HIST_FV_JOBS, HIST_FV_KIND_TO [900], HIST_FV_PDR_TO [600],
HIST_FV_BMC_TO [1800], HIST_FV_COVER_TO [1800] (seconds).
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SBY = ROOT / "tools" / "sby" / "bin" / "sby"
SBYFILE = "hist_conservation.sby"
SVH_LINES = (HERE / "hist_unit_fv.svh").read_text().splitlines()

# task -> (wall-clock limit [s], what it is)
TASKS = {
    "kind":     (int(os.environ.get("HIST_FV_KIND_TO", "900")),
                 "unbounded, smtbmc z3 k-induction (P1-P4 + invariants)"),
    "prove":    (int(os.environ.get("HIST_FV_PDR_TO", "600")),
                 "unbounded, abc pdr (P1-P4 + invariants)"),
    "prove_pc": (int(os.environ.get("HIST_FV_PDR_TO", "900")),
                 "unbounded, abc pdr, incl. 20-bit sc_pc shadow"),
    "kind_pc":  (int(os.environ.get("HIST_FV_KIND_TO", "900")),
                 "unbounded, smtbmc z3 k-induction, incl. 20-bit sc_pc shadow"),
    "bmc":      (int(os.environ.get("HIST_FV_BMC_TO", "1800")),
                 "bounded, smtbmc z3"),
    "cover":    (int(os.environ.get("HIST_FV_COVER_TO", "1800")),
                 "reachability, smtbmc z3"),
    "kind_l5":  (int(os.environ.get("HIST_FV_KIND_TO", "900")),
                 "LOG2B_P=5, L free in {4,5}: unbounded, smtbmc z3 k-induction (P1-P4 + "
                 "invariants incl. partial-scan / stale-bin invariants)"),
    "bmc_l5":   (int(os.environ.get("HIST_FV_BMC_TO", "1800")),
                 "LOG2B_P=5, L free in {4,5}: bounded, abc bmc3"),
    "cover_l5": (int(os.environ.get("HIST_FV_COVER_TO", "1800")),
                 "LOG2B_P=5, L free in {4,5}: reachability of the base covers and of a completed "
                 "partial (L=4) scan, smtbmc z3"),
    "cover_l5_deep": (int(os.environ.get("HIST_FV_COVER_TO", "1800")),
                      "LOG2B_P=5: cover_l5 + an upper-bin count in an L=5 scan after a partial "
                      "scan (step ~70), smtbmc z3"),
    # stretch 3: hist_unit4 (BPC_P = 4, banked memory, 4-bin scan beats), formal/hist_unit4_fv.svh
    "kind4":    (int(os.environ.get("HIST_FV_KIND_TO", "900")),
                 "hist_unit4, LOG2B_P=4: unbounded, smtbmc z3 k-induction (P1-P4 + invariants incl. "
                 "H1/H2 forwarding with bank id, H5 drain, H6 clear, H7 swap)"),
    "bmc4":     (int(os.environ.get("HIST_FV_BMC_TO", "1800")),
                 "hist_unit4, LOG2B_P=4: bounded, smtbmc z3"),
    "cover4":   (int(os.environ.get("HIST_FV_COVER_TO", "1800")),
                 "hist_unit4, LOG2B_P=4: reachability (saturated tracked bin scanned, pend / last-pop "
                 "overlap), smtbmc z3"),
}
DEFAULT_TASKS = "kind kind_pc bmc cover kind_l5 bmc_l5 cover_l5 kind4 bmc4 cover4"
REQUIRED = DEFAULT_TASKS.split()
NOT_RUN_NOTE = {
    "cover_l5_deep": "not run by default (smtbmc needs > 10 min to step ~70); the deep cover was "
                     "reached once, see docs/bug_log_hist.md #10; HIST_FV_TASKS=cover_l5_deep",
    "prove": "not run by default (abc pdr does not converge, see docs/bug_log_hist.md #8); "
             "HIST_FV_TASKS=prove to run",
    "prove_pc": "not run by default (abc pdr does not converge, see docs/bug_log_hist.md #8); "
                "HIST_FV_TASKS=prove_pc to run",
}


def descendants(pid):
    """All descendant pids (via /proc), so solvers in their own process groups die too."""
    kids = {}
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                ppid = int((d / "stat").read_text().rsplit(")", 1)[1].split()[1])
            except (OSError, IndexError, ValueError):
                continue
            kids.setdefault(ppid, []).append(int(d.name))
    out, todo = [], [pid]
    while todo:
        q = todo.pop()
        for c in kids.get(q, []):
            out.append(c)
            todo.append(c)
    return out


def kill_tree(pid):
    for q in [pid] + descendants(pid):
        try:
            os.kill(q, signal.SIGKILL)
        except OSError:
            pass


def run_task(task, limit):
    wd = HERE / f"hist_conservation_{task}"
    if wd.exists():
        shutil.rmtree(wd)
    t0 = time.time()
    # own process group, so a timeout also kills the solver children (yosys-abc, z3)
    # sby / yosys-smtbmc are `#!/usr/bin/env python3` scripts that need the system Python (click,
    # yosys python modules): drop the venv that the Makefile puts first on PATH
    env = dict(os.environ)
    venv = str(ROOT / ".venv")
    env["PATH"] = os.pathsep.join(d for d in env.get("PATH", "").split(os.pathsep)
                                  if not d.startswith(venv))
    env.pop("VIRTUAL_ENV", None)
    p = subprocess.Popen([str(SBY), "-f", SBYFILE, task], cwd=HERE, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, start_new_session=True, env=env)
    try:
        out, _ = p.communicate(timeout=limit)
        timed_out = False
    except subprocess.TimeoutExpired:
        kill_tree(p.pid)
        out, _ = p.communicate()
        timed_out = True
    wall = round(time.time() - t0, 1)
    log = (wd / "logfile.txt").read_text() if (wd / "logfile.txt").exists() else out
    m = re.search(r"DONE \((\w+), rc=(\d+)\)", log)
    status = m.group(1) if m else ("TIMEOUT" if timed_out else "ERROR")
    info = dict(task=task, status=status, wall_s=wall, limit_s=limit, what=TASKS[task][1])
    frames = re.findall(r"engine_0: (\d+) : ", log)          # abc pdr frame lines
    if frames:
        info["pdr_frames_reached"] = int(frames[-1])
        ft = re.findall(r"engine_0: \d+ : .*?([\d.]+) sec", log)
        if ft:
            info["pdr_last_frame_at_s"] = float(ft[-1])
    steps = re.findall(r"Checking assertions in step (\d+)", log)
    if steps:
        info["bmc_depth_checked"] = int(steps[-1])
    bframes = re.findall(r"engine_0: (\d+) \+ :.*?([\d.]+) sec", log)     # abc bmc3
    if bframes:
        info["abc_frames_clean"] = int(bframes[-1][0]) + 1                  # frames 0 .. N, no cex
        info["abc_last_frame_at_s"] = float(bframes[-1][1])
    m3 = re.search(r"Assert failed in \S+: (\S+)", log)
    if m3 or "BMC failed" in log:
        info["failed_assert"] = m3.group(1) if m3 else "?"
    covs, step = [], None
    for ln in log.splitlines():
        m2 = re.search(r"Checking cover reachability in step (\d+)", ln)
        if m2:
            step = int(m2.group(1))
        # Yosys reports the cover's span as <line.col>-<line.col>; the end line is the cover's line
        m2 = re.search(r"Reached cover statement at .*hist_unit_fv\.svh:[\d.]+-(\d+)\.", ln)
        if m2:
            n = int(m2.group(1))
            covs.append(dict(svh_line=n, label=SVH_LINES[n - 1].strip()[:90], step=step))
    if covs:
        info["covers_reached"] = covs
    unreached = re.findall(r"Unreached cover statement at .*hist_unit_fv\.svh:[\d.]+-(\d+)\.", log)
    if unreached:
        info["covers_unreached_svh_lines"] = [int(u) for u in unreached]
    if "successful proof by k-induction" in log:
        info["method"] = "k-induction"
    if "returned pass" in log and task.startswith("prove"):
        info["method"] = "pdr"
    return info, log


def main():
    t_start = time.time()
    only = sys.argv[1:] or os.environ.get("HIST_FV_TASKS", DEFAULT_TASKS).split()
    jobs = max(1, int(os.environ.get("HIST_FV_JOBS", "4")))
    with ThreadPoolExecutor(max_workers=jobs) as ex:
        futs = {t: ex.submit(run_task, t, TASKS[t][0]) for t in only}
        done = {t: f.result() for t, f in futs.items()}
    results, logs = [], []
    for t in only:
        info, log = done[t]
        results.append(info)
        logs.append(f"==== {t}: {info}\n{log}")
        extra = ""
        if "abc_frames_clean" in info:
            extra = f" frames {info['abc_frames_clean']}"
        elif "bmc_depth_checked" in info and t.startswith("bmc"):
            extra = f" steps 0..{info['bmc_depth_checked']}"
        if "pdr_frames_reached" in info:
            extra = f" pdr frames {info['pdr_frames_reached']}"
        if t.startswith("cover"):
            extra = f" covers {len(info.get('covers_reached', []))} reached, " \
                    f"{len(info.get('covers_unreached_svh_lines', []))} unreached"
        print(f"formal hist {t}: {info['status']} ({info['wall_s']} s){extra}", flush=True)
    failed = [r for r in results if r["status"] in ("FAIL", "ERROR")]
    status = {r["task"]: r["status"] for r in results}
    missing = [t for t in REQUIRED if status.get(t) != "PASS"]
    # pdr tasks may time out (UNKNOWN-style) when explicitly requested; everything else must PASS
    bad = [r["task"] for r in results
           if r["status"] != "PASS" and not (r["task"].startswith("prove")
                                              and r["status"] == "TIMEOUT")]
    ok = not failed and not missing and not bad
    proved = [r["task"] for r in results
              if r["status"] == "PASS" and (r["task"].startswith("kind")
                                            or r["task"].startswith("prove"))]
    summary = dict(
        block="hist_unit", harness="formal/hist_conservation.sby + formal/hist_unit_fv.svh",
        generated_unix=round(t_start, 1),
        params=dict(base=dict(LOG2B_P=4, B=16, CNT_W=4, CFG_W=1, L="4 (clamped; = LOG2B_P)"),
                    l5=dict(LOG2B_P=5, B_P=32, CNT_W=4, CFG_W=1,
                            L="in_l free, clamped to {4,5}; constant within a pixel (assumed)")),
        assumptions_l5=["L constant within a pixel (dtof_top: cur_l changes only on a SOF "
                        "first beat)",
                        "accepted photon bin < 1<<L (dtof_top: bin = tdc >> (10-L))"],
        properties=["P1 conservation: scanned Hc[t] == min(#photons in bin t, 2^CNT_W-1), "
                    "t = anyconst bin",
                    "P2 one scan per completed pixel, in order, exactly 1<<L beats, "
                    "sc_first/sc_last exact, <=2 outstanding pixels",
                    "P3 in_ready never low mid-pixel, low during init",
                    "P4 sc_l (and sc_pc in *_pc tasks) match the pixel",
                    "(l5) INV: tracked bin outside 0..(1<<L)-1 of a pixel has count 0 and its "
                    "bank word is 0 (no stale count after a partial scan)"],
        pass_rule=("every task run must PASS (an explicitly requested pdr task may TIMEOUT); "
                   "required: " + " ".join(REQUIRED)),
        required=REQUIRED,
        required_ok=ok,
        proved_unbounded_by=proved,
        not_run={t: n for t, n in NOT_RUN_NOTE.items() if t not in only},
        tasks=results,
        passed=sum(r["status"] == "PASS" for r in results),
        failed=len(failed),
        unknown=sum(r["status"] not in ("PASS", "FAIL", "ERROR") for r in results),
    )
    (ROOT / "reports" / "json").mkdir(parents=True, exist_ok=True)
    jf = ROOT / "reports" / "json" / "formal.json"
    # formal.json may be shared with other blocks: keep their entries, replace ours
    data = {}
    if jf.exists():
        try:
            data = json.loads(jf.read_text())
        except ValueError:
            data = {}
    if not isinstance(data, dict):
        data = {}
    data["hist_unit"] = summary
    jf.write_text(json.dumps(data, indent=1) + "\n")
    (ROOT / "reports" / "formal_hist.log").write_text("\n\n".join(logs) + "\n")
    print(f"formal hist: {summary['passed']} pass, {summary['failed']} fail, "
          f"{summary['unknown']} unknown; required not PASS: {missing or 'none'} -> "
          f"{'OK' if ok else 'FAILED'}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
