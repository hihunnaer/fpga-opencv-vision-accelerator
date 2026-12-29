#!/usr/bin/env python3
"""v4.2 result figure -> docs/img/dri_result.png
A: file-size cost of restart intervals (320x240 photo, q75; Pillow restart_marker_blocks; the RTL
   output equals these files byte for byte, reports/dri_sim.md).
B: post-route Fmax per seed for the builds tried in bug log B44, the delivered build read from
   reports/ppa.json; 74.25 MHz target line.
"""
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE]
import matplotlib  # noqa: E402
matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402
import cases as C  # noqa: E402

TXT, TXT2, GRID = '#191919', '#666666', '#e6e6e6'
SER = ['#257de0', '#f47230', '#00b894']          # categorical slots 1-3 (validated default palette)
MUTED = '#9c9c9c'


def size(img, mode, **kw):
    kw = dict(quality=75, **kw)
    if mode != 'gray':
        kw['subsampling'] = 0 if mode == '444' else 2
    b = io.BytesIO()
    Image.fromarray(img).save(b, 'JPEG', **kw)
    return len(b.getvalue())


def main():
    plt.rcParams.update({'font.size': 10, 'text.color': TXT, 'axes.labelcolor': TXT2,
                         'xtick.color': TXT2, 'ytick.color': TXT2, 'axes.edgecolor': GRID})
    fig, (a, b) = plt.subplots(1, 2, figsize=(12, 4.6), dpi=150)
    # ---- A: overhead vs interval
    ris = [1, 2, 4, 8, 16, 32, 64, 128, 256]
    for k, (mode, name) in enumerate([('gray', 'gray'), ('444', '4:4:4'), ('420', '4:2:0')]):
        img = C.make_image('coffee', 320, 240, mode != 'gray', seed=1)
        base = size(img, mode)
        y = [100 * (size(img, mode, restart_marker_blocks=r) / base - 1) for r in ris]
        a.plot(ris, y, color=SER[k], lw=2, marker='o', ms=5, mec='white', mew=1)
        dx, dy, ha = {'gray': (6, 10, 'left'), '444': (-8, -12, 'right'), '420': (6, -12, 'left')}[mode]
        a.annotate(name, (ris[1], y[1]), xytext=(dx, dy), textcoords='offset points', color=TXT, va='center', ha=ha, fontsize=9)
    a.set_xscale('log', base=2)
    a.set_xticks(ris)
    a.set_xticklabels([str(r) for r in ris])
    a.set_xlabel('restart interval (MCUs)')
    a.set_ylabel('file size vs no restart markers (%)')
    a.grid(axis='y', color=GRID, lw=0.8)
    a.set_axisbelow(True)
    for s in ('top', 'right'):
        a.spines[s].set_visible(False)
    a.set_title('A. Cost of RSTn markers (320x240 photo, q75)', loc='left', color=TXT, fontsize=11)
    # ---- B: Fmax per seed per build
    rep = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, 'reports')
    pp = json.load(open(os.path.join(rep, 'ppa.json')))
    gate = sorted([x for x in pp['pnr_runs'] if x.get('gate')], key=lambda x: x['seed'])
    builds = [('v4.1', [74.8, 70.75, 74.88], MUTED),
              ('v4.2\nDRI only', [75.68, 71.15, 74.43], MUTED),
              ('+ miss\n(dev tree)', [72.91, 73.34, 76.83], MUTED),
              ('trial 1\n(reverted)', [66.31, 73.95, 72.02], MUTED),
              ('trial 2\n(reverted)', [67.76, 71.05, 75.52], MUTED),
              ('v4.2 delivered\n(clean room, +B45)', [x['fmax_mhz'] for x in gate], SER[0])]
    for i, (name, f, c) in enumerate(builds):
        xs = i + np.array([-0.15, 0, 0.15])
        b.scatter(xs, f, s=46, color=c, edgecolor='white', linewidth=1.2, zorder=3)
        for x, v in zip(xs, f):
            if c != MUTED:
                b.annotate(f'{v:.1f}', (x, v), xytext=(0, 7), textcoords='offset points', ha='center', fontsize=8, color=TXT)
    b.axhline(74.25, color=TXT2, lw=1, ls='--')
    b.text(0.55, 78.2, 'dashed: 74.25 MHz target (720p60)', ha='left', va='bottom', fontsize=8, color=TXT2)
    b.axhline(50, color=TXT2, lw=1, ls=':')
    b.set_xticks(range(len(builds)))
    b.set_xticklabels([n for n, _, _ in builds], fontsize=8)
    b.set_ylim(48, 80)
    b.text(len(builds) - 0.5, 50.3, '50 MHz gate', ha='right', va='bottom', fontsize=8, color=TXT2)
    b.set_ylabel('post-route Fmax, seeds 1-3 (MHz)')
    b.grid(axis='y', color=GRID, lw=0.8)
    b.set_axisbelow(True)
    for s in ('top', 'right'):
        b.spines[s].set_visible(False)
    b.set_title('B. Encoder Fmax on ECP5-85 per build (bug log B44)', loc='left', color=TXT, fontsize=11)
    ds = json.load(open(os.path.join(rep, 'dri_sim.json')))
    fig.suptitle(f"v4.2 restart intervals: RTL == Pillow restart_marker_blocks on {ds['exact']}/{ds['cases']} frames "
                 f"(baseline + OPTIMIZE), decoder RTL {ds['decoder_exact']}/{ds['decoder_files']}",
                 x=0.01, ha='left', fontsize=12, color=TXT)
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    out = os.path.join(ROOT, 'docs', 'img', 'dri_result.png')
    fig.savefig(out, facecolor='white')
    print('wrote', out)


if __name__ == '__main__':
    main()
