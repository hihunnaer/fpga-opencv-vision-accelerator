"""h264_cabac_engine vs golden/cabac.py (the standard's bit-serial encoder).

Random slices: random SliceQP / init table (I, idc 0..2), then random bins -- decisions on all 276
contexts (skewed towards the current MPS, runs on one context for the forwarding paths, uniform),
bypass runs, terminate 0, and terminate 1 + flush followed by re-initialisation (I_PCM), ending with
terminate 1.  Input gaps and output back-pressure are random.  The packer commands are reassembled
into bits and must equal the golden bits; the bin counter must equal the number of bins."""
import os
import random
import sys

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, ReadOnly

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')
sys.path.insert(0, os.path.join(ROOT, 'golden'))
import cabac as cb  # noqa: E402


def gen_slice(rnd, n):
    """list of segments; each segment = bins until a terminate 1 (flush)."""
    qp = rnd.choice([0, 10, 22, 28, 37, 51, rnd.randint(0, 51)])
    is_i = rnd.random() < 0.4
    idc = rnd.randint(0, 2)
    ctx = cb.Contexts(qp, is_i, idc)
    bits = []
    ref = cb.CabacEncoder(ctx, bits)
    seq = []           # (kind, ctx, val)
    skew = rnd.choice([0.5, 0.85, 0.97, 0.995])
    c_run = rnd.randrange(276)
    i = 0
    while i < n:
        k = rnd.random()
        if k < 0.75:
            c = c_run if rnd.random() < 0.4 else rnd.randrange(276)
            if rnd.random() < 0.05:
                c_run = rnd.randrange(276)
            v = ctx.mps[c] if rnd.random() < skew else 1 - ctx.mps[c]
            ref.decision(c, v)
            seq.append((0, c, v))
        elif k < 0.95:
            for _ in range(rnd.randint(1, 20)):
                v = rnd.randrange(2)
                ref.bypass(v)
                seq.append((1, 0, v))
        elif k < 0.99:
            ref.terminate(0)
            seq.append((2, 276, 0))
        else:
            ref.terminate(1)
            seq.append((2, 276, 1))
            seq.append(('pcm',))
            ref.init_engine()
        i += 1
    ref.terminate(1)
    seq.append((2, 276, 1))
    return qp, (3 if is_i else idc), seq, bits


async def collect(dut, out, ctl):
    while True:
        await RisingEdge(dut.clk)
        await ReadOnly()
        if int(dut.o_valid.value) and int(dut.o_ready.value):
            n = int(dut.o_len.value)
            v = int(dut.o_bits.value)
            out.extend((v >> (n - 1 - j)) & 1 for j in range(n))


async def backpressure(dut, rnd, ctl):
    while True:
        await RisingEdge(dut.clk)
        dut.o_ready.value = 1 if rnd.random() < ctl['p_ready'] else 0


async def wait_idle(dut):
    while True:
        await RisingEdge(dut.clk)
        await ReadOnly()
        if int(dut.idle.value):
            await RisingEdge(dut.clk)
            return


@cocotb.test()
async def test_engine(dut):
    rnd = random.Random(int(os.environ.get('SEED', '1')))
    cocotb.start_soon(Clock(dut.clk, 10, units='ns').start())
    dut.rst_n.value = 0
    dut.init_go.value = 0
    dut.eng_reinit.value = 0
    dut.b_valid.value = 0
    dut.b_kind.value = 0
    dut.b_ctx.value = 0
    dut.b_val.value = 0
    dut.o_ready.value = 1
    for _ in range(3):
        await RisingEdge(dut.clk)
    dut.rst_n.value = 1
    out = []
    ctl = {'p_ready': 1.0}
    cocotb.start_soon(collect(dut, out, ctl))
    cocotb.start_soon(backpressure(dut, rnd, ctl))
    total_bits = total_bins = 0
    for sl in range(60):
        n = rnd.choice([50, 300, 2000])
        qp, tab, seq, bits = gen_slice(rnd, n)
        ctl['p_ready'] = rnd.choice([1.0, 1.0, 0.6, 0.2])
        p_gap = rnd.choice([0.0, 0.0, 0.3])
        del out[:]
        await RisingEdge(dut.clk)
        dut.init_qp.value = qp
        dut.init_tab.value = tab
        dut.init_go.value = 1
        await RisingEdge(dut.clk)
        dut.init_go.value = 0
        nb = 0
        for it in seq:
            if it[0] == 'pcm':
                dut.b_valid.value = 0
                await wait_idle(dut)
                dut.eng_reinit.value = 1
                await RisingEdge(dut.clk)
                dut.eng_reinit.value = 0
                continue
            while rnd.random() < p_gap:
                dut.b_valid.value = 0
                await RisingEdge(dut.clk)
            dut.b_valid.value = 1
            dut.b_kind.value = it[0]
            dut.b_ctx.value = it[1] if it[0] == 0 else 0
            dut.b_val.value = it[2]
            while True:                     # handshake: b_ready as seen by the next clock edge
                await ReadOnly()
                acc = int(dut.b_ready.value)
                await RisingEdge(dut.clk)
                if acc:
                    break
            nb += 1
        dut.b_valid.value = 0
        await wait_idle(dut)
        for _ in range(4):
            await RisingEdge(dut.clk)
        assert int(dut.bin_cnt.value) == nb, (sl, int(dut.bin_cnt.value), nb)
        if out != bits:
            k = next((i for i in range(min(len(out), len(bits))) if out[i] != bits[i]), min(len(out), len(bits)))
            assert False, 'slice %d (qp %d tab %d, %d bins): %d vs %d bits, first difference at bit %d' % (
                sl, qp, tab, nb, len(out), len(bits), k)
        assert int(dut.os_ovf.value) == 0
        total_bits += len(bits)
        total_bins += nb
    dut._log.info('60 slices, %d bins, %d bits: RTL == golden' % (total_bins, total_bits))
