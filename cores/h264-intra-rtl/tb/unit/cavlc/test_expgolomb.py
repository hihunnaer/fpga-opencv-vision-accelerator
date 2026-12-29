"""cocotb test for h264_expgolomb: exhaustive over the whole 17-bit code_num range."""
import cocotb
from cocotb.triggers import Timer

from tb_common import summary
import h264_golden as G


@cocotb.test()
async def test_expgolomb_exhaustive(dut):
    mism = 0
    n = 0
    for k in range(1 << 17):
        dut.code_num.value = k
        await Timer(1, unit='ns')
        bw = G.BitWriter()
        bw.ue(k)
        exp_len = len(bw.bits)
        exp_val = int(''.join(map(str, bw.bits)), 2)
        ln = int(dut.len.value)
        bits = int(dut.bits.value)
        n += 1
        if ln != exp_len or bits != exp_val:
            mism += 1
            if mism <= 10:
                dut._log.error('ue(%d): exp len=%d bits=%x got len=%d bits=%x', k, exp_len, exp_val, ln, bits)
    summary(dut._log, 'expgolomb.exhaustive', n, mism, '(code_num 0..131071; len<=32 for code_num<=65534)')
