#!/usr/bin/env python3
"""make prog_golden (v4.1 gates P1, P2): golden/jpeg_enc_prog.py == libjpeg-turbo progressive.

P1  whole file byte for byte:
    * Pillow 13.0.0 save(..., progressive=True): >= 1000 files, gray / 4:4:4 / 4:2:2 / 4:2:0,
      q 1..100, sizes 1x1 .. 200x150 (mostly not multiples of 8 / 16), with and without DRI;
    * OpenCV IMWRITE_JPEG_PROGRESSIVE = 1: >= 300 files, also 4:1:1 and 4:4:0, with DRI.
P2  stress (whole file, counts of EOBRUN flushes):
    * correction-bit buffer: gray 512x512 ramp, q 98 -> EOBRUN sent early (buffered bits > 937);
    * EOBRUN limit: gray 2048x1024 flat 77, q 75 -> EOBRUN forced at 0x7FFF;
    plus a few larger flat / smooth frames.
Writes reports/prog_golden.{json,md}.
"""
import io
import json
import os
import sys
import time
from multiprocessing import Pool

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, os.path.join(ROOT, 'golden')]
import numpy as np  # noqa: E402
from PIL import Image, ImageFile  # noqa: E402
import cv2  # noqa: E402
import cases as C  # noqa: E402
import jpeg_enc_prog as P  # noqa: E402
import jpeg_ref as jr  # noqa: E402

ImageFile.MAXBLOCK = 1 << 26        # Pillow's progressive / optimize buffer is w*h bytes otherwise
CONTENTS = ['chelsea', 'astronaut', 'coffee', 'camera', 'noise', 'ramp', 'checker', 'blockdc', 'flat_rand', 'flat0']
SIZES = [(1, 1), (2, 3), (7, 5), (8, 8), (9, 17), (15, 15), (16, 16), (17, 9), (23, 31), (33, 17), (40, 24),
         (47, 33), (64, 48), (71, 53), (97, 61), (113, 87), (127, 95), (160, 120), (199, 149), (200, 150), (3, 120), (200, 2)]
QS = [1, 2, 5, 10, 20, 25, 33, 50, 66, 75, 85, 90, 95, 98, 100]
RIS = [0, 0, 1, 2, 3, 7, 64]
CV_SAMP = {'444': cv2.IMWRITE_JPEG_SAMPLING_FACTOR_444, '422': cv2.IMWRITE_JPEG_SAMPLING_FACTOR_422,
           '420': cv2.IMWRITE_JPEG_SAMPLING_FACTOR_420, '411': cv2.IMWRITE_JPEG_SAMPLING_FACTOR_411,
           '440': cv2.IMWRITE_JPEG_SAMPLING_FACTOR_440}


def case_list(n, seed, tool, modes):
    rng = np.random.default_rng(seed)
    out = []
    for i in range(n):
        w, h = SIZES[int(rng.integers(len(SIZES)))]
        out.append(dict(i=i, tool=tool, mode=modes[i % len(modes)], w=w, h=h,
                        q=int(QS[int(rng.integers(len(QS)))]) if i % 5 else int(rng.integers(1, 101)),
                        ri=int(RIS[int(rng.integers(len(RIS)))]) if tool == 'opencv' or i % 3 == 0 else 0,
                        content=CONTENTS[int(rng.integers(len(CONTENTS)))]))
    return out


def reference(c, img):
    if c['tool'] == 'pillow':
        kw = dict(quality=c['q'], progressive=True)
        if c['mode'] != 'gray':
            kw['subsampling'] = {'444': 0, '422': 1, '420': 2}[c['mode']]
        if c['ri']:
            kw['restart_marker_blocks'] = c['ri']
        b = io.BytesIO()
        Image.fromarray(img).save(b, 'JPEG', **kw)
        return b.getvalue()
    p = [cv2.IMWRITE_JPEG_QUALITY, c['q'], cv2.IMWRITE_JPEG_PROGRESSIVE, 1, cv2.IMWRITE_JPEG_RST_INTERVAL, c['ri']]
    src = img
    if c['mode'] != 'gray':
        p += [cv2.IMWRITE_JPEG_SAMPLING_FACTOR, CV_SAMP[c['mode']]]
        src = np.ascontiguousarray(img[..., ::-1])
    return cv2.imencode('.jpg', src, p)[1].tobytes()


def run_case(c):
    img = c.get('img')
    if img is None:
        img = C.make_image(c['content'], c['w'], c['h'], c['mode'] != 'gray', seed=c['i'])
    ref = reference(c, img)
    r = P.encode(img, [jr.quality_table(c['q']), jr.quality_table(c['q'], True)], c['mode'], c['ri'])
    out = {k: v for k, v in c.items() if k != 'img'}
    out.update(match=r['jpeg'] == ref, bytes=len(ref), early=r['early'], forced=r['forced'])
    return out


def stress_cases():
    yy, xx = np.mgrid[0:512, 0:512]
    ramp = np.round(20 + 200 * xx / 512 + 30 * yy / 512).astype(np.uint8)
    yy2, xx2 = np.mgrid[0:768, 0:1024]
    smooth = np.round(128 + 60 * np.sin(xx2 / 97.0) * np.cos(yy2 / 71.0)).astype(np.uint8)
    return [
        dict(i=0, tool='pillow', name='corr bits: ramp 512x512 gray q98', mode='gray', w=512, h=512, q=98, ri=0, content='-', img=ramp),
        dict(i=1, tool='pillow', name='EOBRUN 0x7FFF: flat 77 2048x1024 gray q75', mode='gray', w=2048, h=1024, q=75, ri=0,
             content='-', img=np.full((1024, 2048), 77, np.uint8)),
        dict(i=2, tool='pillow', name='EOBRUN 0x7FFF: flat 4096x512 4:4:4 q75', mode='444', w=4096, h=512, q=75, ri=0,
             content='-', img=np.full((512, 4096, 3), (90, 140, 200), np.uint8)),
        dict(i=3, tool='pillow', name='corr bits: smooth 1024x768 gray q95', mode='gray', w=1024, h=768, q=95, ri=0,
             content='-', img=smooth),
        dict(i=4, tool='opencv', name='EOBRUN 0x7FFF: flat 2048x2048 4:2:0 q75, DRI 64', mode='420', w=2048, h=2048, q=75, ri=64,
             content='-', img=np.full((2048, 2048, 3), (30, 160, 90), np.uint8)),
    ]


def main():
    t0 = time.time()
    cl = case_list(int(os.environ.get('P1_PIL', '1200')), 4501, 'pillow', ['gray', '444', '422', '420'])
    cl += case_list(int(os.environ.get('P1_CV', '400')), 4502, 'opencv', ['gray', '444', '422', '420', '411', '440'])
    with Pool(os.cpu_count()) as p:
        rows = p.map(run_case, cl, chunksize=4)
        stress = p.map(run_case, stress_cases(), chunksize=1)
    summ = {}
    for r in rows:
        s = summ.setdefault(r['tool'], dict(files=0, match=0, modes={}, dri=0, early=0, forced=0))
        s['files'] += 1
        s['match'] += r['match']
        s['modes'][r['mode']] = s['modes'].get(r['mode'], 0) + 1
        s['dri'] += r['ri'] > 0
        s['early'] += r['early']
        s['forced'] += r['forced']
    po, co = summ['pillow'], summ['opencv']
    ok = (po['files'] >= 1000 and po['match'] == po['files'] and co['files'] >= 300 and co['match'] == co['files']
          and all(s['match'] for s in stress) and any(s['early'] for s in stress) and any(s['forced'] for s in stress))
    res = dict(summary=summ, stress=stress, rows=rows, pass_=ok, seconds=round(time.time() - t0, 1))
    json.dump(res, open(os.path.join(ROOT, 'reports', 'prog_golden.json'), 'w'), indent=1)
    md = ['# v4.1 golden: progressive encoder == libjpeg-turbo (P1, P2)', '',
          '| reference | files | byte-exact | modes | with DRI |', '|---|---|---|---|---|']
    for k, s in summ.items():
        md.append(f"| {k} progressive | {s['files']} | {s['match']}/{s['files']} | "
                  + ', '.join(f'{m} {n}' for m, n in sorted(s['modes'].items())) + f" | {s['dri']} |")
    md += ['', '| P2 stress | whole file | early EOBRUN (buffered bits > 937) | forced EOBRUN (0x7FFF) |', '|---|---|---|---|']
    md += [f"| {s['name']} ({s['tool']}) | {'exact' if s['match'] else 'DIFF'} | {s['early']} | {s['forced']} |" for s in stress]
    md += ['', f"Overall: **{'PASS' if ok else 'FAIL'}** ({res['seconds']} s)"]
    open(os.path.join(ROOT, 'reports', 'prog_golden.md'), 'w').write('\n'.join(md) + '\n')
    print('\n'.join(md))
    for r in rows:
        if not r['match']:
            print('MISMATCH', r)
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
