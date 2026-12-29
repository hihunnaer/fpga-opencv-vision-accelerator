#!/usr/bin/env python3
"""v2.1: what do slices cost?  Golden encoder, CAVLC and CABAC (same decisions per slice layout).

Intra: 4 photos 320x240 (15 MB rows), all-intra (I4 on).  P: the 4 QCIF sequences of rd_cabac.py
(9 MB rows), IDR + 11 P.  QP 28.  Slice heights 15/9 (one slice), 5, 3, 2, 1 MB rows.  Each slice
costs a slice header (+ NAL header, start code, CABAC: re-initialised contexts) and makes the row above
unavailable for prediction / context selection, so both rate and PSNR change.
Output: reports/slice_cost.{md,json,png}.
"""
import json
import multiprocessing as mp
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
sys.path.insert(0, os.path.join(ROOT, 'tb', 'verilator'))
import pframe as pf                         # noqa: E402
import testimages as ti                     # noqa: E402
from rd_cabac import SEQS, seq_frames       # noqa: E402
from rd_compare import psnr                 # noqa: E402

QP = 28
SLR = [0, 5, 3, 2, 1]
IMAGES = ['camera', 'astronaut', 'coffee', 'rocket']


def run(task):
    kind, name, slr = task
    if kind == 'I':
        _, Y, U, V = ti.get_test_image(name, 320, 240)
        frames, gop = [(Y, U, V)], 1
    else:
        s = [x for x in SEQS if x[0] == name][0]
        frames, gop = seq_frames(*s), 12
    lists = [tuple(np.asarray(p).tolist() for p in f) for f in frames]
    rs = pf.encode_gop(lists, QP, gop=gop, cabac=True, i4=True, slice_rows=slr)
    sel = rs if kind == 'I' else rs[1:]                  # P: the P pictures only
    cab = sum(len(r.bytes) for r in sel)
    cav = sum(len(r.bytes_cavlc) for r in sel)
    if kind == 'I':                                     # without SPS / PPS
        hdr = len(rs[0].bytes) - len(rs[0].bytes.split(b'\x00\x00\x00\x01\x65', 1)[1]) - 5
        cab -= hdr
        hdr2 = len(rs[0].bytes_cavlc) - len(rs[0].bytes_cavlc.split(b'\x00\x00\x00\x01\x65', 1)[1]) - 5
        cav -= hdr2
    ps = float(np.mean([psnr(f, (np.asarray(r.Y), np.asarray(r.Cb), np.asarray(r.Cr)))[0]
                        for f, r in zip(frames[1:] if kind == 'P' else frames, sel)]))
    return kind, name, slr, cav, cab, ps


def main():
    tasks = [('I', n, s) for n in IMAGES for s in SLR] + [('P', x[0], s) for x in SEQS for s in SLR]
    with mp.Pool(3) as p:
        res = p.map(run, tasks)
    agg = {}
    for kind, name, slr, cav, cab, ps in res:
        a = agg.setdefault((kind, slr), [0, 0, 0.0, 0])
        a[0] += cav; a[1] += cab; a[2] += ps; a[3] += 1
    rows = {'I': 15, 'P': 9}
    out = {}
    L = ['# v2.1: cost of slices (golden, QP %d)' % QP, '',
         'Intra: %d photos 320x240 (15 MB rows), all-intra.  P: %d QCIF sequences (9 MB rows), the 11 P pictures '
         'of IDR + 11 P.  Bytes = slice NAL units; change vs one slice per picture.' % (len(IMAGES), len(SEQS)), '',
         '| pictures | MB rows / slice | slices | CAVLC bytes | vs 1 slice | CABAC bytes | vs 1 slice | PSNR-Y dB |',
         '|---|---|---|---|---|---|---|---|']
    for kind in ('I', 'P'):
        b0 = agg[(kind, 0)]
        for slr in SLR:
            a = agg[(kind, slr)]
            ns = 1 if slr == 0 else -(-rows[kind] // slr)
            dv, db = 100.0 * (a[0] / b0[0] - 1), 100.0 * (a[1] / b0[1] - 1)
            out.setdefault(kind, []).append(dict(slr=slr, slices=ns, cavlc=a[0], cabac=a[1], d_cavlc=dv, d_cabac=db,
                                                 psnr=a[2] / a[3]))
            L.append(f"| {kind} | {slr or rows[kind]} | {ns} | {a[0]} | {dv:+.1f} % | {a[1]} | {db:+.1f} % | {a[2] / a[3]:.2f} |")
    open(os.path.join(ROOT, 'reports', 'slice_cost.md'), 'w').write('\n'.join(L) + '\n')
    json.dump(out, open(os.path.join(ROOT, 'reports', 'slice_cost.json'), 'w'), indent=1)
    plot(out)
    print('\n'.join(L))


def plot(out):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    blue, orange = '#257de0', '#f47230'
    ink, ink2, grid = '#191919', '#666666', '#e5e5e5'
    fig, axes = plt.subplots(1, 2, figsize=(11, 4.2), dpi=150, sharey=True)
    titles = {'I': 'All-intra, 320x240 (15 MB rows)', 'P': 'P pictures, QCIF (9 MB rows)'}
    for ax, kind in zip(axes, ('I', 'P')):
        d = sorted(out[kind], key=lambda r: r['slices'])
        x = [r['slices'] for r in d]
        for key, col, name, dy in (('d_cavlc', blue, 'CAVLC', -8), ('d_cabac', orange, 'CABAC', 8)):
            y = [r[key] for r in d]
            ax.plot(x, y, color=col, lw=2, marker='o', ms=6, mec='white', mew=1.5, label=name)
            ax.annotate(f'{name} {y[-1]:+.1f} %', (x[-1], y[-1]), xytext=(6, dy), textcoords='offset points',
                        va='center', fontsize=9, color=ink)
        ax.set_title(titles[kind], fontsize=11, color=ink, loc='left')
        ax.set_xlabel('slices per picture', color=ink2, fontsize=9)
        ax.set_xticks(x)
        ax.set_xlim(0.5, x[-1] * 1.35)
        ax.grid(axis='y', color=grid, lw=0.8)
        ax.set_axisbelow(True)
        for s in ('top', 'right'):
            ax.spines[s].set_visible(False)
        for s in ('left', 'bottom'):
            ax.spines[s].set_color('#bbbbbb')
        ax.tick_params(colors=ink2, labelsize=9)
    axes[0].set_ylabel('bytes vs one slice per picture (%)', color=ink2, fontsize=9)
    axes[0].legend(frameon=False, fontsize=9, loc='upper left')
    fig.suptitle('v2.1 multi-slice: rate cost of slicing (golden, QP %d; RTL bytes identical)' % QP,
                 fontsize=12, color=ink, x=0.01, ha='left')
    fig.tight_layout()
    fig.savefig(os.path.join(ROOT, 'reports', 'slice_cost.png'), facecolor='white')


if __name__ == '__main__':
    if '--plot-only' in sys.argv:
        plot(json.load(open(os.path.join(ROOT, 'reports', 'slice_cost.json'))))
    else:
        main()
