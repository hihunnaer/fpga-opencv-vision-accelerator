#!/usr/bin/env python3
"""make golden: pre-RTL gates (a)-(d).

(a) parse real Pillow files and assert the marker layout (gray + 4:4:4)
(b) golden SHA-256 == Pillow SHA-256 on every case of the matrix (gray, colour)
(c) random quantization tables through Pillow qtables=
(d) exhaustive reciprocal-quantizer proof
Also writes data/golden/<case>.jpg (used by the RTL runners) and
reports/golden_gate.json.
"""
import hashlib
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, 'golden'))

import numpy as np  # noqa: E402
import jpeg_ref as jr  # noqa: E402
import jpeg420  # noqa: E402
import quant_recip  # noqa: E402
import cases as C  # noqa: E402
import pillow_ref as P  # noqa: E402

EXPECT_GRAY = ['SOI', 'E0:16', 'DB:67:00', 'C0:11', 'C4:31:00', 'C4:181:10', 'DA:8', 'SCAN', 'EOI']
EXPECT_444 = ['SOI', 'E0:16', 'DB:67:00', 'DB:67:01', 'C0:17', 'C4:31:00', 'C4:181:10',
              'C4:31:01', 'C4:181:11', 'DA:12', 'SCAN', 'EOI']


def sha(b):
    return hashlib.sha256(b).hexdigest()


def main():
    t0 = time.time()
    res = {}
    fails = []
    os.makedirs(os.path.join(ROOT, 'data', 'golden'), exist_ok=True)

    # (a) marker layout parsed from real Pillow output
    g = C.make_image('camera', 64, 64, False)
    c = C.make_image('astronaut', 64, 64, True)
    pg = P.pillow_jpeg(g, dict(q=75))
    pc = P.pillow_jpeg(c, dict(q=75))
    lg, lc = P.layout(pg), P.layout(pc)
    sof = [p for m, L, p, _ in P.parse_markers(pc) if m == 'C0'][0]
    comps = [tuple(sof[6 + 3 * i:9 + 3 * i]) for i in range(3)]
    app0 = [p for m, L, p, _ in P.parse_markers(pg) if m == 'E0'][0]
    ok_a = (lg == EXPECT_GRAY and lc == EXPECT_444 and comps == [(1, 0x11, 0), (2, 0x11, 1), (3, 0x11, 1)]
            and app0 == b'JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00')
    # Huffman tables in Pillow output must equal Annex K
    dhts = [p for m, L, p, _ in P.parse_markers(pc) if m == 'C4']
    ok_a &= dhts[0][17:] == bytes(jr.DC_LUMA[1]) and dhts[1][17:] == bytes(jr.AC_LUMA[1])
    ok_a &= dhts[2][17:] == bytes(jr.DC_CHROMA[1]) and dhts[3][17:] == bytes(jr.AC_CHROMA[1])
    res['a_marker_layout'] = dict(gray=lg, color444=lc, sof_components=comps, pass_=bool(ok_a))
    if not ok_a:
        fails.append('a_marker_layout')

    # (b)+(c) every case
    counts = {'gray': 0, 'color': 0, 'rqt': 0}
    rows = []
    for case in C.case_list():
        img = C.make_image(case['content'], case['w'], case['h'], case['color'])
        gold = jpeg420.encode420(img, case['qt']) if case.get('sub') == '420' else jr.encode(img, case['qt'])['jpeg']
        pil = P.pillow_jpeg(img, case)
        match = gold == pil
        if not match:
            k = next((i for i in range(min(len(gold), len(pil))) if gold[i] != pil[i]), min(len(gold), len(pil)))
            fails.append(f"{case['name']}: first diff byte {k} in {P.segment_of(pil, k)}")
        with open(os.path.join(ROOT, 'data', 'golden', case['name'] + '.jpg'), 'wb') as f:
            f.write(gold)
        if match:
            if case['color']:
                counts['color'] += 1
            else:
                counts['gray'] += 1
            if case['q'] is None:
                counts['rqt'] += 1
        rows.append(dict(name=case['name'], golden=sha(gold), pillow=sha(pil), match=match, bytes=len(gold)))
    res['cases'] = rows
    res['b_gray_matches'] = counts['gray']
    res['b_color_matches'] = counts['color']
    res['c_random_qtable_matches'] = counts['rqt']
    res['total_cases'] = len(rows)
    res['mismatches'] = sum(not r['match'] for r in rows)
    if counts['gray'] < 60 or counts['color'] < 20 or counts['rqt'] < 30 or res['mismatches']:
        fails.append('b/c case counts or mismatches')

    # Pillow qtables= natural-order check: table written verbatim in zig-zag order
    nat_ok = 0
    for k in range(50):
        t = C.random_qtable(1000 + k)
        data = P.pillow_jpeg(g, dict(q=None, qt=[t, t]))
        dqt = [p for m, L, p, _ in P.parse_markers(data) if m == 'DB'][0]
        nat_ok += dqt[1:] == bytes(t[z] for z in jr.ZIGZAG)
    res['c_qtables_natural_order_checks'] = f'{nat_ok}/50'
    if nat_ok != 50:
        fails.append('qtables natural order')

    # (d) exhaustive quantizer proof
    proof = quant_recip.exhaustive_proof()
    res['d_quantizer_proof'] = proof
    if proof['mismatches']:
        fails.append('quantizer proof')

    res['fails'] = fails
    res['pass'] = not fails
    res['seconds'] = round(time.time() - t0, 1)
    os.makedirs(os.path.join(ROOT, 'reports'), exist_ok=True)
    with open(os.path.join(ROOT, 'reports', 'golden_gate.json'), 'w') as f:
        json.dump(res, f, indent=1, default=str)
    print(f"golden gate: gray={counts['gray']} color={counts['color']} rqt={counts['rqt']} "
          f"total={len(rows)} mismatches={res['mismatches']} quant_mism={proof['mismatches']} "
          f"layout={'ok' if ok_a else 'FAIL'} natorder={nat_ok}/50  {res['seconds']}s")
    for f_ in fails:
        print('FAIL', f_)
    sys.exit(0 if not fails else 1)


if __name__ == '__main__':
    main()
