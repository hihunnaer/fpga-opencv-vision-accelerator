#!/usr/bin/env python3
"""Build sgm_top (D=16, PATHS=4, AW=10) with Icarus and run the cocotb tap tests.

    . .venv/bin/activate && python tb/cocotb/run.py [-k test_name_substring]

Build outputs go to build/cocotb/. Writes reports/cocotb.json with per-test,
per-tap compare counts and mismatches. Exits non-zero on any failure (test
failure, a tap that compared nothing, a SIM_ASSERT overflow message, or a
missing per-test result).
"""
import argparse
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
BUILD = os.path.join(ROOT, "build", "cocotb")
RESULTS = os.path.join(BUILD, "results")
REPORT = os.path.join(ROOT, "reports", "cocotb.json")

RTL_FILES = ["sdp_ram.sv", "sdp_banked.sv", "min_tree.sv", "argmin_tree.sv", "census5x5.sv", "census_win.sv",
             "cost_unit.sv", "path_h.sv", "path_diag.sv", "post_wta.sv", "sgm_core.sv", "median3x3.sv",
             "axil_regs.sv", "frame_guard.sv", "sgm_top.sv"]
PARAMS = {"D": 16, "PATHS": 4, "AW": 10}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-k", "--testcase", default=None, help="run only tests matching this regex")
    args = ap.parse_args()

    from cocotb_tools.runner import get_runner

    os.makedirs(BUILD, exist_ok=True)
    if os.path.isdir(RESULTS):
        for f in os.listdir(RESULTS):
            os.remove(os.path.join(RESULTS, f))
    os.environ["PYTHONPATH"] = os.pathsep.join([HERE, ROOT, os.environ.get("PYTHONPATH", "")])
    sys.path[:0] = [HERE, ROOT]

    t0 = time.time()
    runner = get_runner("icarus")
    runner.build(sources=[os.path.join(ROOT, "rtl", f) for f in RTL_FILES],
                 hdl_toplevel="sgm_top", includes=[os.path.join(ROOT, "rtl")],
                 defines={"SIM_ASSERT": 1}, parameters=PARAMS, build_dir=BUILD,
                 timescale=("1ns", "1ps"), always=True, log_file=os.path.join(BUILD, "build.log"))
    t_build = time.time() - t0
    xml_path = os.path.join(BUILD, "results.xml")
    sim_log = os.path.join(BUILD, "sim.log")
    runner.test(test_module="test_taps", hdl_toplevel="sgm_top", build_dir=BUILD, test_dir=BUILD,
                results_xml=xml_path, test_filter=args.testcase, timescale=("1ns", "1ps"),
                extra_env={"TAP_RESULTS_DIR": RESULTS}, log_file=sim_log)
    t_total = time.time() - t0

    # pass/fail per test from the JUnit XML
    xml_tests = {}
    for tc in ET.parse(xml_path).getroot().iter("testcase"):
        failed = tc.find("failure") is not None or tc.find("error") is not None
        xml_tests[tc.get("name")] = dict(passed=not failed, sim_time_ns=tc.get("sim_time_ns"),
                                         wall_s=tc.get("time"))

    with open(sim_log) as fh:
        log = fh.read()
    overflow = re.findall(r".*overflow.*", log)

    failures = []
    tests = {}
    for name, x in sorted(xml_tests.items()):
        short = name[len("test_"):] if name.startswith("test_") else name
        rpath = os.path.join(RESULTS, f"{short}.json")
        entry = dict(x)
        if os.path.exists(rpath):
            with open(rpath) as fh:
                res = json.load(fh)
            entry.update({k: v for k, v in res.items() if k not in ("test",)})
            for tap, r in res["taps"].items():
                if r["compared_values"] <= 0:
                    failures.append(f"{name}: tap {tap} compared nothing")
                if r["mismatches"]:
                    failures.append(f"{name}: tap {tap} {r['mismatches']} mismatches")
        else:
            failures.append(f"{name}: no per-test result file")
        if not x["passed"]:
            failures.append(f"{name}: cocotb reported failure")
        tests[name] = entry
    if not xml_tests:
        failures.append("no tests ran")
    if overflow:
        failures.append(f"SIM_ASSERT messages: {overflow[:3]}")

    totals = {}
    for e in tests.values():
        for tap, r in e.get("taps", {}).items():
            t = totals.setdefault(tap, dict(compared_pixels=0, compared_values=0, mismatches=0))
            for k in t:
                t[k] += r[k]
    report = dict(simulator="icarus", params=PARAMS, build_s=round(t_build, 1), total_s=round(t_total, 1),
                  passed=not failures, failures=failures, tap_totals=totals, tests=tests)
    os.makedirs(os.path.dirname(REPORT), exist_ok=True)
    with open(REPORT, "w") as fh:
        json.dump(report, fh, indent=1)

    print(f"\n{'tap':12s} {'pixels':>8s} {'values':>8s} {'mismatch':>8s}")
    for tap, t in totals.items():
        print(f"{tap:12s} {t['compared_pixels']:8d} {t['compared_values']:8d} {t['mismatches']:8d}")
    for name, e in tests.items():
        wt = e.get("wta_ties", {})
        print(f"{name:28s} {'PASS' if e['passed'] else 'FAIL'}  cycles={e.get('cycles')}  "
              f"wall={e.get('wall_s')}s  wta_ties={wt.get('ties')}")
    print(f"total {t_total:.1f}s (build {t_build:.1f}s) -> {REPORT}")
    if failures:
        print("FAILED:\n  " + "\n  ".join(failures))
        return 1
    print("ALL PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
