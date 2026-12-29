#!/usr/bin/env python3
"""Summarise the critical path of a nextpnr --report json: total / routing delay and the chain of
cell groups. usage: scripts/critpath.py build/synth_x/nextpnr_report_50_1.json"""
import json
import sys

d = json.load(open(sys.argv[1]))
for cp in d['critical_paths'][:1]:
    p = cp['path']
    tot = sum(e['delay'] for e in p)
    rt = sum(e['delay'] for e in p if e['type'] == 'routing')
    print('total %.1f ns, routing %.1f ns, %d elements' % (tot, rt, len(p)))
    print('from', p[0]['from']['cell'][:90])
    seen = []
    for e in p:
        if e['type'] != 'logic':
            continue
        c = e['to']['cell']
        for sep in ('_LUT4', '_CCU2C', '_TRELLIS', '_PFUMX', '$'):
            c = c.split(sep)[0]
        c = c[:60]
        if not seen or seen[-1][0] != c:
            seen.append([c, 1])
        else:
            seen[-1][1] += 1
    for c, n in seen:
        print('   %3d  %s' % (n, c))
    print('to', p[-1]['to']['cell'][:90])
