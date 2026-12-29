"""cocotb tests for h264_ep_insert vs golden emulation_prevention()."""
import cocotb
from cocotb.triggers import FallingEdge

from tb_common import get_rng, setup_clock_reset, settle, summary, pulse_reset
import h264_golden as G


def model(stream):
    """stream: [(data, ep, last)] -> [(data, last)].
    golden emulation_prevention is applied to each maximal run of ep=1 bytes
    (an ep=0 byte resets the zero counter); last stays on the original byte."""
    out = []
    i = 0
    while i < len(stream):
        if not stream[i][1]:
            out.append((stream[i][0], stream[i][2]))
            i += 1
            continue
        j = i
        while j < len(stream) and stream[j][1]:
            j += 1
        seg = stream[i:j]
        data = bytes(d for d, _, _ in seg)
        ep = G.emulation_prevention(data)
        # emulation_prevention is streaming (prefix-consistent): the output
        # index of input byte k is len(ep(data[:k+1])) - 1
        lastpos = set()
        for k, (_, _, last) in enumerate(seg):
            if last:
                lastpos.add(len(G.emulation_prevention(data[:k + 1])) - 1)
        out += [(b, p in lastpos) for p, b in enumerate(ep)]
        i = j
    return out


def random_stream(rng, n):
    s = []
    ep = 1
    for _ in range(n):
        if rng.random() < 0.04:
            ep ^= 1
        r = rng.random()
        if r < 0.45:
            d = 0
        elif r < 0.75:
            d = rng.randint(1, 3)
        elif r < 0.8:
            d = 4
        else:
            d = rng.randint(0, 255)
        last = 1 if rng.random() < 0.03 else 0
        s.append((d, ep, last))
    return s


async def run(dut, rng, stream, in_prob, out_prob):
    # each stream starts with a fresh zero counter (the model has no history)
    dut.in_valid.value = 0
    await pulse_reset(dut)
    exp = model(stream)
    got = []
    i = 0
    holding = False
    stall = 0
    await FallingEdge(dut.clk)
    while i < len(stream) or len(got) < len(exp):
        if not holding and i < len(stream) and rng.random() < in_prob:
            d, ep, last = stream[i]
            dut.in_data.value = d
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
            got.append((int(dut.out_data.value), bool(int(dut.out_last.value))))
            stall = 0
        stall += 1
        assert stall < 1000, 'ep_insert hang'
        await FallingEdge(dut.clk)
    dut.in_valid.value = 0
    for _ in range(10):
        dut.out_ready.value = 1
        await settle()
        if int(dut.out_valid.value):
            got.append((int(dut.out_data.value), bool(int(dut.out_last.value))))
        await FallingEdge(dut.clk)
    mism = sum(1 for a, b in zip(exp, got) if a != b) + abs(len(exp) - len(got))
    if mism:
        for k, (a, b) in enumerate(zip(exp, got)):
            if a != b:
                dut._log.error('byte %d exp=%s got=%s', k, a, b)
                break
        dut._log.error('len exp=%d got=%d', len(exp), len(got))
    return len(stream), len(exp) - len(stream), mism


@cocotb.test()
async def test_ep_insert_random(dut):
    await setup_clock_reset(dut)
    rng = get_rng('ep')
    dut.in_valid.value = 0
    tn = ti = tm = 0
    for in_prob, out_prob, n in ((1.0, 1.0, 6000), (1.0, 0.5, 5000), (0.5, 1.0, 5000),
                                 (0.7, 0.3, 4000), (0.3, 0.8, 3000)):
        n_in, n_ins, m = await run(dut, rng, random_stream(rng, n), in_prob, out_prob)
        tn += n_in
        ti += n_ins
        tm += m
    summary(dut._log, 'ep_insert.random', tn, tm, 'inserted_03=%d' % ti)


@cocotb.test()
async def test_ep_insert_directed(dut):
    """classic patterns incl. 00 00 00 00, 00 00 03 03, ep=0 resetting the counter."""
    await setup_clock_reset(dut)
    rng = get_rng('epd')
    dut.in_valid.value = 0
    pats = [
        [(0, 1, 0), (0, 1, 0), (0, 1, 0), (0, 1, 0), (0, 1, 1)],
        [(0, 1, 0), (0, 1, 0), (3, 1, 0), (0, 1, 0), (0, 1, 0), (3, 1, 1)],
        [(0, 1, 0), (0, 0, 0), (0, 1, 0), (1, 1, 1)],          # ep=0 byte resets
        [(0, 0, 0), (0, 0, 0), (0, 0, 0), (1, 0, 1)],          # start code untouched
        [(0, 1, 0), (0, 1, 0), (2, 1, 1), (0, 1, 0), (0, 1, 0), (4, 1, 1)],
        [(0, 1, 0), (0, 1, 1), (0, 1, 0)],                     # last inside zero run
    ]
    tn = tm = 0
    for p in pats:
        for ip, op in ((1.0, 1.0), (0.5, 0.5)):
            n_in, _, m = await run(dut, rng, p, ip, op)
            tn += n_in
            tm += m
    summary(dut._log, 'ep_insert.directed', tn, tm)
