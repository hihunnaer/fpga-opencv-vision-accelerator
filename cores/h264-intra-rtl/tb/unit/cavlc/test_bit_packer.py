"""cocotb tests for h264_bit_packer vs a model built on golden BitWriter."""
import cocotb
from cocotb.triggers import FallingEdge

from tb_common import get_rng, setup_clock_reset, settle, summary
import h264_golden as G


def model(cmds):
    """cmds: list of (len, bits, align, ep, last). returns [(byte, ep, last)]."""
    bw = G.BitWriter()
    flags = []           # per completed byte: (ep, last)
    for n, bits, align, ep, last in cmds:
        before = len(bw.bits) // 8
        bw.u(n, bits & ((1 << n) - 1) if n else 0)
        if align:
            bw.align_zero()
        after = len(bw.bits) // 8
        for k in range(before, after):
            flags.append((ep, bool(last) and k == after - 1))
    nfull = len(bw.bits) // 8
    data = G.BitWriter()
    data.bits = bw.bits[:nfull * 8]
    by = data.tobytes()
    return [(by[i], flags[i][0], flags[i][1]) for i in range(nfull)]


def random_cmds(rng, n):
    cmds = []
    ep = 1
    for i in range(n):
        if rng.random() < 0.05:
            ep ^= 1
        r = rng.random()
        if r < 0.1:
            ln = 0
        elif r < 0.25:
            ln = 32
        elif r < 0.6:
            ln = rng.randint(1, 8)
        else:
            ln = rng.randint(0, 32)
        bits = rng.getrandbits(32)                       # garbage above ln must be ignored
        if rng.random() < 0.2:
            bits = 0 if rng.random() < 0.5 else 0xFFFFFFFF
        last = 1 if rng.random() < 0.03 else 0
        if last and ln == 0:
            ln = 1
        align = 1 if (last or rng.random() < 0.08) else 0
        cmds.append((ln, bits, align, ep, last))
    cmds.append((1, 1, 1, ep, 1))                        # flush everything
    return cmds


async def run(dut, rng, cmds, in_prob, out_prob):
    exp = model(cmds)
    got = []
    i = 0
    holding = False
    stall = 0
    await FallingEdge(dut.clk)
    while i < len(cmds) or len(got) < len(exp):
        if not holding and i < len(cmds) and rng.random() < in_prob:
            n, bits, align, ep, last = cmds[i]
            dut.in_len.value = n
            dut.in_bits.value = bits
            dut.in_align.value = align
            dut.in_ep.value = ep
            dut.in_last.value = last
            holding = True
        dut.in_valid.value = 1 if holding else 0
        ro = 1 if rng.random() < out_prob else 0
        dut.out_ready.value = ro
        await settle()
        if holding and int(dut.in_ready.value):
            holding = False
            i += 1
        if ro and int(dut.out_valid.value):
            got.append((int(dut.out_data.value), int(dut.out_ep.value), bool(int(dut.out_last.value))))
            stall = 0
        stall += 1
        assert stall < 1000, 'packer hang'
        await FallingEdge(dut.clk)
    dut.in_valid.value = 0
    # drain: nothing more may come out
    for _ in range(20):
        dut.out_ready.value = 1
        await settle()
        if int(dut.out_valid.value):
            got.append((int(dut.out_data.value), int(dut.out_ep.value), bool(int(dut.out_last.value))))
        await FallingEdge(dut.clk)
    mism = sum(1 for a, b in zip(exp, got) if a != b) + abs(len(exp) - len(got))
    if mism:
        for k, (a, b) in enumerate(zip(exp, got)):
            if a != b:
                dut._log.error('byte %d exp=%s got=%s', k, a, b)
                break
        dut._log.error('len exp=%d got=%d', len(exp), len(got))
    return len(cmds), len(exp), mism


@cocotb.test()
async def test_bit_packer_random(dut):
    await setup_clock_reset(dut)
    rng = get_rng('packer')
    dut.in_valid.value = 0
    tc = tb = tm = 0
    for in_prob, out_prob, n in ((1.0, 1.0, 4000), (1.0, 0.5, 4000), (0.5, 1.0, 3000),
                                 (0.7, 0.3, 3000), (0.3, 0.9, 2000), (1.0, 0.1, 1000)):
        c, b, m = await run(dut, rng, random_cmds(rng, n), in_prob, out_prob)
        tc += c
        tb += b
        tm += m
    summary(dut._log, 'bit_packer.random', tc, tm, 'bytes=%d' % tb)


@cocotb.test()
async def test_bit_packer_throughput(dut):
    """1-bit commands must be accepted every cycle; 8-bit aligned commands too
    (byte extraction and command acceptance overlap)."""
    await setup_clock_reset(dut)
    mism = 0
    for n in (1, 8):
        cmds = [(n, 0xA5 if n == 8 else 1, 0, 1, 0)] * 64
        dut.out_ready.value = 1
        dut.in_valid.value = 1
        dut.in_len.value = n
        dut.in_bits.value = cmds[0][1]
        dut.in_align.value = 0
        dut.in_ep.value = 1
        dut.in_last.value = 0
        await FallingEdge(dut.clk)
        acc = 0
        for _ in range(64):
            await settle()
            acc += int(dut.in_ready.value)
            await FallingEdge(dut.clk)
        dut.in_valid.value = 0
        if acc != 64:
            mism += 1
            dut._log.error('len=%d: only %d/64 cycles accepted', n, acc)
        for _ in range(20):
            await FallingEdge(dut.clk)
    summary(dut._log, 'bit_packer.throughput', 128, mism)
