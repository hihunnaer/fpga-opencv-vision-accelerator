"""Shared helpers for the CAVLC / bitstream unit tests (cocotb 2.x, Icarus)."""
import os
import random
import sys

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, FallingEdge, Timer

_HERE = os.path.dirname(os.path.abspath(__file__))
GOLDEN = os.path.abspath(os.path.join(_HERE, '..', '..', '..', 'golden'))
if GOLDEN not in sys.path:
    sys.path.insert(0, GOLDEN)

CLK_NS = 10


def get_rng(name):
    """Reproducible RNG; override with env CAVLC_SEED."""
    seed = int(os.environ.get('CAVLC_SEED', '12345'))
    return random.Random('%s-%d' % (name, seed))


async def setup_clock_reset(dut):
    cocotb.start_soon(Clock(dut.clk, CLK_NS, unit='ns').start())
    dut.rst_n.value = 0
    for _ in range(3):
        await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1


async def settle():
    """Called right after a falling edge: let combinational outputs settle."""
    await Timer(1, unit='ns')


def summary(log, name, vectors, mismatches, extra=''):
    line = 'SUMMARY %-32s vectors=%-8d mismatches=%d %s' % (name, vectors, mismatches, extra)
    log.info(line)
    assert mismatches == 0, line


async def pulse_reset(dut, cycles=2):
    """synchronous reset pulse (clock already running), returns at a falling edge."""
    await FallingEdge(dut.clk)
    dut.rst_n.value = 0
    for _ in range(cycles):
        await FallingEdge(dut.clk)
    dut.rst_n.value = 1
