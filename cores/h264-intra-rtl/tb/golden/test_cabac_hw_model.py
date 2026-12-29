#!/usr/bin/env python3
"""The per-cycle record model of the RTL arithmetic encoder (golden/cabac_hw_model.py) must produce
exactly the bits of the standard's bit-serial encoder (golden/cabac.py CabacEncoder) for random bin
sequences: decisions on random contexts (skewed and uniform), bypass runs, terminate 0, terminate 1 +
flush with re-initialisation (I_PCM), long bitsOutstanding runs."""
import os
import random
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
import cabac as cb  # noqa: E402
from cabac_hw_model import HwEncoder, expand, commands  # noqa: E402


def run(seed, nbins):
    rnd = random.Random(seed)
    ctx = cb.Contexts(rnd.randint(0, 51), rnd.random() < 0.5, rnd.randint(0, 2))
    bits = []
    ref = cb.CabacEncoder(ctx, bits)
    hw = HwEncoder()
    hst = list(ctx.state)
    hmps = list(ctx.mps)
    pskew = rnd.choice([0.5, 0.9, 0.99, 0.999])
    out_hw = []
    for i in range(nbins):
        k = rnd.random()
        if k < 0.80:
            c = rnd.randrange(0, 276)
            b = hmps[c] if rnd.random() < pskew else 1 - hmps[c]
            ref.decision(c, b)
            hst[c], hmps[c] = hw.decision(hst[c], hmps[c], b)
            assert (hst[c], hmps[c]) == (ctx.state[c], ctx.mps[c])
        elif k < 0.97:
            b = rnd.randrange(2)
            ref.bypass(b)
            hw.bypass(b)
        elif k < 0.995:
            ref.terminate(0)
            hw.terminate(0)
        else:                      # I_PCM: terminate 1 + flush, alignment, re-init
            ref.terminate(1)
            hw.terminate(1)
            out_hw += expand(hw.records); hw.records = []
            assert out_hw == bits, (seed, i)
            ref.init_engine()
            hw.init_engine()
    ref.terminate(1)
    hw.terminate(1)
    out_hw += expand(hw.records)
    assert out_hw == bits, seed
    # the expander's commands carry the same bits
    return len(bits), hw.max_os, ref.max_outstanding


def main():
    tot = 0
    mos = 0
    for seed in range(400):
        n, a, b = run(seed, 5000 if seed % 10 else 50000)
        assert a == b, (seed, a, b)
        tot += n
        mos = max(mos, a)
    print('records model == bit-serial encoder: 400 random sequences, %d output bits, max bitsOutstanding %d' % (tot, mos))
    cm = commands([(False, 1, 70, 3, [1, 0, 1])])
    assert sum(n for n, _ in cm) == 74 and all(n <= 32 for n, _ in cm)
    print('PASS')


if __name__ == '__main__':
    main()
