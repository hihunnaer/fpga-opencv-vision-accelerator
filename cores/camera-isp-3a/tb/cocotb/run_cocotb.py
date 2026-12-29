#!/usr/bin/env python3
"""cocotb 2.1 runner (Icarus 12) for tb/cocotb.

  run_cocotb.py build                      compile rtl/*.sv -> build/awb_loop/sim_build
  run_cocotb.py axil                       test_axil_regs (register bank unit test)
  run_cocotb.py loop --scene synthetic     test_awb_loop for one scene
  run_cocotb.py ae                         test_3a_loop (AE + AWB closed loop)
  run_cocotb.py af                         test_3a_full (AE + AWB + AF closed loop, v1.7)
  run_cocotb.py all [--jobs 2]             build, axil, both scenes (scenes in parallel with --jobs 2)
Exit status != 0 if any test failed.
"""
from __future__ import annotations

import argparse
import glob
import os
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
WORK = os.path.join(ROOT, "build", "awb_loop")
SIM_BUILD = os.path.join(WORK, "sim_build")
PYPATH = os.pathsep.join([HERE, os.path.join(ROOT, "scripts"), os.path.join(ROOT, "golden"),
                          os.path.join(ROOT, "tb", "verilator"), ROOT])


for _q in PYPATH.split(os.pathsep):
    if _q not in sys.path:
        sys.path.append(_q)
from awb_loop_twin import SCENES, active_scenes  # noqa: E402  (indoor1 only with real data)


def runner():
    from cocotb_tools.runner import get_runner
    return get_runner("icarus")


def build():
    r = runner()
    srcs = sorted(glob.glob(os.path.join(ROOT, "rtl", "*.sv")))
    r.build(sources=srcs, includes=[os.path.join(ROOT, "rtl")], hdl_toplevel="isp_top",
            build_dir=SIM_BUILD, timescale=("1ns", "1ps"), always=True,
            log_file=os.path.join(WORK, "iverilog.log"))


def failures(xml):
    try:
        root = ET.parse(xml).getroot()
    except Exception:
        return 1
    n = 0
    for tc in root.iter("testcase"):
        n += sum(1 for c in tc if c.tag in ("failure", "error"))
    return n if list(root.iter("testcase")) else 1


def run_test(module, tag, env):
    r = runner()
    d = os.path.join(WORK, tag)
    os.makedirs(d, exist_ok=True)
    xml = os.path.join(d, "results.xml")
    if os.path.exists(xml):
        os.remove(xml)
    e = dict(env)
    for q in reversed(PYPATH.split(os.pathsep)):   # the runner exports sys.path as PYTHONPATH
        if q not in sys.path:
            sys.path.insert(0, q)
    t0 = time.time()
    try:
        r.test(test_module=module, hdl_toplevel="isp_top", hdl_toplevel_lang="verilog", build_dir=SIM_BUILD, test_dir=d,
               results_xml=xml, extra_env=e, timescale=("1ns", "1ps"),
               log_file=os.path.join(d, "sim.log"))
    except SystemExit:
        pass
    nf = failures(xml)
    print(f"[cocotb] {tag}: {'PASS' if nf == 0 else 'FAIL'} ({time.time() - t0:.1f} s, log {d}/sim.log)")
    return nf == 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["build", "axil", "loop", "ae", "af", "all"])
    ap.add_argument("--scene", choices=SCENES)
    ap.add_argument("--jobs", type=int, default=2)
    a = ap.parse_args()
    os.makedirs(WORK, exist_ok=True)
    t0 = time.time()
    if a.cmd == "build":
        build()
        return 0
    if a.cmd == "axil":
        return 0 if run_test("test_axil_regs", "axil_regs", {}) else 1
    if a.cmd == "loop":
        return 0 if run_test("test_awb_loop", a.scene, {"AWB_SCENE": a.scene}) else 1
    if a.cmd == "ae":     # 3A loop (AE + AWB), stretch goal; build first if needed
        if not os.path.isdir(SIM_BUILD):
            build()
        return 0 if run_test("test_3a_loop", "ae_awb", {}) else 1
    if a.cmd == "af":     # full 3A loop (AE + AWB + AF), v1.7
        if not os.path.isdir(SIM_BUILD):
            build()
        return 0 if run_test("test_3a_full", "ae_awb_af", {}) else 1
    # all
    build()
    ok = run_test("test_axil_regs", "axil_regs", {})
    procs = []
    for sc in active_scenes():
        cmd = [sys.executable, os.path.abspath(__file__), "loop", "--scene", sc]
        if a.jobs > 1:
            procs.append(subprocess.Popen(cmd))
        else:
            ok &= subprocess.call(cmd) == 0
    for p in procs:
        ok &= p.wait() == 0
    print(f"[cocotb] all: {'PASS' if ok else 'FAIL'} in {time.time() - t0:.1f} s")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
