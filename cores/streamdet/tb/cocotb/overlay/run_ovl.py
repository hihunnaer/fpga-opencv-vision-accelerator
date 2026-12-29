#!/usr/bin/env python3
"""Build + run the sd_overlay cocotb unit bench with Icarus (cocotb_tools.runner).

usage: python3 tb/cocotb/overlay/run_ovl.py [config-substring ...]
Run from the repository root. Exit code != 0 if any test fails.
Configs: hmax32 = HMAX_HALF 32 (the generated default), records paced by the pixel stream like the
real core (prog_rows matters); hmax8 = HMAX_HALF 8 (clamp exercised on most boxes), small ring
(RING_AW 6); dl300 = records not paced (they run ahead of the pixels) with a 300-entry delay line,
so s_px back-pressure from a full delay line is exercised; hmax32_s2/_s3: the generated sizes
(DL_DEPTH 9600 since v2.2: +4 rows for the sub-cell centre offset), other seeds.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from cocotb_tools.runner import get_results, get_runner

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
PERIPH = ROOT / "tb" / "cocotb" / "periph"
RTL = ROOT / "rtl"
SRCS = [RTL / "sd_fifo.sv", RTL / "sd_ram_sdp.sv", RTL / "sd_overlay.sv"]

CONFIGS = {
    "hmax32": (dict(MAX_W=128, DL_DEPTH=9500, RING_AW=8, HMAX_HALF=32), {"OVL_HMAX": "32", "OVL_SEED": "1"}),
    "hmax8":  (dict(MAX_W=128, DL_DEPTH=6500, RING_AW=6, HMAX_HALF=8), {"OVL_HMAX": "8", "OVL_SEED": "7"}),
    "hmax32_s2": (dict(MAX_W=128, DL_DEPTH=9600, RING_AW=8, HMAX_HALF=32), {"OVL_HMAX": "32", "OVL_SEED": "2"}),
    "hmax32_s3": (dict(MAX_W=128, DL_DEPTH=9600, RING_AW=8, HMAX_HALF=32), {"OVL_HMAX": "32", "OVL_SEED": "3"}),
    "dl300":  (dict(MAX_W=128, DL_DEPTH=300, RING_AW=8, HMAX_HALF=32),
               {"OVL_HMAX": "32", "OVL_SEED": "3", "OVL_PACE": "0"}),
}


def run(name: str):
    params, env = CONFIGS[name]
    build = ROOT / "build" / "ovl_cocotb" / name
    runner = get_runner("icarus")
    runner.build(sources=SRCS, hdl_toplevel="sd_overlay", parameters=params, build_dir=build,
                 build_args=["-g2012"], timescale=("1ns", "1ps"), always=True)
    pp = os.pathsep.join([str(HERE), str(PERIPH), str(ROOT / "python"), os.environ.get("PYTHONPATH", "")])
    xml = runner.test(test_module="test_sd_overlay", hdl_toplevel="sd_overlay", build_dir=build,
                      test_dir=build, results_xml=str(build / "results.xml"),
                      extra_env={"PYTHONPATH": pp, **env}, timescale=("1ns", "1ps"),
                      log_file=build / "sim.log")
    return get_results(xml)


def main(argv):
    sel = [n for n in CONFIGS if (any(a in n for a in argv) if argv else True)]
    if not sel:
        print(f"run_ovl: no config matches {argv}; known: {' '.join(CONFIGS)}")
        return 1
    fails, summary = 0, []
    for n in sel:
        t0 = time.time()
        try:
            ntest, nfail = run(n)
        except Exception as e:
            print(f"[{n}] ERROR {e}")
            ntest, nfail = 1, 1
        if ntest == 0:
            nfail = 1
        fails += nfail
        summary.append(f"{n:8s} tests={ntest} failed={nfail} ({time.time() - t0:.0f}s)")
    print("\n".join(["", "=== sd_overlay cocotb summary ==="] + summary))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
