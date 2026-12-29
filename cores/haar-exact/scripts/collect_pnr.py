#!/usr/bin/env python3
"""Collect nextpnr gate runs (syn/run_pnr.sh) into build/reports/pnr.json / pnr.md."""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    cfg = sys.argv[1]
    seeds = sys.argv[2:]
    d = os.path.join(ROOT, 'build', 'syn_' + cfg)
    rows = []
    for s in seeds:
        log = open(os.path.join(d, 'pnr_seed%s.log' % s)).read()
        fm = re.findall(r"Max frequency for clock '[^']*': ([0-9.]+) MHz \((PASS|FAIL)", log)
        util = {}
        for k in ('TRELLIS_SLICE', 'TRELLIS_COMB', 'TRELLIS_FF', 'DP16KD', 'MULT18X18D', 'TRELLIS_IO'):
            m = re.findall(r'%s:\s+(\d+)/\s*(\d+)' % k, log)
            if m:
                util[k] = [int(m[-1][0]), int(m[-1][1])]
        ok = ('ERROR' not in log) and bool(fm) and fm[-1][1] == 'PASS'
        rows.append(dict(seed=int(s), fmax_mhz=float(fm[-1][0]) if fm else None, passed=ok, util=util))
    out = dict(config=cfg, device='LFE5U-85F CABGA381', gate_mhz=50.0, runs=rows,
               all_pass=all(r['passed'] for r in rows),
               fmax_min=min(r['fmax_mhz'] or 0 for r in rows), fmax_max=max(r['fmax_mhz'] or 0 for r in rows))
    json.dump(out, open(os.path.join(ROOT, 'build', 'reports', 'pnr_%s.json' % cfg), 'w'), indent=1)
    json.dump(out, open(os.path.join(ROOT, 'build', 'reports', 'pnr.json'), 'w'), indent=1)
    L = ['# G7 nextpnr-ecp5 (%s, LFE5U-85F, gate 50 MHz, no --timing-allow-fail)' % cfg, '',
         '| seed | Fmax MHz | gate | LUT4 (COMB) | FF | EBR | MULT18 |', '|---|---|---|---|---|---|---|']
    for r in rows:
        u = r['util']
        g = lambda k: '%d/%d' % tuple(u[k]) if k in u else '-'
        L.append('| %d | %.2f | %s | %s | %s | %s | %s |' % (r['seed'], r['fmax_mhz'] or 0, 'PASS' if r['passed'] else 'FAIL',
                                                       g('TRELLIS_COMB'), g('TRELLIS_FF'), g('DP16KD'), g('MULT18X18D')))
    open(os.path.join(ROOT, 'build', 'reports', 'pnr_%s.md' % cfg), 'w').write('\n'.join(L) + '\n')
    open(os.path.join(ROOT, 'build', 'reports', 'pnr.md'), 'w').write('\n'.join(L) + '\n')
    print('\n'.join(L))
    sys.exit(0 if out['all_pass'] else 1)


if __name__ == '__main__':
    main()
