#!/usr/bin/env python3
"""Build + run the fourier_unit cocotb tests on Icarus (SIM_ASSERT). Writes reports/json/fourier_cocotb.json
and reports/fourier_cocotb.log. FOURIER_RTL_DIR overrides the RTL directory (mutation runs) and
FOURIER_JSON / FOURIER_NO_REPORT redirect / suppress the reports."""
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from cocotb_tools.runner import get_runner

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent.parent
RTL = ["fourier_unit.sv", "fourier_rom.sv", "fourier_drom.sv", "dtof_fifo.sv"]
SIM_ERR = re.compile(r"^\s*(ERROR|FATAL|Error|Fatal)\b.*?\.s?v:\d+:|fourier_unit:")


def main():
    build = Path(os.environ.get("FOURIER_BUILD", ROOT / "build" / "cocotb_fourier"))
    build.mkdir(parents=True, exist_ok=True)
    rtl_dir = Path(os.environ.get("FOURIER_RTL_DIR", ROOT / "rtl"))
    runner = get_runner("icarus")
    runner.build(sources=[rtl_dir / f for f in RTL], hdl_toplevel="fourier_unit", defines={"SIM_ASSERT": 1},
                 build_dir=build, build_args=["-g2012"], always=True, timescale=("1ns", "1ps"))
    xml = build / "results.xml"
    if xml.exists():
        xml.unlink()
    t0 = time.time()
    try:
        runner.test(test_module="test_fourier", hdl_toplevel="fourier_unit", build_dir=build, test_dir=build,
                    results_xml=str(xml), extra_env=dict(PYTHONPATH=str(HERE)), log_file=build / "sim.log")
    except Exception as e:  # noqa: BLE001
        print(f"runner exception: {e}")
    res = []
    if xml.exists():
        for tc in ET.parse(xml).getroot().iter("testcase"):
            ok = tc.find("failure") is None and tc.find("error") is None and tc.find("skipped") is None
            res.append(dict(name=tc.get("name"), status="pass" if ok else "fail"))
    log = (build / "sim.log").read_text() if (build / "sim.log").exists() else ""
    errs = [ln.strip() for ln in log.splitlines() if SIM_ERR.search(ln)]
    npass = sum(r["status"] == "pass" for r in res)
    nfail = sum(r["status"] != "pass" for r in res) + (0 if res else 1) + (1 if errs else 0)
    summ = dict(block="fourier_unit", simulator="icarus", passed=npass, failed=nfail, sim_assert_errors=len(errs),
                tests=res, wall_s=round(time.time() - t0, 1))
    lines = [f"fourier_unit cocotb: {npass} passed, {nfail} failed ({summ['wall_s']} s)"]
    lines += [f"  {r['status'].upper():4s} {r['name']}" for r in res]
    if errs:
        lines.append(f"  FAIL {len(errs)} RTL assertion error(s), first: {errs[0]}")
    if not os.environ.get("FOURIER_NO_REPORT"):
        (ROOT / "reports" / "json").mkdir(parents=True, exist_ok=True)
        (ROOT / "reports" / "json" / "fourier_cocotb.json").write_text(json.dumps(summ, indent=1) + "\n")
        (ROOT / "reports" / "fourier_cocotb.log").write_text("\n".join(lines) + "\n\n" + log)
    print("\n".join(lines))
    return 0 if nfail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
