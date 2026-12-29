#!/usr/bin/env python3
"""Build + run the dtof_top cocotb suite on Icarus (LOG2B_P = 6, SIM_ASSERT).

Writes reports/json/top_cocotb.json and reports/top_cocotb.log. Exits non-zero on any failure.
"""
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from cocotb_tools.runner import get_runner

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
BUILD = ROOT / "build" / "cocotb_top"
REPORTS = ROOT / "reports"
RTL = ["dtof_top.sv", "axil_regs.sv", "hist_unit.sv", "peak_unit.sv", "frac_div.sv", "dtof_fifo.sv",
       "coates_unit.sv", "coates_ln_rom.sv", "fourier_unit.sv", "fourier_rom.sv", "fourier_drom.sv"]
# second build: FOURIER_P = 1 (stretch 2), test module test_top_fourier
FOURIER = "--fourier" in sys.argv
if FOURIER:
    sys.argv.remove("--fourier")
    BUILD = ROOT / "build" / "cocotb_top_fourier"
LOG2B_P = 6
# RTL immediate assertions: hist_unit uses $error, which Icarus prints and then continues past
# ("ERROR: <file>.sv:<line>: <msg>"); $fatal prints "FATAL"/"ERROR" too. results.xml alone does not
# see a $error, so sim.log is scanned for simulator-reported assertion failures.
SIM_ERR = re.compile(r"^\s*(ERROR|FATAL|Error|Fatal)\b.*?\.s?v:\d+:|\b(hist_unit|peak_unit|dtof_top|axil_regs):.*"
                     r"(collision|overflow|during init|mismatch|wrong|overrun)|fourier_unit:")


def main():
    BUILD.mkdir(parents=True, exist_ok=True)
    (REPORTS / "json").mkdir(parents=True, exist_ok=True)
    runner = get_runner("icarus")
    rtl_dir = Path(os.environ.get("TOP_RTL_DIR", ROOT / "rtl"))   # override: negative tests of this runner
    runner.build(sources=[rtl_dir / f for f in RTL], hdl_toplevel="dtof_top",
                 parameters=dict(LOG2B_P=LOG2B_P, FOURIER_P=int(FOURIER)), defines={"SIM_ASSERT": 1}, build_dir=BUILD,
                 build_args=["-g2012"], always=True, timescale=("1ns", "1ps"))
    xml = BUILD / "results.xml"
    if xml.exists():
        xml.unlink()
    t0 = time.time()
    env = dict(TOP_LOG2B_P=str(LOG2B_P), PYTHONPATH=str(HERE))
    try:
        runner.test(test_module="test_top_fourier" if FOURIER else "test_top", hdl_toplevel="dtof_top", build_dir=BUILD, test_dir=BUILD,
                    results_xml=str(xml), extra_env=env, log_file=BUILD / "sim.log",
                    test_filter=(sys.argv[1] if len(sys.argv) > 1 else None))
    except Exception as e:  # noqa: BLE001  (results.xml decides)
        print(f"runner exception: {e}")
    res = []
    if xml.exists():
        for tc in ET.parse(xml).getroot().iter("testcase"):
            st = "pass"
            if tc.find("failure") is not None or tc.find("error") is not None:
                st = "fail"
            elif tc.find("skipped") is not None:
                st = "skip"
            res.append(dict(name=tc.get("name"), status=st, sim_time_ns=float(tc.get("sim_time_ns", 0) or 0)))
    log = (BUILD / "sim.log").read_text() if (BUILD / "sim.log").exists() else ""
    sim_errs = [ln.strip() for ln in log.splitlines() if SIM_ERR.search(ln)]
    npass = sum(r["status"] == "pass" for r in res)
    nfail = sum(r["status"] != "pass" for r in res) + (0 if res else 1) + (1 if sim_errs else 0)
    summ = dict(block="dtof_top", simulator="icarus", LOG2B_P=LOG2B_P, FOURIER_P=int(FOURIER), passed=npass,
                failed=nfail, sim_assert_errors=len(sim_errs), tests=res, wall_s=round(time.time() - t0, 1))
    if FOURIER:
        mi = re.findall(r"MAX_INFLIGHT (\d+)", log)
        summ["max_inflight"] = int(mi[-1]) if mi else None
    tag = "top_fourier_cocotb" if FOURIER else "top_cocotb"
    (REPORTS / "json" / f"{tag}.json").write_text(json.dumps(summ, indent=1) + "\n")
    lines = [f"dtof_top{' (FOURIER_P = 1)' if FOURIER else ''} cocotb: {npass} passed, {nfail} failed ({summ['wall_s']} s)"]
    lines += [f"  {r['status'].upper():4s} {r['name']}" for r in res]
    if sim_errs:
        lines.append(f"  FAIL {len(sim_errs)} RTL assertion error(s) in sim.log, first: {sim_errs[0]}")
    (REPORTS / f"{tag}.log").write_text("\n".join(lines) + "\n\n" + log)
    print("\n".join(lines))
    sys.exit(0 if nfail == 0 and npass > 0 else 1)


if __name__ == "__main__":
    main()
