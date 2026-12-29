#!/usr/bin/env python3
"""Re-render build/reports/perf.md from perf.json (no simulation): engine utilisation over all
frames (natural + stress).  usage: perf_rerender.py [reports_dir]"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
R = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, 'build', 'reports')


def main():
    p = json.load(open(os.path.join(R, 'perf.json')))
    L = ['# G4 performance (320x240, scaleFactor 1.1, %d natural frames + %d stress frames, clock %.1f MHz)'
         % (len(next(iter(p['configs'].values()))['rows']) - 6, 6, p['clock_mhz']), '',
         '| NENG | NCOPY | exact | cycles mean (natural) | p95 | max natural | max incl. stress | fps mean | fps worst natural | fps worst incl. stress | LUT4 | EBR | engine util | band-write stall / busy |',
         '|---|---|---|---|---|---|---|---|---|---|---|---|---|---|']
    for key, d in p['configs'].items():
        rows = d['rows']
        cyc = sum(r['cycles'] for r in rows)
        busy = sum(r['eng_busy'] for r in rows)
        d['engine_util'] = busy / (d['NENG'] * cyc)
        L.append('| %d | %d | %s | %.0f | %.0f | %.0f | %.0f | %.1f | %.1f | %.1f | %s | %s | %.2f | %.3f |' % (
            d['NENG'], d['NCOPY'], 'yes' if d['all_exact'] else 'NO', d['cycles_mean'], d['cycles_p95'],
            d['cycles_max'], d['cycles_worst_stress'], d['fps_mean'], d['fps_worst'], d['fps_worst_stress'],
            d['LUT4'], d['EBR'], d['engine_util'], d['stall_frac']))
    c = p['cpu']
    L += ['', 'OpenCV 4.14 detectMultiScale on this container CPU (best of 5 per frame, same frames): '
          '1 thread median %.1f ms (max %.1f), 4 threads median %.1f ms (max %.1f).'
          % (c['threads_1']['median_ms'], c['threads_1']['max_ms'], c['threads_4']['median_ms'], c['threads_4']['max_ms'])]
    json.dump(p, open(os.path.join(R, 'perf.json'), 'w'), indent=1)
    open(os.path.join(R, 'perf.md'), 'w').write('\n'.join(L) + '\n')
    print('\n'.join(L))


if __name__ == '__main__':
    main()
