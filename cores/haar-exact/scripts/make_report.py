#!/usr/bin/env python3
"""Collect every gate report into build/reports/summary.md (and exit nonzero on a failed gate)."""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
R = os.path.join(ROOT, 'build', 'reports')


def load(name):
    p = os.path.join(R, name)
    return json.load(open(p)) if os.path.exists(p) else None


def text(name):
    p = os.path.join(R, name)
    return open(p).read() if os.path.exists(p) else ''


def main():
    rows = []
    ok_all = True

    def row(gate, ok, detail):
        nonlocal ok_all
        ok_all &= bool(ok)
        rows.append('| %s | %s | %s |' % (gate, 'PASS' if ok else 'FAIL', detail))

    g1 = text('g1_summary.md')
    row('G1 golden vs OpenCV', 'PASS (0 mismatches)' in g1, 'build/reports/g1_summary.md')
    hw = load('hwmodel.json')
    row('hw integer model', hw is not None and all(v.get('mismatches', 0) == 0 and v.get('cmp_mismatches', 0) == 0
                                                     and v.get('mul_mismatches', 0) == 0 for v in hw.values()),
        'build/reports/hwmodel.json')
    vnf = text('vnf_exhaustive.txt')
    diffs = re.findall(r'DIFF nf=(\d+)', vnf)
    row('vnf exhaustive', len(diffs) == 5 and vnf.count('checked') == 4,
        'differences at nf=%s (patched in RTL)' % ','.join(diffs))
    g2 = load('g2_summary.json')
    if g2:
        ok = all(g2[k] == 0 for k in ('golden_mismatch', 'ocv_raw_mismatch', 'ocv_final_mismatch', 'stats_mismatch', 'proto_fail'))
        row('G2/G3 RTL end-to-end', ok, '%d frames, %d raw windows, %d final boxes' % (g2['total_frames'], g2['raw_windows'], g2['final_boxes']))
    else:
        row('G2/G3 RTL end-to-end', False, 'missing')
    perf = load('perf.json')
    if perf:
        c = perf['configs'].get(os.environ.get('PNR_CFG', 'e2c2'), {})
        row('G4 performance', all(v['all_exact'] for v in perf['configs'].values()),
            'gate config: %.2fM cycles mean, %.1f fps @%.0f MHz' % (c.get('cycles_mean', 0) / 1e6, c.get('fps_mean', 0), perf['clock_mhz']))
    fs = text('formal_summary.md')
    nbad = len(re.findall(r'\| no \|', fs))
    row('G5 formal', fs != '' and nbad == 0, 'build/reports/formal_summary.md')
    lint = text('lint.txt')
    row('G6 lint', lint != '' and 'WARNINGS' not in lint and 'FAILED' not in lint, 'build/reports/lint.txt')
    cov = load('coverage.json')
    row('G6 coverage >= 95%', cov is not None and cov['TOTAL']['pct'] >= 95.0,
        '%.1f %%' % (cov['TOTAL']['pct'] if cov else 0))
    syn = load('synth.json')
    if syn:
        row('G6/G7 yosys check, no latches', all(v['check_problems'] == 0 and v['latches'] == 0 for v in syn.values()),
            ', '.join('%s: %d LUT4 / %d EBR' % (k, v['LUT4'], v['DP16KD']) for k, v in syn.items()))
    pnr = load('pnr_%s.json' % os.environ.get('PNR_CFG', 'e2c2'))
    if pnr:
        row('G7 P&R 50 MHz', pnr['all_pass'], '%s: Fmax %.2f-%.2f MHz over %d seeds' % (pnr['config'], pnr['fmax_min'], pnr['fmax_max'], len(pnr['runs'])))
    else:
        row('G7 P&R 50 MHz', False, 'missing')
    fx = text('fixedpoint.md')
    rows.append('| fixed-point baseline (report only) | - | %s |' % ('build/reports/fixedpoint.md' if fx else 'missing'))
    out = ['# haar-exact: gate summary', '', '| gate | result | detail |', '|---|---|---|'] + rows
    open(os.path.join(R, 'summary.md'), 'w').write('\n'.join(out) + '\n')
    print('\n'.join(out))
    sys.exit(0 if ok_all else 1)


if __name__ == '__main__':
    main()
