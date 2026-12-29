"""sd_fifo: random push/pop in phases (fill-to-full, drain-to-empty, balanced), checks
ordering, level vs. a reference occupancy model, full/empty flags, throughput."""
import random

import cocotb
from cocotb.triggers import ReadOnly, RisingEdge

from tb_common import report, start, u


@cocotb.test()
async def fifo_random(dut):
    depth = int(dut.DEPTH.value)
    rng = random.Random(1234 + depth)
    await start(dut)
    dut.s_valid.value = 0
    dut.m_ready.value = 0
    dut.s_data.value = 0
    exp = []                 # model contents
    nxt = 0
    mism = 0
    max_level = 0
    seen_full = seen_empty_pop = 0
    phases = [(0.9, 0.1), (0.1, 0.9), (0.5, 0.5), (1.0, 1.0), (1.0, 0.0), (0.0, 1.0), (0.7, 0.7)]
    pushed = popped = 0
    full_rate_cycles = 0
    for ph in range(28):
        pv, pr = phases[ph % len(phases)]
        for _ in range(60):
            await RisingEdge(dut.clk)
            sv = rng.random() < pv
            dut.s_valid.value = int(sv)
            dut.s_data.value = nxt & 0xFFFF
            dut.m_ready.value = int(rng.random() < pr)
            await ReadOnly()
            lvl = u(dut.level)
            max_level = max(max_level, lvl)
            if lvl != len(exp):
                mism += 1
                dut._log.error(f"level {lvl} != model {len(exp)}")
            sr = dut.s_ready.value == 1
            mv = dut.m_valid.value == 1
            if sr and lvl >= depth:
                mism += 1
                dut._log.error("s_ready while full")
            if not sr and lvl < depth - 1:
                mism += 1
                dut._log.error(f"s_ready low at level {lvl}")
            if mv != (lvl > 0):
                mism += 1
                dut._log.error(f"m_valid {mv} at level {lvl}")
            if lvl == depth:
                seen_full += 1
            if mv and dut.m_ready.value == 1:
                got = u(dut.m_data)
                want = exp.pop(0)
                popped += 1
                if got != want:
                    mism += 1
                    dut._log.error(f"data {got:#x} != {want:#x}")
            elif dut.m_ready.value == 1 and lvl == 0:
                seen_empty_pop += 1
            if sv and sr:
                exp.append(nxt & 0xFFFF)
                nxt += 1
                pushed += 1
            if pv == 1.0 and pr == 1.0 and sv and sr and mv:
                full_rate_cycles += 1
    # streaming phase must run at full rate (push and pop every cycle)
    dut._log.info(f"depth={depth} pushed={pushed} popped={popped} max_level={max_level} "
                  f"full_hits={seen_full} empty_pops={seen_empty_pop} full_rate_cycles={full_rate_cycles}")
    if max_level != depth or seen_full == 0 or seen_empty_pop == 0:
        mism += 1
        dut._log.error("full/empty corner not reached")
    if full_rate_cycles < 4 * 60 - 20:
        mism += 1
        dut._log.error("FIFO does not sustain one transfer per clock")
    report(dut, f"sd_fifo_d{depth}", mism)
