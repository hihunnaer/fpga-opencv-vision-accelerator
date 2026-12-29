#!/usr/bin/env python3
"""v2.1 study: what would a 2-bins-per-clock residual path buy?

Golden CABAC bin mix of the perf content (2 photos 320x240, Intra4x4 on, deblocking on) at QP 16 / 28 / 40:
decision bins of the residual (coded_block_flag 85..104, significant / last 105..226, abs_level 227..275),
other decision bins, bypass bins (sign, UEG0 suffix, mvd suffix), terminate bins.
Upper bounds per MB if the engine took 2 bins per clock for
  (a) the bypass bins (pairs of bypass bins, the usual cheap extension), and
  (b) every residual decision bin as well (significant + last pairs etc.),
compared with the measured RTL cycles / MB (reports/perf.json, stage B is the bottleneck only where
cycles/MB > stage A).  Output: reports/bins_study.md.
"""
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
import h264_golden as g  # noqa: E402
import testimages as ti  # noqa: E402

IMAGES = ['astronaut', 'coffee']


def main():
    L = ['# v2.1 study: 2 bins per clock for the residual?', '',
         'Golden CABAC bins per MB, 2 photos 320x240 all-intra (I4 on), the perf content.', '',
         '| QP | bins/MB | residual decision | other decision | bypass | terminate | '
         'cycles saved/MB, 2 bypass bins/clk | cycles saved/MB, 2 bins/clk for all residual bins |',
         '|---|---|---|---|---|---|---|---|']
    out = {}
    for qp in (16, 28, 40):
        tot = dict(bins=0, res=0, oth=0, byp=0, term=0, mbs=0)
        for name in IMAGES:
            _, Y, U, V = ti.get_test_image(name, 320, 240)
            r = g.encode_frame(np.asarray(Y).tolist(), np.asarray(U).tolist(), np.asarray(V).tolist(), qp,
                               i4=True, cabac=True)
            e = r.cabac.e
            dec = [sum(c) for c in e.ctx_use]
            res = sum(dec[85:276])
            term = dec[276]
            oth = sum(dec[:85]) + sum(dec[277:])
            tot['bins'] += e.bins
            tot['res'] += res
            tot['oth'] += oth
            tot['term'] += term
            tot['byp'] += e.bins - res - oth - term
            tot['mbs'] += 300
        n = tot['mbs']
        b = {k: tot[k] / n for k in ('bins', 'res', 'oth', 'byp', 'term')}
        save_a = b['byp'] / 2
        save_b = (b['byp'] + b['res']) / 2
        out[qp] = dict(b, save_bypass=save_a, save_all=save_b)
        L.append(f"| {qp} | {b['bins']:.0f} | {b['res']:.0f} | {b['oth']:.0f} | {b['byp']:.0f} | {b['term']:.1f} | "
                 f"<= {save_a:.0f} | <= {save_b:.0f} |")
    open(os.path.join(ROOT, 'reports', 'bins_study.md'), 'w').write('\n'.join(L) + '\n')
    json.dump(out, open(os.path.join(ROOT, 'reports', 'bins_study.json'), 'w'), indent=1)
    print('\n'.join(L))


if __name__ == '__main__':
    main()
