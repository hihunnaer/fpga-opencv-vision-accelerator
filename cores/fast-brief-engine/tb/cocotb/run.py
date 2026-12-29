#!/usr/bin/env python3
"""Build fbe_top (MAX_W=64, MAX_H=64, KP_FIFO_DEPTH=16) with Icarus and run the cocotb test.

usage: python3 tb/cocotb/run.py      (exit code != 0 on failure)
"""
import glob
import os
import sys
import xml.etree.ElementTree as ET

from cocotb_tools.runner import get_runner

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))


def main():
    rtl = os.environ.get("FBE_RTL_DIR", os.path.join(ROOT, "rtl"))
    build_dir = os.path.join(ROOT, "build", "cocotb")
    params = dict(MAX_W=64, MAX_H=64, PATCH=25, KP_FIFO_DEPTH=16)
    runner = get_runner("icarus")
    runner.build(sources=sorted(glob.glob(os.path.join(rtl, "*.sv"))), includes=[rtl],
                 hdl_toplevel="fbe_top", parameters=params, build_dir=build_dir,
                 build_args=["-g2012"], timescale=("1ns", "1ps"), always=True)
    xml = runner.test(test_module="test_fbe_regs_ingress", hdl_toplevel="fbe_top",
                      build_dir=build_dir, test_dir=HERE, parameters=params,
                      extra_env={"PYTHONPATH": HERE + os.pathsep + os.environ.get("PYTHONPATH", "")})
    root = ET.parse(xml).getroot()
    fails = len(root.findall(".//failure")) + len(root.findall(".//error"))
    n = len(root.findall(".//testcase"))
    print(f"{'PASS' if fails == 0 and n else 'FAIL'} cocotb: {n} tests, {fails} failures")
    sys.exit(1 if fails or not n else 0)


if __name__ == "__main__":
    main()
