#!/usr/bin/env python3
"""G2 / G3: RTL end-to-end regression against the golden model AND OpenCV.

For every frame: RTL raw windows (Verilator, random AXI back-pressure on input and
output) -> driver (float32 mapping, groupRectangles, clip) compared with
  * golden detect_raw (window list incl. order + statistics counters), and
  * cv2.CascadeClassifier.detectMultiScale(img, 1.1, 0) and detectMultiScale(img).

usage: g2_rtl.py [--quick] [--jobs 4]
writes build/reports/g2_summary.json / .md
"""
import argparse
import multiprocessing
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
sys.path.insert(0, os.path.join(ROOT, 'driver'))
sys.path.insert(0, os.path.join(ROOT, 'sim'))
import run_rtl  # noqa: E402
import haar_driver as HD  # noqa: E402
from haarexact import dataset as DS, cascade as C  # noqa: E402

BIN320 = os.path.join(ROOT, 'build', 'vl_e2c2', 'Vhaar_top')      # G7 gate configuration
BIN_E4C2 = os.path.join(ROOT, 'build', 'vl_e4c2', 'Vhaar_top')
BIN_E4C1 = os.path.join(ROOT, 'build', 'vl_e4c1', 'Vhaar_top')
BIN640 = os.path.join(ROOT, 'build', 'vl_640', 'Vhaar_top')


def ocv_lists(img, sf=1.1, minSize=(0, 0), maxSize=(0, 0), max_stages=25):
    """OpenCV oracle; a stage-limited frame is compared with OpenCV running the truncated
    cascade (first max_stages stages written as a new-format XML)."""
    import cv2
    cv2.setNumThreads(1)
    path = C.default_path()
    if max_stages < 25:
        casc = C.load(path)
        path = os.path.join(ROOT, 'build', 'g1_maxstages', 'g2_cascade_%d_%d.xml' % (max_stages, os.getpid()))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        st, ft = C.truncated(casc, max_stages)
        C.write_xml(path, casc.win_w, casc.win_h, st, ft)
    cc = cv2.CascadeClassifier(path)
    r0 = cc.detectMultiScale(img, sf, 0, 0, minSize, maxSize)
    r3 = cc.detectMultiScale(img, sf, 3, 0, minSize, maxSize)
    f = lambda r: [tuple(int(v) for v in x) for x in r] if len(r) else []
    return f(r0), f(r3)


def one_window_face():
    """A 24x24 frame (exactly one window position) that OpenCV detects as a face."""
    import cv2
    cv2.setNumThreads(1)
    cc = cv2.CascadeClassifier(C.default_path())
    f = DS.astronaut_face()
    for s in range(24, 64, 2):
        t = cv2.resize(f, (s, int(round(s * f.shape[0] / f.shape[1]))), interpolation=cv2.INTER_AREA)
        for y in range(0, t.shape[0] - 23, 2):
            for x in range(0, t.shape[1] - 23, 2):
                c = np.ascontiguousarray(t[y:y + 24, x:x + 24])
                if len(cc.detectMultiScale(c, 1.1, 0)) == 1:
                    return c
    raise RuntimeError('no detectable 24x24 crop found')


def run_job(job):
    name, binary, frames, seed, inp, outp = job[:6]
    stream = len(job) > 6 and job[6]
    wd = os.path.join(ROOT, 'build', 'simrun', name)
    t = time.time()
    out = run_rtl.run_frames(binary, frames, wd, seed, inp, outp, max_cycles=2_000_000_000, stream=stream)
    rows = []
    for fr, r in zip(frames, out['results']):
        cfg = r['cfg']
        row = dict(name=r['name'], w=r['w'], h=r['h'], match_golden=bool(r['match']),
                   stats_match=bool(r.get('stats_match')), stats=r['stats'])
        if r['rtl_raw'] is not None:
            o0, o3 = ocv_lists(fr['img'], fr.get('sf', 1.1), fr.get('minSize', (0, 0)), fr.get('maxSize', (0, 0)),
                               fr.get('max_stages', 25))
            raw_d = HD.raw_detections(r['rtl_raw'], cfg)
            fin_d = HD.detections(r['rtl_raw'], cfg)
            row.update(n_raw=len(raw_d), n_final=len(fin_d), match_ocv_raw=(raw_d == o0), match_ocv_final=(fin_d == o3))
        else:
            row.update(n_raw=None, n_final=None, match_ocv_raw=False, match_ocv_final=False)
        rows.append(row)
    return dict(job=name, seed=seed, inp=inp, outp=outp, proto_ok=out['proto_ok'], rc=out['returncode'],
                total_cycles=out['total_cycles'], wall=time.time() - t, rows=rows, stderr=out['stderr'])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--quick', action='store_true')
    ap.add_argument('--jobs', type=int, default=4)
    ap.add_argument('--no640', action='store_true')
    a = ap.parse_args()
    ds320 = DS.get_dataset(320, 240)
    rng = np.random.default_rng(2026)
    # pick a representative set: photos, flats, noise, low-contrast, scenes
    idx = list(range(0, 24)) + list(range(24, 41)) + list(range(41, 53)) + list(rng.choice(np.arange(53, 300), 40, replace=False))
    sel = [ds320[i] for i in idx]                     # 117 frames
    if a.quick:
        sel = sel[::10]
    seeds = [(11, 100, 100), (12, 60, 40), (13, 30, 70), (14, 85, 15), (15, 50, 50)]
    jobs = []
    per = (len(sel) + len(seeds) - 1) // len(seeds)
    for k, (sd, ip, op) in enumerate(seeds):
        fr = [dict(name=n, img=im) for (n, im) in sel[k * per:(k + 1) * per]]
        jobs.append(('g2_s%d' % sd, BIN320, fr, sd, ip, op))
    # G3 stress patterns (incl. tiny frames, many faces, checkerboards) at 320x240
    st = DS.stress_patterns(320, 240)
    stress = [dict(name=n, img=im) for (n, im) in st]
    jobs.append(('g3_stress_a', BIN320, stress, 21, 40, 30))
    jobs.append(('g3_stress_b', BIN320, stress, 22, 90, 5))     # output nearly always stalled
    # scale-factor / min-max / stage-limit variants
    var = []
    for (n, im) in sel[:6]:
        var.append(dict(name=n + '_sf1.25', img=im, sf=1.25))
        var.append(dict(name=n + '_min40', img=im, minSize=(40, 40), maxSize=(150, 150)))
        var.append(dict(name=n + '_sf2', img=im, sf=2.0))
    jobs.append(('g2_variants', BIN320, var, 31, 70, 70))
    # back-to-back stream with reconfiguration between frames (size, scaleFactor, min/max,
    # stage limit, tiny frames, a one-window frame that produces a detection)
    import cv2
    tiny_hit = one_window_face()
    strm = []
    for k, (n, im) in enumerate(sel[:12]):
        strm.append(dict(name=n, img=im))
        if k % 3 == 0:
            strm.append(dict(name=n + '_160', img=cv2.resize(im, (160, 120), interpolation=cv2.INTER_AREA)))
        if k % 4 == 1:
            strm.append(dict(name=n + '_sf1.3_ms5', img=im, sf=1.3, max_stages=5))
        if k % 5 == 2:
            strm.append(dict(name=n + '_min', img=im, minSize=(50, 50), maxSize=(200, 200)))
    strm.append(dict(name='one_window_face_24x24', img=tiny_hit))
    strm += [dict(name=n, img=im) for (n, im) in st if n.startswith('tiny')][:6]
    strm.append(dict(name=sel[3][0] + '_again', img=sel[3][1]))
    if not a.quick:
        jobs.append(('g2_stream_e2c2', BIN320, strm, 51, 75, 60, True))
        jobs.append(('g2_stream_e4c2', BIN_E4C2, strm, 52, 95, 30, True))
        jobs.append(('g2_e4c1', BIN_E4C1, [dict(name=n, img=im) for (n, im) in sel[::4]] + stress[:10], 53, 60, 60))
        jobs.append(('g2_e4c2', BIN_E4C2, [dict(name=n, img=im) for (n, im) in sel[1::4]] + stress[10:20], 54, 60, 60))
    if not a.no640 and os.path.exists(BIN640) and not a.quick:
        ds640 = DS.get_dataset(640, 480)
        sel640 = [ds640[i] for i in [0, 3, 7, 25, 45, 60, 100, 150, 200, 250]]
        jobs.append(('g2_640', BIN640, [dict(name=n, img=im, coef_depth=16384) for (n, im) in sel640], 41, 60, 60))
    t0 = time.time()
    with ProcessPoolExecutor(a.jobs, mp_context=multiprocessing.get_context('spawn')) as ex:
        res = list(ex.map(run_job, jobs))
    summ = dict(jobs=[], total_frames=0, golden_mismatch=0, stats_mismatch=0, ocv_raw_mismatch=0,
                ocv_final_mismatch=0, proto_fail=0, wall=time.time() - t0)
    for r in res:
        bad = [x['name'] for x in r['rows'] if not (x['match_golden'] and x['match_ocv_raw'] and x['match_ocv_final'])]
        summ['jobs'].append(dict(job=r['job'], seed=r['seed'], in_valid_pct=r['inp'], out_ready_pct=r['outp'],
                                 frames=len(r['rows']), proto_ok=r['proto_ok'], rc=r['rc'],
                                 cycles=r['total_cycles'], wall=round(r['wall'], 1), failing=bad,
                                 stats_mismatch=[x['name'] for x in r['rows'] if not x['stats_match']]))
        summ['total_frames'] += len(r['rows'])
        summ['golden_mismatch'] += sum(not x['match_golden'] for x in r['rows'])
        summ['stats_mismatch'] += sum(not x['stats_match'] for x in r['rows'])
        summ['ocv_raw_mismatch'] += sum(not x['match_ocv_raw'] for x in r['rows'])
        summ['ocv_final_mismatch'] += sum(not x['match_ocv_final'] for x in r['rows'])
        summ['proto_fail'] += (not r['proto_ok'])
    summ['raw_windows'] = sum(x['n_raw'] or 0 for r in res for x in r['rows'])
    summ['final_boxes'] = sum(x['n_final'] or 0 for r in res for x in r['rows'])
    os.makedirs(os.path.join(ROOT, 'build', 'reports'), exist_ok=True)
    tag = 'g2_quick' if a.quick else 'g2'
    json.dump(dict(summary=summ, detail=res), open(os.path.join(ROOT, 'build', 'reports', tag + '_detail.json'), 'w'),
              default=lambda o: o.tolist() if hasattr(o, 'tolist') else str(o))
    json.dump(summ, open(os.path.join(ROOT, 'build', 'reports', tag + '_summary.json'), 'w'), indent=1)
    L = ['# G2/G3 RTL end-to-end', '',
         'frames %d, raw windows %d, final boxes %d, wall %.0f s' % (summ['total_frames'], summ['raw_windows'], summ['final_boxes'], summ['wall']),
         '', '| job | seed | in valid %% | out ready %% | frames | golden+OpenCV mismatches | stats mismatches | AXIS protocol |',
         '|---|---|---|---|---|---|---|---|']
    for j in summ['jobs']:
        L.append('| %s | %d | %d | %d | %d | %d | %d | %s |' % (j['job'], j['seed'], j['in_valid_pct'], j['out_ready_pct'],
                                                         j['frames'], len(j['failing']), len(j['stats_mismatch']),
                                                         'ok' if j['proto_ok'] else 'FAIL'))
    L.append('')
    L.append('totals: golden mismatch %d, OpenCV raw mismatch %d, OpenCV final mismatch %d, stats mismatch %d, protocol failures %d'
             % (summ['golden_mismatch'], summ['ocv_raw_mismatch'], summ['ocv_final_mismatch'], summ['stats_mismatch'], summ['proto_fail']))
    open(os.path.join(ROOT, 'build', 'reports', tag + '_summary.md'), 'w').write('\n'.join(L) + '\n')
    print('\n'.join(L))
    ok = summ['golden_mismatch'] == 0 and summ['ocv_raw_mismatch'] == 0 and summ['ocv_final_mismatch'] == 0 \
        and summ['stats_mismatch'] == 0 and summ['proto_fail'] == 0
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
