"""h264_dbk_filter_p (pipelined, used by h264_deblock) vs golden filter_line:
same vector generator as test_dbk_filter, two clock edges between input and output."""
import cocotb
from cocotb.triggers import Timer

from test_dbk_filter import run_vectors


@cocotb.test()
async def dbk_filter_p_vectors(dut):
    dut.clk.value = 0
    await Timer(1, unit='ns')

    async def settle():               # latency 2: two clock edges
        await Timer(1, unit='ns')
        for _ in range(2):
            dut.clk.value = 1
            await Timer(1, unit='ns')
            dut.clk.value = 0
            await Timer(1, unit='ns')
    await run_vectors(dut, settle, 'dbk_filter_p')
