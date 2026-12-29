#!/usr/bin/env python3
"""pyuvm column for mutation survivors: tb/pyuvm (cocotb 2 + pyuvm on Icarus) on ccl_top with the mutant netlist
in place of rtl/cca_core.sv + rtl/eof_scanner.sv.

The pyuvm env writes coverage under <repo_root>/reports/coverage/runs, where repo_root is two directories above
its own source files. So that mutant runs do not mix into the project's coverage closure, the Python sources of
tb/pyuvm are copied to build/mutation/pyuvm_root/tb/pyuvm and run from there (the golden model is still imported
from the repo). Tests: DirectedTest and RandomTest, seed 1, default frame counts.

Usage: pyuvm_mutants.py --ids 0,17,18 [--jobs 3] [--timeout 1800] [--force]
Writes build/mutation/m<id>/pyuvm.json; mutant 0 must pass, otherwise the column is "not-run".
"""
import argparse, glob, json, os, shutil, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(ROOT, "build", "mutation")
SRC = os.path.join(ROOT, "tb", "pyuvm")
COPY_ROOT = os.path.join(BUILD, "pyuvm_root")
TBD = os.path.join(COPY_ROOT, "tb", "pyuvm")
FRONT = ["sdp_ram.sv", "axil_regs.sv", "axis_skid.sv", "frame_guard.sv", "morph_open3.sv", "record_fifo.sv",
         "ccl_top.sv"]
TESTS = ["DirectedTest", "RandomTest"]


def stage_tb():
    shutil.rmtree(COPY_ROOT, ignore_errors=True)
    os.makedirs(TBD)
    for f in glob.glob(os.path.join(SRC, "*.py")) + [os.path.join(SRC, "Makefile.sim")]:
        shutil.copy(f, TBD)


def run_test(mid, test, timeout):
    d = os.path.join(BUILD, f"m{mid}")
    net = os.path.join(d, "cca_core_mut.v")
    srcs = " ".join([os.path.join(ROOT, "rtl", f) for f in FRONT] + [net])
    env = dict(os.environ, PYTHONPATH=f"{ROOT}:{TBD}:" + os.environ.get("PYTHONPATH", ""), SEED="1", NFRAMES="0",
               CCL_MAX_W="64", CCL_MAX_LABELS="256")
    log = os.path.join(d, f"pyuvm_{test}.log")
    cmd = ["make", "-f", "Makefile.sim", "SIM=icarus", "COCOTB_TOPLEVEL=ccl_top", "COCOTB_TEST_MODULES=test_ccl",
           f"VERILOG_SOURCES={srcs}", f"SIM_BUILD={os.path.join(d, 'pyuvm_build')}",
           "EXTRA_PARAMS=-Pccl_top.MAX_W=64 -Pccl_top.MAX_LABELS=256", f"COCOTB_TEST_FILTER={test}",
           f"COCOTB_RESULTS_FILE={os.path.join(d, f'pyuvm_{test}.xml')}"]
    t0 = time.time()
    with open(log, "w") as f:
        p = subprocess.Popen(cmd, cwd=TBD, env=env, stdout=f, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            p.wait(timeout=timeout)
            st = None
        except subprocess.TimeoutExpired:
            import signal
            os.killpg(p.pid, signal.SIGKILL); p.wait()
            st = "timeout"
    out = open(log, errors="replace").read()
    if st is None:
        st = "pass" if "FAIL=0" in out and "PASS=1" in out else "fail" if "FAIL=1" in out else "error"
    return {"status": st, "secs": round(time.time() - t0, 1)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", required=True)
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    ids = [int(x) for x in a.ids.split(",")]
    todo = [i for i in ids if a.force or not os.path.exists(os.path.join(BUILD, f"m{i}", "pyuvm.json"))]
    if not todo:
        return 0
    stage_tb()
    # the build dir is shared by both tests of a mutant: build once, then run the tests
    jobs = [(i, t) for i in todo for t in TESTS]

    def one(j):
        return j, run_test(j[0], j[1], a.timeout)
    res = {i: {"id": i, "tests": {}} for i in todo}
    for i in todo:   # compile each mutant first (serial per mutant, parallel across mutants)
        shutil.rmtree(os.path.join(BUILD, f"m{i}", "pyuvm_build"), ignore_errors=True)
    with ThreadPoolExecutor(a.jobs) as ex:
        # first test of each mutant (builds sim.vvp), then the second
        for (i, t), r in ex.map(one, [j for j in jobs if j[1] == TESTS[0]]):
            res[i]["tests"][t] = r
        for (i, t), r in ex.map(one, [j for j in jobs if j[1] != TESTS[0]]):
            res[i]["tests"][t] = r
    ref = res.get(0) or (json.load(open(os.path.join(BUILD, "m0", "pyuvm.json")))
                         if os.path.exists(os.path.join(BUILD, "m0", "pyuvm.json")) else None)
    ref_ok = ref is not None and all(v["status"] == "pass" for v in ref["tests"].values())
    for i, r in res.items():
        sts = [v["status"] for v in r["tests"].values()]
        r["column"] = ("killed" if "fail" in sts else "killed-timeout" if "timeout" in sts
                       else "survived" if all(s == "pass" for s in sts) else "not-run")
        if i and not ref_ok:
            r["column"] = "not-run"; r["reason"] = "reference (mutant 0) does not pass the pyuvm tests"
        json.dump(r, open(os.path.join(BUILD, f"m{i}", "pyuvm.json"), "w"), indent=1)
        print(i, r["column"], {k: (v["status"], v["secs"]) for k, v in r["tests"].items()}, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
