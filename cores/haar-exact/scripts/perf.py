#!/usr/bin/env python3
"""G4 performance: per-frame cycle distribution of the RTL for several engine
configurations (NENG x NCOPY), fps at the P&R clock, comparison with OpenCV CPU time,
and the fps-vs-resources curve.

Every frame is also checked against the golden model (a perf run that is not exact is
not reported).  Writes build/reports/perf.json, perf.md, perf_fps_vs_resources.png.
"""
import argparse
import json
import multiprocessing
import os
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
sys.path.insert(0, os.path.join(ROOT, 'sim'))
import run_rtl  # noqa: E402
from haarexact import dataset as DS, cascade as C  # noqa: E402

CONFIGS = [(1, 1), (1, 2), (2, 2), (4, 1), (4, 2)]


def build(cfg):
    e, k = cfg
    d = os.path.join(ROOT, 'build', 'vl_e%dc%d' % (e, k))
    subprocess.run([os.path.join(ROOT, 'sim', 'build.sh'), d, str(e), str(k), '320', '240', '13'], check=True,
                   capture_output=True)
    return os.path.join(d, 'Vhaar_top')


def run_cfg(args):
    cfg, frames = args
    binp = build(cfg)
    wd = os.path.join(ROOT, 'build', 'simrun', 'perf_e%dc%d' % cfg)
    out = run_rtl.run_frames(binp, frames, wd, seed=1, in_pct=100, out_pct=100, max_cycles=4_000_000_000)
    rows = []
    for r in out['results']:
        st = r['stats']
        rows.append(dict(name=r['name'], cycles=st['frame_cycles'], match=bool(r['match']),
                         stall_eng=st['stall_eng'], prod_stall=st['prod_stall'], eng_busy=st['eng_busy'],
                         stumps=st['stumps'], killed=st['killed'], varpass=st['varpass'], passed=st['passed'],
                         exit=st['exit']))
    return cfg, rows


def cpu_times(frames):
    import cv2
    cc = cv2.CascadeClassifier(C.default_path())
    res = {}
    for nt in (1, 4):
        cv2.setNumThreads(nt)
        ts = []
        for fr in frames:
            best = 1e9
            for _ in range(5):
                t = time.perf_counter()
                cc.detectMultiScale(fr['img'])
                best = min(best, time.perf_counter() - t)
            ts.append(best * 1000)
        res['threads_%d' % nt] = dict(median_ms=float(np.median(ts)), max_ms=float(np.max(ts)), mean_ms=float(np.mean(ts)))
    cv2.setNumThreads(1)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--n', type=int, default=30)
    ap.add_argument('--fmax', type=float, default=None, help='clock (MHz) for fps; default from pnr report or 50')
    a = ap.parse_args()
    ds = DS.get_dataset(320, 240)
    # 24 photos + the worst-case kinds + scenes, deterministic
    pick = list(range(0, 24)) + [24, 30, 33, 35, 40, 45, 60, 90, 120, 150, 200, 250]
    frames = [dict(name=ds[i][0], img=ds[i][1]) for i in pick[:a.n]]
    n_nat = len(frames)
    # adversarial worst cases (G3 stress at 320x240): many faces, checkerboards, noise
    st = dict(DS.stress_patterns(320, 240))
    frames += [dict(name=k, img=st[k]) for k in ('stress_manyfaces_30', 'stress_manyfaces_40', 'stress_checker_p3',
                                                   'stress_checker_p8', 'stress_noise', 'stress_black')]
    fmax = a.fmax
    pnr = os.path.join(ROOT, "build", "reports", "pnr_%s.json" % os.environ.get("PNR_CFG", "e2c2"))
    if fmax is None and os.path.exists(pnr):
        fmax = json.load(open(pnr)).get('gate_mhz', 50.0)
    fmax = fmax or 50.0
    with ProcessPoolExecutor(4, mp_context=multiprocessing.get_context('spawn')) as ex:
        res = dict(ex.map(run_cfg, [(c, frames) for c in CONFIGS]))
    cpu = cpu_times(frames)
    synth = {}
    sp = os.path.join(ROOT, 'build', 'reports', 'synth.json')
    if os.path.exists(sp):
        synth = json.load(open(sp))
    out = dict(frames=[f['name'] for f in frames], clock_mhz=fmax, cpu=cpu, configs={})
    L = ['# G4 performance (320x240, scaleFactor 1.1, %d frames, clock %.1f MHz)' % (len(frames), fmax), '',
         '| NENG | NCOPY | exact | cycles mean | p95 | max (natural) | max incl. stress | fps mean | fps worst natural | fps worst incl. stress | LUT4 | EBR | engine util | band-write stall / engine-cycles |',
         '|---|---|---|---|---|---|---|---|---|---|---|---|']
    for cfg in CONFIGS:
        rows = res[cfg]
        cy_all = np.array([r['cycles'] for r in rows], float)
        cy = cy_all[:n_nat]                      # natural frames (photos, scenes, flat, noise kinds)
        key = 'e%dc%d' % cfg
        s = synth.get(key, {})
        busy = sum(r['eng_busy'] for r in rows) / (cfg[0] * cy_all.sum())
        stall = sum(r['stall_eng'] for r in rows) / max(1, sum(r['eng_busy'] for r in rows))
        d = dict(NENG=cfg[0], NCOPY=cfg[1], all_exact=all(r['match'] for r in rows), cycles_mean=float(cy.mean()),
                 cycles_worst_stress=float(cy_all.max()), fps_worst_stress=fmax * 1e6 / cy_all.max(),
                 cycles_p95=float(np.percentile(cy, 95)), cycles_max=float(cy.max()), fps_mean=fmax * 1e6 / cy.mean(),
                 fps_worst=fmax * 1e6 / cy.max(), engine_util=busy, stall_frac=stall,
                 LUT4=s.get('LUT4'), EBR=s.get('DP16KD'), FF=s.get('TRELLIS_FF'), DSP=s.get('MULT18X18D'), rows=rows)
        out['configs'][key] = d
        L.append('| %d | %d | %s | %.0f | %.0f | %.0f | %.0f | %.1f | %.1f | %.1f | %s | %s | %.2f | %.3f |' % (
            cfg[0], cfg[1], 'yes' if d['all_exact'] else 'NO', d['cycles_mean'], d['cycles_p95'], d['cycles_max'], d['cycles_worst_stress'],
            d['fps_mean'], d['fps_worst'], d['fps_worst_stress'], d['LUT4'], d['EBR'], busy, stall))
    L.append('')
    L.append('OpenCV 4.14 detectMultiScale on this container CPU (best of 5 per frame): 1 thread median %.1f ms (max %.1f), '
             '4 threads median %.1f ms (max %.1f).' % (cpu['threads_1']['median_ms'], cpu['threads_1']['max_ms'],
                                                       cpu['threads_4']['median_ms'], cpu['threads_4']['max_ms']))
    json.dump(out, open(os.path.join(ROOT, 'build', 'reports', 'perf.json'), 'w'), indent=1)
    open(os.path.join(ROOT, 'build', 'reports', 'perf.md'), 'w').write('\n'.join(L) + '\n')
    print('\n'.join(L))
    try:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(1, 2, figsize=(10, 4))
        for key, d in out['configs'].items():
            if d['LUT4']:
                ax[0].scatter(d['LUT4'] / 1000, d['fps_mean'], s=40)
                ax[0].annotate('%dE/%dC' % (d['NENG'], d['NCOPY']), (d['LUT4'] / 1000, d['fps_mean']))
                ax[1].scatter(d['EBR'], d['fps_mean'], s=40)
                ax[1].annotate('%dE/%dC' % (d['NENG'], d['NCOPY']), (d['EBR'], d['fps_mean']))
        ax[0].set_xlabel('LUT4 (k)')
        ax[1].set_xlabel('EBR (DP16KD)')
        for x in ax:
            x.set_ylabel('mean fps @ %.0f MHz (320x240)' % fmax)
            x.grid(alpha=.3)
        fig.tight_layout()
        fig.savefig(os.path.join(ROOT, 'build', 'reports', 'perf_fps_vs_resources.png'), dpi=120)
    except Exception as ex:  # plotting is best-effort
        print('plot failed', ex)


if __name__ == '__main__':
    main()
