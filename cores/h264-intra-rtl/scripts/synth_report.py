#!/usr/bin/env python3
"""Collect Yosys/nextpnr results into reports/synth_ecp5.{json,md}."""
import argparse
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ap = argparse.ArgumentParser()
ap.add_argument('--freq', default='50')
ap.add_argument('--seeds', default='1 2 3')
a = ap.parse_args()
seeds = [int(x) for x in a.seeds.split()]
a.seed = str(seeds[0])
S = os.path.join(ROOT, os.environ.get('SYNTH_OUT', os.path.join('build', 'synth')))
log = open(os.path.join(S, 'nextpnr_%s_%s.log' % (a.freq, a.seed))).read()
rep = json.load(open(os.path.join(S, 'nextpnr_report_%s_%s.json' % (a.freq, a.seed))))
fmax = [float(x) for x in re.findall(r'Max frequency for clock\s+\S+: ([\d.]+) MHz', log)]
util = {k: (v['used'], v['available']) for k, v in rep['utilization'].items() if v['used']}
stat = open(os.path.join(S, 'yosys_stat.txt')).read()
cells = dict((m[0], int(m[1])) for m in re.findall(r'^\s+([A-Z][A-Z0-9_]+)\s+(\d+)\s*$', stat, re.M))
lut4 = cells.get('LUT4', 0)
out = {'device': 'LFE5U-85F-6 CABGA381', 'target_mhz': float(a.freq), 'seed': int(a.seed),
       'fmax_mhz': fmax[-1] if fmax else None, 'timing_pass': bool(fmax) and fmax[-1] >= float(a.freq),
       'yosys_LUT4': lut4, 'yosys_TRELLIS_FF': cells.get('TRELLIS_FF', 0), 'yosys_DP16KD': cells.get('DP16KD', 0),
       'yosys_MULT18X18D': cells.get('MULT18X18D', 0), 'yosys_CCU2C': cells.get('CCU2C', 0),
       'yosys_TRELLIS_DPR16X4': cells.get('TRELLIS_DPR16X4', 0), 'nextpnr_utilization': util}
per = {}
for sd in seeds:
    lg = open(os.path.join(S, 'nextpnr_%s_%d.log' % (a.freq, sd))).read()
    f = [float(x) for x in re.findall(r'Max frequency for clock\s+\S+: ([\d.]+) MHz', lg)]
    per[sd] = f[-1] if f else None
out['seeds'] = per
out['timing_pass'] = all(v is not None and v >= float(a.freq) for v in per.values())
json.dump(out, open(os.path.join(ROOT, 'reports', 'synth_ecp5.json'), 'w'), indent=1)
md = ['# ECP5 synthesis / place & route', '',
      'Yosys 0.33 `synth_ecp5` + nextpnr-ecp5 0.6, LFE5U-85F-6 CABGA381, target %s MHz, seed %s, **no** `--timing-allow-fail`.' % (a.freq, a.seed), '',
      '| resource | used | available |', '|---|---|---|']
for k in ('TRELLIS_COMB', 'TRELLIS_FF', 'DP16KD', 'MULT18X18D', 'TRELLIS_RAMW', 'CCU2C'):
    if k in util:
        md.append('| %s | %d | %d |' % (k, util[k][0], util[k][1]))
md += ['', 'Yosys cell counts: LUT4 %d, CCU2C (carry) %d, FF %d, DP16KD %d, MULT18X18D %d, DPR16X4 %d' % (
    lut4, out['yosys_CCU2C'], out['yosys_TRELLIS_FF'], out['yosys_DP16KD'], out['yosys_MULT18X18D'], out['yosys_TRELLIS_DPR16X4']),
       '', '**Fmax (nextpnr, final) per seed:** ' + ', '.join('seed %d: %.2f MHz' % (k, v) for k, v in per.items()),
       '', 'Timing at %s MHz over all seeds: **%s** (resource table above is for seed %s)' % (a.freq, 'PASS' if out['timing_pass'] else 'FAIL', a.seed)]
open(os.path.join(ROOT, 'reports', 'synth_ecp5.md'), 'w').write('\n'.join(md) + '\n')
print('\n'.join(md))
