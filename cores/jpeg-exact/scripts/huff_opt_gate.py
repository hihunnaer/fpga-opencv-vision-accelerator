#!/usr/bin/env python3
"""make opt_golden (v4.0 gates G1 and G2-golden).

G1  golden/jpeg_enc_opt.py == libjpeg-turbo optimize_coding, whole file byte for byte:
    * Pillow 13.0.0 save(..., optimize=True): >= 1000 files over gray / 4:4:4 / 4:2:2 / 4:2:0,
      with and without restart intervals, q 1..100, sizes 1x1 .. 160x120 (mostly not multiples
      of 8 / 16), photo / noise / flat / ramp / checker / block-DC content;
    * OpenCV IMWRITE_JPEG_OPTIMIZE = 1 cross-check: >= 300 files (same modes, RST intervals);
    * plus a smaller set with optimize=False (the 4:2:2 and DRI paths with Annex K tables).
G2  golden/huff_opt.py gen_optimal_table == jpeg_gen_optimal_table() (libjpeg-turbo C, ctypes):
    >= 10,000 frequency distributions (scripts/huff_oracle.py families), counting the cases whose
    unadjusted code lengths pass 16.
Writes reports/opt_golden.{json,md}.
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
from PIL import Image  # noqa: E402
import cv2  # noqa: E402
import cases as C  # noqa: E402
import huff_opt as HO  # noqa: E402
import huff_oracle as O  # noqa: E402
import jpeg_enc_opt as E  # noqa: E402
import jpeg_ref as jr  # noqa: E402

MODES = ['gray', '444', '422', '420']
CONTENTS = ['chelsea', 'astronaut', 'coffee', 'camera', 'noise', 'ramp', 'checker', 'blockdc', 'flat_rand', 'flat0']
SIZES = [(1, 1), (2, 3), (7, 5), (8, 8), (9, 17), (15, 15), (16, 16), (17, 9), (23, 31), (33, 17), (40, 24),
         (47, 33), (64, 48), (71, 53), (97, 61), (113, 87), (127, 95), (160, 120), (159, 119), (3, 120), (160, 2)]
QS = [1, 2, 5, 10, 20, 25, 33, 50, 66, 75, 85, 90, 95, 98, 100]
RIS = [0, 0, 1, 2, 3, 7, 64]
CV_SAMP = {'444': cv2.IMWRITE_JPEG_SAMPLING_FACTOR_444, '422': cv2.IMWRITE_JPEG_SAMPLING_FACTOR_422,
           '420': cv2.IMWRITE_JPEG_SAMPLING_FACTOR_420}


def case_list(n, seed, tool):
    rng = np.random.default_rng(seed)
    out = []
    for i in range(n):
        mode = MODES[i % 4]
        w, h = SIZES[int(rng.integers(len(SIZES)))]
        out.append(dict(i=i, tool=tool, mode=mode, w=w, h=h, q=int(QS[int(rng.integers(len(QS)))]) if i % 5 else int(rng.integers(1, 101)),
                        ri=int(RIS[int(rng.integers(len(RIS)))]), content=CONTENTS[int(rng.integers(len(CONTENTS)))],
                        opt=True))
    return out


def reference(c, img):
    if c['tool'] == 'pillow':
        kw = dict(quality=c['q'], optimize=c['opt'])
        if c['mode'] != 'gray':
            kw['subsampling'] = {'444': 0, '422': 1, '420': 2}[c['mode']]
        if c['ri']:
            kw['restart_marker_blocks'] = c['ri']
        b = io.BytesIO()
        Image.fromarray(img).save(b, 'JPEG', **kw)
        return b.getvalue()
    p = [cv2.IMWRITE_JPEG_QUALITY, c['q'], cv2.IMWRITE_JPEG_OPTIMIZE, int(c['opt']), cv2.IMWRITE_JPEG_RST_INTERVAL, c['ri']]
    src = img
    if c['mode'] != 'gray':
        p += [cv2.IMWRITE_JPEG_SAMPLING_FACTOR, CV_SAMP[c['mode']]]
        src = np.ascontiguousarray(img[..., ::-1])
    ok, buf = cv2.imencode('.jpg', src, p)
    assert ok
    return buf.tobytes()


def run_case(c):
    img = C.make_image(c['content'], c['w'], c['h'], c['mode'] != 'gray', seed=c['i'])
    ref = reference(c, img)
    qt = [jr.quality_table(c['q']), jr.quality_table(c['q'], True)]
    r = E.encode(img, qt, c['mode'], c['opt'], c['ri'])
    got = r['jpeg']
    std = E.encode(img, qt, c['mode'], False, c['ri'])['jpeg'] if c['opt'] else got
    return dict(c, match=got == ref, bytes=len(ref), std_bytes=len(std))


def g2(n, seed):
    rng = np.random.default_rng(seed)
    done = mism = over = skip = 0
    longest = 0
    fam_n = {}
    while done < n:
        fam = O.FAMILIES[(done + skip) % len(O.FAMILIES)]
        f = O.distribution(rng, fam)
        cs = HO.code_sizes(f)
        if max(cs) > 32:                     # libjpeg ERREXITs (JERR_HUFF_CLEN_OVERFLOW)
            skip += 1
            continue
        done += 1
        fam_n[fam] = fam_n.get(fam, 0) + 1
        over += max(cs) > 16
        longest = max(longest, max(cs))
        mism += HO.gen_optimal_table(f) != O.c_gen_optimal_table(f)
    return dict(distributions=done, mismatches=mism, over16=over, longest_unadjusted=longest,
                skipped_over32=skip, families=fam_n)


def main():
    t0 = time.time()
    cases = case_list(1200, 4001, 'pillow') + case_list(400, 4002, 'opencv')
    std = case_list(200, 4003, 'pillow')
    for c in std:
        c['opt'] = False
        c['i'] += 10000
    with Pool(os.cpu_count()) as p:
        rows = p.map(run_case, cases + std, chunksize=8)
    g2r = g2(int(os.environ.get('G2_N', '12000')), 4004)
    res = dict(rows=rows, g2=g2r)
    summ = {}
    for r in rows:
        k = (r['tool'], 'opt' if r['opt'] else 'std')
        s = summ.setdefault(k, dict(files=0, match=0, modes={}, dri=0, bytes=0, std_bytes=0))
        s['files'] += 1
        s['match'] += r['match']
        s['modes'][r['mode']] = s['modes'].get(r['mode'], 0) + 1
        s['dri'] += r['ri'] > 0
        s['bytes'] += r['bytes']
        s['std_bytes'] += r['std_bytes']
    res['summary'] = {f'{a}_{b}': v for (a, b), v in summ.items()}
    po, co = summ[('pillow', 'opt')], summ[('opencv', 'opt')]
    ok = (po['files'] >= 1000 and po['match'] == po['files'] and co['files'] >= 300 and co['match'] == co['files']
          and summ[('pillow', 'std')]['match'] == summ[('pillow', 'std')]['files']
          and g2r['distributions'] >= 10000 and g2r['mismatches'] == 0)
    res['pass_'] = ok
    res['seconds'] = round(time.time() - t0, 1)
    os.makedirs(os.path.join(ROOT, 'reports'), exist_ok=True)
    json.dump(res, open(os.path.join(ROOT, 'reports', 'opt_golden.json'), 'w'), indent=1)
    md = ['# v4.0 golden: optimized Huffman tables (libjpeg optimize_coding)', '',
          '| check | files | byte-exact | modes | with DRI |', '|---|---|---|---|---|']
    for k, s in res['summary'].items():
        md.append(f"| {k} | {s['files']} | {s['match']}/{s['files']} | "
                  + ', '.join(f'{m} {n}' for m, n in sorted(s['modes'].items())) + f" | {s['dri']} |")
    md += ['', f"Optimized vs standard tables over the Pillow optimize set: {po['bytes']} vs {po['std_bytes']} bytes "
           f"({100 * (1 - po['bytes'] / po['std_bytes']):.1f} % smaller).", '',
           f"G2 (golden table generator vs libjpeg-turbo C `jpeg_gen_optimal_table`): {g2r['distributions']} distributions, "
           f"{g2r['mismatches']} mismatches; {g2r['over16']} need the Annex K.2 adjustment (unadjusted length > 16, "
           f"longest {g2r['longest_unadjusted']}); {g2r['skipped_over32']} drawn distributions skipped because libjpeg "
           'rejects lengths > 32. Domain: every table total < 10^9 (huff_opt.py).', '',
           f"Overall: **{'PASS' if ok else 'FAIL'}** ({res['seconds']} s)"]
    open(os.path.join(ROOT, 'reports', 'opt_golden.md'), 'w').write('\n'.join(md) + '\n')
    print('\n'.join(md))
    bad = [r for r in rows if not r['match']][:10]
    for r in bad:
        print('MISMATCH', r)
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
