"""pytest entry: builds and runs each cocotb unit test on Icarus (cocotb 2.x runner).
   make -f mk/rtl.mk unit"""
import os
from pathlib import Path

import pytest
from cocotb_tools.runner import get_runner

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
RTL = ROOT / "rtl"
BUILD = ROOT / "build" / "cocotb"

VARIANT = os.environ.get("NPU_VARIANT", "A").upper()   # mk/rtl.mk VARIANT=A|B
if VARIANT == "B":
    CASES = {
        "array_b": ("mac_array_b", [RTL / "mac_array_b.sv"], "test_array", {}),
        "gemm_b": ("gemm_tb", [RTL / "sdp_ram.sv", RTL / "mac_array_b.sv", RTL / "acc_unit.sv",
                               HERE / "gemm_tb.sv"], "test_gemm", {"VARIANT": 1}),
        "ppu": ("ppu", [RTL / "ppu.sv"], "test_ppu", {}),
        "add": ("add_tb", [RTL / "add_unit.sv", RTL / "ppu.sv", HERE / "add_tb.sv"], "test_add", {}),
        # v2.0 vector-unit blocks (stand-alone; not yet integrated into npu_top)
        "vpu": ("vpu_tb", [RTL / "sdp_ram.sv", RTL / "vpu_alu.sv", RTL / "vpu_lut.sv", RTL / "ppu.sv",
                           HERE / "vpu_tb.sv"], "test_vpu", {}),
        "recip": ("smax_recip", [RTL / "smax_recip.sv"], "test_recip", {}),
    }
else:
    CASES = {
        "array": ("mac_array_a", [RTL / "mac_array_a.sv"], "test_array", {}),
        "gemm": ("gemm_tb", [RTL / "sdp_ram.sv", RTL / "mac_array_a.sv", RTL / "acc_unit.sv", HERE / "gemm_tb.sv"],
                 "test_gemm", {}),
        "ppu": ("ppu", [RTL / "ppu.sv"], "test_ppu", {}),
        "add": ("add_tb", [RTL / "add_unit.sv", RTL / "ppu.sv", HERE / "add_tb.sv"], "test_add", {}),
    }


@pytest.mark.parametrize("name", list(CASES))
def test_unit(name):
    top, srcs, module, params = CASES[name]
    runner = get_runner("icarus")
    bdir = BUILD / name
    runner.build(sources=[str(s) for s in srcs], hdl_toplevel=top, build_dir=str(bdir), always=True,
                 parameters=params, timescale=("1ns", "1ps"), build_args=["-g2012"])
    res = runner.test(hdl_toplevel=top, test_module=module, build_dir=str(bdir), test_dir=str(HERE),
                      results_xml=str(bdir / "results.xml"),
                      extra_env={"PYTHONPATH": f"{HERE}{os.pathsep}{ROOT}",
                                  "NPU_VARIANT": VARIANT})
    from cocotb_tools.runner import get_results
    total, fails = get_results(res)
    assert fails == 0, f"{name}: {fails}/{total} cocotb tests failed"
