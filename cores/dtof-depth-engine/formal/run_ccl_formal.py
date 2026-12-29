#!/usr/bin/env python3
"""Runner for formal/ccl_blob.sby (stretch 5) -> reports/formal_ccl.log, reports/json/ccl_formal.json.

Required: bmc, bmc_ovf (BOUNDED, abc bmc3, depth in the .sby) PASS; cover, cover_ovf: every cover reached.
Informational: prove (abc pdr, unbounded attempt) with a time limit; its result (PASS / timeout / ...) is
reported as is and only a PASS would be called unbounded.
"""
import concurrent.futures as cf
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SBY = ROOT / "tools" / "sby" / "bin" / "sby"
TASKS = {"bmc": (1200, True), "bmc_ovf": (1200, True), "cover": (1200, True), "cover_ovf": (1200, True),
         "reach_union": (600, True),   # EXPECTED to fail: witness depth of the first union
         "prove": (int(os.environ.get("CCL_FV_PDR_TO", "900")), False)}


def sby_python():
    """sby needs `click`; the venv may not have it, the system python usually does."""
    for p in (sys.executable, shutil.which("python3") or "", "/usr/bin/python3"):
        if p and subprocess.run([p, "-c", "import click"], capture_output=True).returncode == 0:
            return p
    return sys.executable


def main():
    py = sby_python()

    def one(t, to, req):
        t0 = time.time()
        p = subprocess.Popen([py, str(SBY), "-f", "ccl_blob.sby", t], cwd=HERE, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, start_new_session=True)
        try:
            out, _ = p.communicate(timeout=to)
            rc = p.returncode
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)            # whole tree (sby, yosys-abc / smtbmc)
            out, _ = p.communicate()
            rc = -9
        dt = time.time() - t0
        st = "TIMEOUT" if rc == -9 else ("PASS" if re.search(r"DONE \(PASS", out) else
                                         ("FAIL" if re.search(r"DONE \((FAIL|ERROR|UNKNOWN)", out) else f"rc={rc}"))
        reached = [dict(src=m.group(1), step=int(m.group(2)))
                   for m in re.finditer(r"Reached cover statement at (\S+) .*in step (\d+)", out)]
        if t == "reach_union":       # abc bmc3 counterexample = the witness; any other outcome is a failure
            m = re.search(r"asserted in frame (\d+)", out)
            st = "WITNESS" if (m and re.search(r"Status returned by engine: FAIL", out)) else st
            reached = [dict(src="rtl/ccl_blob.sv FV_REACH_UNION (st == S_UPD2)", step=int(m.group(1)))] if m else []
        unreached = len(re.findall(r"Unreached cover statement", out))
        sb = open(HERE / "ccl_blob.sby").read()
        m = re.search(rf"^{t}: depth (\d+)", sb, re.M)
        depth = int(m.group(1)) if m else None
        res_t = (dict(task=t, status=st, required=req, secs=round(dt, 1), depth=depth,
                        method={"bmc": "bounded (abc bmc3)", "cover": "cover (smtbmc z3)", "reach": "witness (abc bmc3)",
                                "prove": "unbounded attempt (abc pdr)"}[t.split("_")[0]],
                        covers_reached=reached, covers_unreached=unreached))
        shutil.rmtree(HERE / f"ccl_blob_{t}", ignore_errors=True)     # sby work dir (not committed)
        print(f"ccl formal {t:10s} {st:8s} {dt:6.0f} s depth {depth} covers {len(reached)} reached / {unreached} unreached")
        return res_t, f"===== {t}: {st} ({dt:.0f} s)\n" + "\n".join(out.splitlines()[-25:])

    with cf.ThreadPoolExecutor(len(TASKS)) as ex:      # all tasks in parallel (each is single-threaded)
        rl = list(ex.map(lambda kv: one(kv[0], *kv[1]), TASKS.items()))
    res, log = [r for r, _ in rl], [g for _, g in rl]
    ok = all((r["status"] == "PASS" or (r["task"] == "reach_union" and r["status"] == "WITNESS" and r["covers_reached"]))
             and r["covers_unreached"] == 0 for r in res if r["required"])
    out = dict(generated_unix=time.time(), pass_=ok, tasks=res,
               unbounded=any(r["task"] == "prove" and r["status"] == "PASS" for r in res))
    (ROOT / "reports" / "json").mkdir(parents=True, exist_ok=True)
    json.dump(out, open(ROOT / "reports" / "json" / "ccl_formal.json", "w"), indent=1)
    open(ROOT / "reports" / "formal_ccl.log", "w").write("\n\n".join(log) + "\n")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
