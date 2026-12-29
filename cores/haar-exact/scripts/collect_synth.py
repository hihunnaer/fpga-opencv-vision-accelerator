#!/usr/bin/env python3
"""Collect yosys stat / check results of syn/synth.sh runs into build/reports/synth.{json,md}."""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CELLS = ['LUT4', 'TRELLIS_FF', 'DP16KD', 'MULT18X18D', 'TRELLIS_DPR16X4', 'CCU2C', 'L6MUX21', 'PFUMX']


def parse(d):
    st = open(os.path.join(d, 'stat.txt')).read()
    res = {}
    for c in CELLS:
        m = re.findall(r'^\s+%s\s+(\d+)' % c, st, re.M)
        res[c] = int(m[-1]) if m else 0
    chk = open(os.path.join(d, 'check.txt')).read() if os.path.exists(os.path.join(d, 'check.txt')) else ''
    m = re.search(r'Found and reported (\d+) problems', chk)
    res['check_problems'] = int(m.group(1)) if m else None
    log = open(os.path.join(d, 'yosys.log')).read()
    res['latches'] = len(re.findall(r'Latch inferred for signal', log))
    return res


def main():
    cfgs = sys.argv[1:] or ['1:2', '2:2', '4:2', '1:1', '4:1']
    out = {}
    for c in cfgs:
        e, k = c.split(':')
        d = os.path.join(ROOT, 'build', 'syn_e%sc%s' % (e, k))
        if os.path.exists(os.path.join(d, 'stat.txt')):
            out['e%sc%s' % (e, k)] = dict(NENG=int(e), NCOPY=int(k), **parse(d))
    json.dump(out, open(os.path.join(ROOT, 'build', 'reports', 'synth.json'), 'w'), indent=1)
    L = ['| config | LUT4 | FF | DP16KD (EBR) | MULT18X18D | DPR16X4 | check problems | latches |', '|---|---|---|---|---|---|---|---|']
    for k, v in out.items():
        L.append('| NENG=%d NCOPY=%d | %d | %d | %d | %d | %d | %s | %d |' % (
            v['NENG'], v['NCOPY'], v['LUT4'], v['TRELLIS_FF'], v['DP16KD'], v['MULT18X18D'],
            v['TRELLIS_DPR16X4'], v['check_problems'], v['latches']))
    open(os.path.join(ROOT, 'build', 'reports', 'synth.md'), 'w').write('\n'.join(L) + '\n')
    print('\n'.join(L))


if __name__ == '__main__':
    main()
