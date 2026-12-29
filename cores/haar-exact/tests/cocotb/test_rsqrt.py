"""cocotb (Icarus) unit test: haar_rsqrt vs the bit-exact Python model and vs OpenCV's
(float)(1/sqrt((double)nf)).  Random nf, boundaries, the five exception values, and
random input gaps (in_valid low)."""
import os
import random
import sys

import cocotb
import numpy as np
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
from haarexact import hwmodel as M  # noqa: E402

N_RANDOM = int(os.environ.get('RSQRT_N', '3000'))


@cocotb.test()
async def rsqrt_matches_model(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit='ns').start())
    dut.rst.value = 1
    dut.in_valid.value = 0
    dut.in_nf.value = 0
    dut.in_sb.value = 0
    for _ in range(3):
        await RisingEdge(dut.clk)
    dut.rst.value = 0
    rng = random.Random(5)
    vals = list(M.VNF_EXCEPTIONS) + [23425601, 23425604, 3808124100, 2 ** 25, 2 ** 25 - 1, 2 ** 26 + 1,
                                     2 ** 30, 2 ** 31, 2 ** 32 - 1, 16777217]
    vals += [rng.randrange(23425601, 3808124101) for _ in range(N_RANDOM)]
    sent = []
    got = []
    i = 0
    cyc = 0
    while len(got) < len(vals):
        if i < len(vals) and rng.random() < 0.8:
            dut.in_valid.value = 1
            dut.in_nf.value = vals[i]
            dut.in_sb.value = i & 0xff
            sent.append(vals[i])
            i += 1
        else:
            dut.in_valid.value = 0
        await RisingEdge(dut.clk)
        cyc += 1
        if int(dut.out_valid.value):
            got.append((int(dut.out_vnf.value), int(dut.out_sb.value)))
        assert cyc < 20 * len(vals) + 1000
    bad = 0
    for k, (nf, (v, sb)) in enumerate(zip(sent, got)):
        exp = M.rsqrt_hw(nf)
        ocv = M.f32bits(np.float32(1.0 / np.sqrt(np.float64(nf))))
        if v != exp or v != ocv or sb != (k & 0xff):
            bad += 1
            dut._log.error('nf=%d got %08x model %08x opencv %08x', nf, v, exp, ocv)
    dut._log.info('rsqrt: %d values, %d mismatches', len(sent), bad)
    assert bad == 0
