#!/usr/bin/env python3
"""STRETCH gate: golden 4:2:0 model == Pillow default RGB save (subsampling 4:2:0), SHA-256.
Writes reports/golden420.json. Golden only; there is no 4:2:0 RTL yet."""
import hashlib, io, json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(ROOT, 'golden'))
import numpy as np  # noqa
from PIL import Image  # noqa
import cases as C, jpeg_ref as jr, jpeg420  # noqa

def pillow_default(img, q=None, qt=None):
    b = io.BytesIO()
    kw = dict(optimize=False, progressive=False)
    if qt: kw['qtables'] = qt
    else: kw['quality'] = q
    Image.fromarray(img).save(b, 'JPEG', **kw)      # default subsampling for RGB = 4:2:0
    return b.getvalue()

rows, ok = [], 0
sizes = [(1, 1), (2, 2), (7, 5), (8, 8), (9, 1), (15, 17), (16, 16), (17, 23), (31, 33), (33, 9),
         (64, 64), (101, 77), (250, 3), (3, 250), (512, 512), (640, 427)]
conts = ['astronaut', 'coffee', 'chelsea', 'rocket', 'china', 'flower', 'noise', 'ramp', 'checker']
rng = np.random.default_rng(420)
sizes += [(int(rng.integers(1, 200)), int(rng.integers(1, 200))) for _ in range(30)]
for i, (w, h) in enumerate(sizes):
    for j, q in enumerate([1, 30, 75, 95, 100] if i < 16 else [int(rng.integers(1, 101))]):
        content = conts[(i + j) % len(conts)]
        img = C.make_image(content, w, h, True)
        if (i + j) % 4 == 3:
            qt = [C.random_qtable(500 + i * 5 + j), C.random_qtable(900 + i * 5 + j)]
            ref, tag = pillow_default(img, qt=qt), 'rq'
        else:
            qt = [jr.quality_table(q), jr.quality_table(q, True)]
            ref, tag = pillow_default(img, q=q), f'q{q}'
        g = jpeg420.encode420(img, qt)
        m = g == ref
        ok += m
        rows.append(dict(case=f'c420_{content}_{w}x{h}_{tag}', golden=hashlib.sha256(g).hexdigest(),
                         pillow=hashlib.sha256(ref).hexdigest(), match=bool(m)))
        if not m:
            k = next((t for t in range(min(len(g), len(ref))) if g[t] != ref[t]), None)
            print('MISMATCH', rows[-1]['case'], 'first diff', k, len(g), len(ref))
os.makedirs(os.path.join(ROOT, 'reports'), exist_ok=True)
json.dump(dict(cases=len(rows), matches=ok, rows=rows), open(os.path.join(ROOT, 'reports', 'golden420.json'), 'w'), indent=1)
print(f'golden 4:2:0 == Pillow default save: {ok}/{len(rows)}')
sys.exit(0 if ok == len(rows) else 1)
