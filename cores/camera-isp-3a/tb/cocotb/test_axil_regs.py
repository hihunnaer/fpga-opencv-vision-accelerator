"""Small cocotb unit test of the AXI4-Lite register bank of isp_top (no streaming).

Reset values, RW width masks, byte strobes, AW/W ordering, RO/unmapped
registers, CTRL.soft_reset self-clear, gamma port B (auto-increment, wrap,
wstrb[0] requirement), STATUS W1C, CYCLES.  Writes build/awb_loop/axil_regs/summary.json.
"""
from __future__ import annotations

import json
import os

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles

import awb_loop_twin as T
from isp_bfm import AxiLite
from regmap_gen import ADDR, REGS


@cocotb.test()
async def axil_regs(dut):
    Clock(dut.clk, 10, unit="ns").start()
    ax = AxiLite(dut)
    for s in ("s_axis_tvalid", "s_axis_tuser", "s_axis_tlast", "s_axis_tdata"):
        getattr(dut, s).value = 0
    dut.m_axis_tready.value = 1
    dut.rst.value = 1
    await ClockCycles(dut.clk, 8)
    dut.rst.value = 0
    await ClockCycles(dut.clk, 40)
    errs, checks = [], [0]

    def chk(cond, msg):
        checks[0] += 1
        if not cond:
            errs.append(msg)
            dut._log.error(msg)

    # 1. reset values
    for name, (addr, acc, width, rst, _) in REGS.items():
        if name in ("CYCLES", "GAMMA_DATA"):
            continue
        got = await ax.read(name)
        chk(got == rst, f"reset {name}: 0x{got:x} != 0x{rst:x}")
    # 2. RW width masks (all ones), AW/W orderings
    rw = [n for n, r in REGS.items() if r[1] in ("RW", "LUT") and n not in ("CTRL", "GAMMA_DATA")]
    for i, name in enumerate(rw):
        order = ("both", "aw_first", "w_first")[i % 3]
        await ax.write(name, 0xFFFFFFFF, order=order)
        got = await ax.read(name)
        exp = (1 << REGS[name][2]) - 1
        if name == "AF_WIN":
            exp &= ~0xF000                               # [15:12] reserved between X0 and Y0
        chk(got == exp, f"all-ones {name} ({order}): 0x{got:x} != 0x{exp:x}")
        await ax.write(name, REGS[name][3])
    await ax.write("CTRL", 0xFFFFFFFD)                  # everything but soft_reset
    got = await ax.read("CTRL")
    chk(got == 0xFF01, f"CTRL mask: 0x{got:x} != 0xff01 (enable + bypass bits [15:8])")
    await ax.write("CTRL", 0x3)                         # enable + soft_reset pulse
    got = await ax.read("CTRL")
    chk(got == 0x1, f"CTRL.soft_reset must self-clear: 0x{got:x}")
    # 3. byte strobes
    await ax.write("WIDTH", 0x123)
    await ax.write("WIDTH", 0xABC, strb=0x1)
    got = await ax.read("WIDTH")
    chk(got == 0x1BC, f"WIDTH strb=1: 0x{got:x} != 0x1bc")
    await ax.write("CCM3", 0xBEEF, strb=0x2)
    got = await ax.read("CCM3")
    chk(got == 0xBE00, f"CCM3 strb=2: 0x{got:x} != 0xbe00")
    await ax.write("WIDTH", REGS["WIDTH"][3])
    await ax.write("CCM3", REGS["CCM3"][3])
    # 4. RO / unmapped
    for name in ("ID", "VERSION", "FRAMES_IN", "AWB_SUM_G_LO"):
        before = await ax.read(name)
        await ax.write(name, 0x5A5A5A5A)
        got = await ax.read(name)
        chk(got == before, f"RO {name} changed by a write: 0x{before:x} -> 0x{got:x}")
    got = await ax.read("CTRL")
    chk(got == 0x1, f"write to RO register changed CTRL: 0x{got:x}")
    for a in (0x7C, 0x98, 0xC4, 0xFC):
        got = await ax.read(a)
        chk(got == 0, f"unmapped 0x{a:02x} reads 0x{got:x}")
    # 5. gamma port B
    await ax.write("GAMMA_SEL", 1)
    await ax.write("GAMMA_ADDR", 4094)
    await ax.write("GAMMA_DATA", 0xFFFFFF12)
    await ax.write("GAMMA_DATA", 0x34)
    got = await ax.read("GAMMA_ADDR")
    chk(got == 0, f"GAMMA_ADDR after 2 writes from 4094: {got} (expected wrap to 0)")
    await ax.write("GAMMA_DATA", 0x56, strb=0x2)        # no wstrb[0]: no write, no increment
    got = await ax.read("GAMMA_ADDR")
    chk(got == 0, f"GAMMA_DATA without wstrb[0] incremented ADDR: {got}")
    for a, v in ((4094, 0x12), (4095, 0x34), (0, 0)):
        await ax.write("GAMMA_ADDR", a)
        got = await ax.read("GAMMA_DATA")
        chk(got == v, f"gamma[1][{a}] = 0x{got:x} != 0x{v:x}")
    await ax.write("GAMMA_SEL", 2)
    await ax.write("GAMMA_ADDR", 4094)
    got = await ax.read("GAMMA_DATA")
    chk(got == 0, f"gamma[2][4094] = 0x{got:x}: tables are not independent")
    # 6. STATUS W1C with nothing pending, CYCLES running, irq low
    await ax.write("STATUS", 0xFFFFFFFF)
    got = await ax.read("STATUS")
    chk(got == 0, f"STATUS after W1C: 0x{got:x}")
    c1 = await ax.read("CYCLES")
    await ClockCycles(dut.clk, 100)
    c2 = await ax.read("CYCLES")
    chk(100 <= c2 - c1 <= 120, f"CYCLES advanced {c2 - c1} over ~105 cycles")
    chk(int(dut.irq.value) == 0, "irq high without stats_ready")

    d = os.path.join(T.WORK, "axil_regs")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "summary.json"), "w") as f:
        json.dump(dict(test_passed=not errs, checks=checks[0], errors=errs, axil_writes=ax.n_wr,
                       axil_reads=ax.n_rd), f, indent=1)
    dut._log.info("axil_regs: %d checks, %d errors", checks[0], len(errs))
    assert not errs, errs
