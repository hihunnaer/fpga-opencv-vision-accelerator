"""Run the whole G1 golden-vs-OpenCV suite and write build/reports/g1_summary.{json,md}.

Order matters: g1_raw writes the raw-window cache used by g1_group and g1_e2e.
"""
import json
import os
import platform
import sys
import time

import g1_common as G
from g1_common import cv2, np

import g1_e2e
import g1_grid
import g1_group
import g1_probes
import g1_raw
import g1_resize
from haarexact import dataset as DS


def _md(results, meta):
    L = ['# G1: golden model vs OpenCV oracle', '',
         '- OpenCV %s (cv2.setNumThreads(1)), numpy %s, Python %s' % (meta['opencv'], meta['numpy'], meta['python']),
         '- cascade: haarcascade_frontalface_default.xml sha256 %s' % meta['cascade_sha256'],
         '- dataset: haarexact.dataset (src hash %s), 300 images each at 320x240 and 640x480, + stress frames'
         % meta['dataset_hash'],
         '- total runtime: %.1f s on %d workers' % (meta['runtime_s'], G.WORKERS),
         '- overall: **%s**' % ('PASS (0 mismatches)' if meta['pass'] else 'FAIL'), '',
         '| check | cases | items compared | mismatches | negative controls (must be > 0 where meaningful) | runtime s |',
         '|---|---:|---:|---:|---|---:|']
    for r in results:
        neg = '; '.join('%s: %s' % (k, v) for k, v in r['neg'].items()) or '-'
        L.append('| %s | %d | %d | %d | %s | %.1f |' % (r['check'], r['cases'], r['items'], r['mismatches'], neg,
                                                       r['runtime_s'] or 0))
    L += ['', '## Notes', '']
    for r in results:
        L.append('- **%s**: %s' % (r['check'], r['notes']))
    L.append('')
    return '\n'.join(L)


def main():
    t0 = time.time()
    G.datasets()
    results = []
    for mod in (g1_resize, g1_raw, g1_group, g1_e2e, g1_grid, g1_probes):
        r = mod.run()
        for x in (r if isinstance(r, list) else [r]):
            G.print_result(x)
            results.append(x)
    meta = dict(opencv=cv2.__version__, numpy=np.__version__, python=platform.python_version(),
                cascade_sha256=G.casc().sha256, dataset_hash=DS._src_hash(), runtime_s=round(time.time() - t0, 1),
                checks_runtime_s={r['check']: r['runtime_s'] for r in results})
    meta['pass'] = all(r['mismatches'] == 0 for r in results)
    clean = json.loads(json.dumps(results, default=G._jdefault))
    for r in clean:
        r.pop('bad', None)
        r.pop('nf_pass', None)
    G.save_json('g1_summary.json', dict(meta=meta, checks=clean))
    md = _md(clean, meta)
    with open(os.path.join(G.REPORTS, 'g1_summary.md'), 'w') as f:
        f.write(md)
    print(md)
    return 0 if meta['pass'] else 1


if __name__ == '__main__':
    sys.exit(main())
