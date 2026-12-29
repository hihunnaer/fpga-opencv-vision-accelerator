#!/usr/bin/env python3
"""v3.0 pre-RTL gate: golden decoder (golden/jpeg_dec_ref.py) == Pillow decode, pixel for pixel,
on every decoder case. Also writes data/dec/<case>.jpg and data/dec/<case>.ref.npy (Pillow pixels)
for the RTL runners, and reports/dec_golden_gate.json."""
import io
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, 'golden'))
import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402
import jpeg_dec_ref as D  # noqa: E402
import dec_cases as DC  # noqa: E402

OUT = os.path.join(ROOT, 'data', 'dec')


def case_bytes(c):
    if c['src'] in ('pil', 'craft'):
        return DC.make_file(c)
    return open(os.path.join(ROOT, 'data', 'golden', c['enc_case'] + '.jpg'), 'rb').read()


def main():
    t0 = time.time()
    os.makedirs(OUT, exist_ok=True)
    rows, fails = [], []
    for c in DC.case_list():
        data = case_bytes(c)
        ref = np.asarray(Image.open(io.BytesIO(data)))
        g = D.decode(data)
        ok = g['pixels'].shape == ref.shape and bool((g['pixels'] == ref).all())
        with open(os.path.join(OUT, c['name'] + '.jpg'), 'wb') as f:
            f.write(data)
        np.save(os.path.join(OUT, c['name'] + '.ref.npy'), ref)
        rows.append(dict(name=c['name'], mode=g['mode'], w=g['w'], h=g['h'], match=ok, symbols=g['symbols']))
        if not ok:
            fails.append(c['name'])
    res = dict(cases=len(rows), matches=sum(r['match'] for r in rows), fails=fails,
               pillow_settings='Pillow defaults: libjpeg-turbo JDCT_ISLOW, do_fancy_upsampling TRUE '
                               '(h2v2_fancy when the chroma width > 2, else h2v2 replication)',
               seconds=round(time.time() - t0, 1), rows=rows)
    os.makedirs(os.path.join(ROOT, 'reports'), exist_ok=True)
    json.dump(res, open(os.path.join(ROOT, 'reports', 'dec_golden_gate.json'), 'w'), indent=1)
    by = {}
    for r in rows:
        by.setdefault(r['mode'], [0, 0])
        by[r['mode']][0] += r['match']
        by[r['mode']][1] += 1
    print(f"decoder golden == Pillow: {res['matches']}/{res['cases']} "
          + ' '.join(f'{k} {v[0]}/{v[1]}' for k, v in by.items()) + f"  {res['seconds']}s")
    for f in fails[:10]:
        print('FAIL', f)
    sys.exit(0 if not fails else 1)


if __name__ == '__main__':
    main()
