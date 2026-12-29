#!/usr/bin/env python3
"""Build + run the periphery cocotb testbenches with Icarus (cocotb_tools.runner).

usage: python3 tb/cocotb/periph/run_periph.py [name-substring ...]
Run from the repository root. Exit code != 0 if any test fails.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from cocotb_tools.runner import get_results, get_runner

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
RTL = Path(os.environ.get("SD_RTL", ROOT / "rtl"))           # v2.3: SD_RTL / SD_BUILD_ROOT / SD_TOP: mutation runs
BUILD = Path(os.environ.get("SD_BUILD_ROOT", ROOT / "build"))


def r(*names):
    return [RTL / f"{n}.sv" for n in names]


# name: (toplevel, sources, parameters, test module, extra env)
CONFIGS = {
    "fifo_d2":   ("sd_fifo", r("sd_fifo"), dict(WIDTH=16, DEPTH=2), "test_sd_fifo", {}),
    "fifo_d3":   ("sd_fifo", r("sd_fifo"), dict(WIDTH=16, DEPTH=3), "test_sd_fifo", {}),
    "fifo_d5":   ("sd_fifo", r("sd_fifo"), dict(WIDTH=16, DEPTH=5), "test_sd_fifo", {}),
    "fifo_d16":  ("sd_fifo", r("sd_fifo"), dict(WIDTH=16, DEPTH=16), "test_sd_fifo", {}),
    "in_stage":  ("sd_in_stage", r("sd_in_stage"), {}, "test_sd_in_stage", {}),
    "maxpool_c1": ("sd_maxpool2", r("sd_maxpool2"), dict(C=1, MAX_W=32), "test_sd_maxpool2", {}),
    "maxpool_c8": ("sd_maxpool2", r("sd_maxpool2"), dict(C=8, MAX_W=64), "test_sd_maxpool2", {}),
    "maxpool_c3": ("sd_maxpool2", r("sd_maxpool2"), dict(C=3, MAX_W=16), "test_sd_maxpool2", {}),
    "peak_fmt":  ("tb_peak_fmt", r("sd_fifo", "sd_peak", "sd_det_fmt") + [HERE / "hdl" / "tb_peak_fmt.sv"],
                  {}, "test_sd_peak_fmt", {}),                                       # packet v1, 12-ch head
    # v2.2: packet v2 with the 14-channel offset head, and packet v2 with a 12-channel head (shapes / PCB tops)
    "peak_fmt_v2": ("tb_peak_fmt", r("sd_fifo", "sd_peak", "sd_det_fmt") + [HERE / "hdl" / "tb_peak_fmt.sv"],
                    dict(NCH=14, WH_MAX=511, PKT=2), "test_sd_peak_fmt", {"PEAK_NCH": "14", "PEAK_PKT": "2"}),
    "peak_fmt_v2c": ("tb_peak_fmt", r("sd_fifo", "sd_peak", "sd_det_fmt") + [HERE / "hdl" / "tb_peak_fmt.sv"],
                     dict(NCH=12, WH_MAX=511, PKT=2), "test_sd_peak_fmt", {"PEAK_NCH": "12", "PEAK_PKT": "2"}),
    "top_F16":   ("streamdet_top", "TOP:rtl/generated/F16", {}, "test_top_smoke",
                  {"SMOKE_GEN_DIR": "rtl/generated/F16"}),
    "top_F4":    ("streamdet_top", "TOP:rtl/generated/F4", {}, "test_top_smoke",
                  {"SMOKE_GEN_DIR": "rtl/generated/F4"}),
    "axil_csr":  ("sd_axil_csr", r("sd_axil_csr"), dict(F=4, FOLD_CFG=0x04080802), "test_sd_axil_csr", {}),
}

# v2.3: the module parameterisations of the variant tops (rtl/generated/F4_320, F4_pcb, nano) that the
# main configurations above do not instantiate. Selected with --variants (make test-variants); the variant
# top smoke tests (top_F4_320 / top_F4_pcb / top_nano) only with --variants --all or by name.
PF = r("sd_fifo", "sd_peak", "sd_nano_peak", "sd_det_fmt") + [HERE / "hdl" / "tb_peak_fmt.sv"]
V2 = dict(NCH=14, WH_MAX=511, PKT=2)
E2 = {"PEAK_NCH": "14", "PEAK_PKT": "2"}
VARIANTS = {
    # F4_320 (MAX_W 320: grid 40 wide, not a power of two; detection FIFO 32)
    "v320_maxpool_c8":  ("sd_maxpool2", r("sd_maxpool2"), dict(C=8, MAX_W=320), "test_sd_maxpool2", {}),
    "v320_maxpool_c32": ("sd_maxpool2", r("sd_maxpool2"), dict(C=32, MAX_W=80), "test_sd_maxpool2", {}),
    "v320_fifo_d32":    ("sd_fifo", r("sd_fifo"), dict(WIDTH=16, DEPTH=32), "test_sd_fifo", {}),
    "v320_peak_fmt":    ("tb_peak_fmt", PF, dict(MAX_WG=40, ODEPTH=32, **V2), "test_sd_peak_fmt",
                         {**E2, "PEAK_GRIDS": "2x2,3x40,2x37,30x40,5x39,64x40,9x33", "PEAK_BIG": "30x40"}),
    "v320_axil_csr":    ("sd_axil_csr", r("sd_axil_csr"),
                         dict(F=4, FOLD_CFG=0x04080802, MAX_W=320, VERSION=0x00020000), "test_sd_axil_csr",
                         {"CSR_MAX_W": "320", "CSR_VERSION": "0x00020000"}),
    "top_F4_320":       ("streamdet_top", "TOP:rtl/generated/F4_320", {}, "test_top_smoke",
                         {"SMOKE_GEN_DIR": "rtl/generated/F4_320", "SMOKE_SIZES": "320x16:1,40x24:2,16x16:2"}),
    # F4_pcb (16-bit {test, ref} input word, MAX_W 256: grid 32, detection FIFO 32)
    "pcb_in_stage":     ("sd_in_stage", r("sd_in_stage"), dict(PXW=16), "test_sd_in_stage", {"INSTAGE_PXW": "16"}),
    "pcb_maxpool_c8":   ("sd_maxpool2", r("sd_maxpool2"), dict(C=8, MAX_W=256), "test_sd_maxpool2", {}),
    "pcb_peak_fmt":     ("tb_peak_fmt", PF, dict(MAX_WG=32, ODEPTH=32, **V2), "test_sd_peak_fmt",
                         {**E2, "PEAK_GRIDS": "2x2,3x32,32x32,17x31,2x31", "PEAK_BIG": "32x32"}),
    "pcb_axil_csr":     ("sd_axil_csr", r("sd_axil_csr"),
                         dict(F=4, FOLD_CFG=0x04080804, MAX_W=256, VERSION=0x00020000), "test_sd_axil_csr",
                         {"CSR_FOLD": "0x04080804", "CSR_MAX_W": "256", "CSR_VERSION": "0x00020000"}),
    "top_F4_pcb":       ("streamdet_top", "TOP:rtl/generated/F4_pcb", {}, "test_top_smoke",
                         {"SMOKE_GEN_DIR": "rtl/generated/F4_pcb", "SMOKE_PXW": "16",
                          "SMOKE_SIZES": "16x16:3,256x16:1,32x32:1"}),
    # nano (sd_nano_peak: packet v2 / 14 channels as generated, and the v1 defaults; detection FIFO 2)
    "nano_peak_fmt":    ("tb_peak_fmt", PF, dict(MAX_WG=16, NANO=1, ODEPTH=2, **V2), "test_sd_peak_fmt",
                         {**E2, "PEAK_CPC": "150"}),
    "nano_peak_fmt_v1": ("tb_peak_fmt", PF, dict(MAX_WG=16, NANO=1, NCH=12, WH_MAX=1023, PKT=1, ODEPTH=2),
                         "test_sd_peak_fmt", {"PEAK_CPC": "150"}),
    "nano_axil_csr":    ("sd_axil_csr", r("sd_axil_csr"),
                         dict(F=88, FOLD_CFG=0x01010101, MAX_W=128, VERSION=0x00020000), "test_sd_axil_csr",
                         {"CSR_F": "88", "CSR_FOLD": "0x01010101", "CSR_VERSION": "0x00020000"}),
    "top_nano":         ("streamdet_top", "TOP:rtl/generated/nano", {}, "test_top_smoke",
                         {"SMOKE_GEN_DIR": "rtl/generated/nano", "SMOKE_SIZES": "16x16:2,32x16:1"}),
}
ALL = {**CONFIGS, **VARIANTS}


def run(name: str) -> tuple[int, int]:
    top, srcs, params, module, env = ALL[name]
    build = BUILD / "periph" / name
    test_dir = build
    if isinstance(srcs, str):            # generated top: all rtl/*.sv + the top; run from the
        gdir = ROOT / srcs[4:]           # repo root so the relative ROM paths resolve
        if not (gdir / "streamdet_top.sv").exists():
            raise FileNotFoundError(f"{gdir}/streamdet_top.sv missing: run gen_rtl.py first")
        srcs = sorted(RTL.glob("sd_*.sv")) + [Path(os.environ.get("SD_TOP", gdir / "streamdet_top.sv"))]
        test_dir = ROOT
    runner = get_runner("icarus")
    runner.build(sources=srcs, hdl_toplevel=top, parameters=params, build_dir=build,
                 build_args=["-g2012"], timescale=("1ns", "1ps"), always=True)
    pp = os.pathsep.join([str(HERE), str(ROOT / "python"), os.environ.get("PYTHONPATH", "")])
    xml = runner.test(test_module=module, hdl_toplevel=top, build_dir=build, test_dir=test_dir,
                      results_xml=str(build / "results.xml"),
                      extra_env={"PYTHONPATH": pp, **env,
                                 **{k: v for k, v in os.environ.items() if k.startswith("SMOKE_")}}, timescale=("1ns", "1ps"),
                      log_file=build / "sim.log")
    return get_results(xml)


def main(argv):
    # the top-level smoke tests run only when asked for explicitly ("top") or with --all
    full = "--all" in argv
    # v2.3: --variants selects from the variant table (F4_320 / F4_pcb / nano parameter sets) instead of
    # the main one; -j N runs N benches in parallel (separate build directories)
    table = VARIANTS if "--variants" in argv else CONFIGS
    jobs = 1
    if "-j" in argv:
        jobs = int(argv[argv.index("-j") + 1])
        del argv[argv.index("-j"):argv.index("-j") + 2]
    argv = [a for a in argv if a not in ("--all", "--variants")]
    sel = [n for n in table if (any(a in n for a in argv) if argv else (full or not n.startswith("top")))]
    if not sel:                          # review round 2, N7: an empty selection is a failure
        print(f"run_periph: no bench matches {argv}; known: {' '.join(table)}")
        return 1

    def one(n):
        t0 = time.time()
        try:
            ntest, nfail = run(n)
        except Exception as e:  # build error etc.
            print(f"[{n}] ERROR {e}")
            ntest, nfail = 1, 1
        if ntest == 0:                   # review round 2, N7: a bench that ran no test fails
            print(f"[{n}] ERROR no test ran")
            nfail = 1
        print(f"[{n}] tests={ntest} failed={nfail} ({time.time() - t0:.0f}s)", flush=True)
        return n, ntest, nfail, time.time() - t0

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(jobs) as ex:
        res = list(ex.map(one, sel))
    fails = 0
    summary = []
    for n, ntest, nfail, dt in res:
        fails += nfail
        summary.append(f"{n:12s} tests={ntest} failed={nfail} ({dt:.0f}s)")
    print("\n".join(["", "=== periphery summary ==="] + summary))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
