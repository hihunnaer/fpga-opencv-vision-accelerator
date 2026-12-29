#!/usr/bin/env python3
"""Summarise verilator_coverage --annotate output (line coverage per RTL file)."""
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ANN = os.path.join(ROOT, 'build', 'cov', 'annotated')


def main():
    res = {}
    tot_c = tot_n = 0
    for fn in sorted(os.listdir(ANN)):
        if not fn.endswith('.sv'):
            continue
        cov = unc = 0
        unc_lines = []
        for i, ln in enumerate(open(os.path.join(ANN, fn)), 1):
            m = re.match(r'^([ %~+-])(\d{6,})\s', ln)   # counts >= 10^6 have more digits
            if not m:
                continue
            if m.group(1) == '%' or (int(m.group(2)) == 0 and m.group(1) != ' '):
                unc += 1
                unc_lines.append(i)
            else:
                cov += 1
        res[fn] = dict(covered=cov, total=cov + unc, pct=100.0 * cov / max(1, cov + unc), uncovered_lines=unc_lines[:40])
        tot_c += cov
        tot_n += cov + unc
    res['TOTAL'] = dict(covered=tot_c, total=tot_n, pct=100.0 * tot_c / max(1, tot_n))
    json.dump(res, open(os.path.join(ROOT, 'build', 'reports', 'coverage.json'), 'w'), indent=1)
    L = ['# Verilator line coverage (G6)', '', '| file | covered | coverable lines | % |', '|---|---|---|---|']
    for k, v in res.items():
        L.append('| %s | %d | %d | %.1f |' % (k, v['covered'], v['total'], v['pct']))
    L.append('')
    for k, v in res.items():
        if k != 'TOTAL' and v['uncovered_lines']:
            L.append('- %s uncovered lines (annotated file numbering): %s' % (k, v['uncovered_lines']))
    open(os.path.join(ROOT, 'build', 'reports', 'coverage.md'), 'w').write('\n'.join(L) + '\n')
    print('\n'.join(L))


if __name__ == '__main__':
    main()
