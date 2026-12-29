#!/usr/bin/env python3
"""Build + run the peak_unit4 cocotb tests (LOG2B_P = 6, TOP2_P = 1) on Icarus (SIM_ASSERT). Writes
reports/json/peak4_cocotb.json and reports/peak4_cocotb.log. PEAK4_RTL_DIR overrides the RTL directory
(mutation runs), PEAK4_BUILD the build directory, PEAK4_NO_REPORT suppresses the reports.
With --netlist the same tests run on the Yosys 0.33 `synth -flatten` netlist of peak_unit4 (LOG2B_P = 6,
TOP2_P = 1; build/peak4_netlist/peak_unit4.v, the tool flow of the P&R builds) instead of the RTL, which
checks Yosys' reading of the unpacked arrays / loops of peak_unit4 -> reports/json/peak4_netlist_cocotb.json."""
import subprocess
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
RTL = ["peak_unit4.sv", "frac_divp.sv", "dtof_fifo.sv"]
SIM_ERR = re.compile(r"^\s*(ERROR|FATAL|Error|Fatal)\b.*?\.s?v:\d+:|peak_unit4:")


def main():
    netlist = "--netlist" in sys.argv[1:]
    tag = "peak4_netlist" if netlist else "peak4"
    build = Path(os.environ.get("PEAK4_BUILD", ROOT / "build" / ("cocotb_" + tag)))
    build.mkdir(parents=True, exist_ok=True)
    rtl_dir = Path(os.environ.get("PEAK4_RTL_DIR", ROOT / "rtl"))
    runner = get_runner("icarus")
    if netlist:
        nd = ROOT / "build" / "peak4_netlist"
        nd.mkdir(parents=True, exist_ok=True)
        subprocess.run(["yosys", "-q", "-l", str(nd / "yosys.log"), "-p",
                        "read_verilog -sv " + " ".join(str(rtl_dir / f) for f in RTL) + "; "
                        "chparam -set LOG2B_P 6 -set TOP2_P 1 peak_unit4; synth -flatten -top peak_unit4; "
                        f"write_verilog -noattr {nd / 'peak_unit4.v'}"], check=True, capture_output=True)
        runner.build(sources=[nd / "peak_unit4.v"], hdl_toplevel="peak_unit4", build_dir=build,
                     build_args=["-g2012"], always=True, timescale=("1ns", "1ps"))
    else:
        runner.build(sources=[rtl_dir / f for f in RTL], hdl_toplevel="peak_unit4", defines={"SIM_ASSERT": 1},
                     parameters=dict(LOG2B_P=6, TOP2_P=1), build_dir=build, build_args=["-g2012"], always=True,
                     timescale=("1ns", "1ps"))
    xml = build / "results.xml"
    if xml.exists():
        xml.unlink()
    t0 = time.time()
    try:
        runner.test(test_module="test_peak4", hdl_toplevel="peak_unit4", build_dir=build, test_dir=build,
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
    summ = dict(block="peak_unit4", netlist=netlist, params=dict(LOG2B_P=6, TOP2_P=1), simulator="icarus", passed=npass,
                failed=nfail, sim_assert_errors=len(errs), tests=res, wall_s=round(time.time() - t0, 1))
    lines = [f"peak_unit4{' (yosys netlist)' if netlist else ''} cocotb: {npass} passed, {nfail} failed ({summ['wall_s']} s)"]
    lines += [f"  {r['status'].upper():4s} {r['name']}" for r in res]
    if errs:
        lines.append(f"  FAIL {len(errs)} RTL assertion error(s), first: {errs[0]}")
    if not os.environ.get("PEAK4_NO_REPORT"):
        (ROOT / "reports" / "json").mkdir(parents=True, exist_ok=True)
        (ROOT / "reports" / "json" / f"{tag}_cocotb.json").write_text(json.dumps(summ, indent=1) + "\n")
        (ROOT / "reports" / f"{tag}_cocotb.log").write_text("\n".join(lines) + "\n\n" + log)
    print("\n".join(lines))
    return 0 if nfail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
