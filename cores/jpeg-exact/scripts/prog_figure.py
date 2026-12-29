#!/usr/bin/env python3
"""v4.1 figure (docs/img/prog_result.png): bytes per progressive scan of a 4:2:0 photo (golden ==
Pillow progressive=True), and the P1 / P2 gate results from reports/prog_golden.json."""
import io
import json
import os
import sys

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, os.path.join(ROOT, 'golden')]
from PIL import Image  # noqa: E402
import cases as C  # noqa: E402
import jpeg_enc_prog as P  # noqa: E402
import jpeg_ref as jr  # noqa: E402

BLUE, TEXT, TEXT2, GRID = '#257de0', '#191919', '#666666', '#e6e6e6'
NAMES = ['Y', 'Cb', 'Cr']


def main():
    img = C.make_image('chelsea', 320, 240, True, seed=1)
    r = P.encode(img, [jr.quality_table(75), jr.quality_table(75, True)], '420')
    b = io.BytesIO()
    Image.fromarray(img).save(b, 'JPEG', quality=75, progressive=True, subsampling=2)
    exact = r['jpeg'] == b.getvalue()
    labels, vals = [], []
    for k, s in enumerate(r['scans']):
        comps = '+'.join(NAMES[c] for c in s['comps'])
        kind = ('DC' if s['Ss'] == 0 else f"AC {s['Ss']}-{s['Se']}") + (' refine' if s['Ah'] else '')
        labels.append(f"{k + 1}. {comps} {kind}, Al {s['Al']}")
        vals.append(s['bytes'])
    pg = json.load(open(os.path.join(ROOT, 'reports', 'prog_golden.json')))
    fig = plt.figure(figsize=(12, 5.2), facecolor='white')
    ax = fig.add_axes([0.2, 0.12, 0.38, 0.74])
    y = list(range(len(vals)))[::-1]
    ax.barh(y, vals, height=0.55, color=BLUE)
    for yi, v in zip(y, vals):
        ax.text(v + max(vals) * 0.01, yi, f'{v} B', va='center', fontsize=9, color=TEXT)
    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=9, color=TEXT)
    ax.set_xlabel('entropy-coded bytes per scan', fontsize=9, color=TEXT2)
    ax.xaxis.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for s in ('top', 'right', 'left'):
        ax.spines[s].set_visible(False)
    ax.spines['bottom'].set_color(GRID)
    ax.tick_params(colors=TEXT2, length=0)
    ax.set_title(f"Progressive 4:2:0 photo 320x240 q75, {len(r['jpeg'])} B, golden == Pillow: {'yes' if exact else 'NO'}",
                 fontsize=10, color=TEXT, loc='left')
    po, co = pg['summary']['pillow'], pg['summary']['opencv']
    st = pg['stress']
    lines = [('v4.1 gates', None),
             ('P1 Pillow / OpenCV progressive, whole file', f"{po['match']}/{po['files']} / {co['match']}/{co['files']} (incl. 4:1:1, 4:4:0, DRI)"),
             ('P2 early EOBRUN / EOBRUN 0x7FFF', f"{sum(s['early'] for s in st)} / {sum(s['forced'] for s in st)} flushes, files exact")]
    ps = os.path.join(ROOT, 'reports', 'prog_sim.json')
    if os.path.exists(ps):
        sim = json.load(open(ps))
        lines.append(('P3 RTL == Pillow, random back-pressure', f"{sim['exact']}/{sim['cases']} frames, stress {sum(s['match'] for s in sim['stress'])}/{len(sim['stress'])}"))
    pp = os.path.join(ROOT, 'reports', 'ppa.json')
    if os.path.exists(pp):
        fx = [g['fmax_mhz'] for g in json.load(open(pp))['pnr_runs'] if g.get('gate')]
        lines.append(('P5 ECP5 P&R (3 seeds)', ' / '.join(f'{f:.1f}' for f in fx) + ' MHz'))
    yy = 0.86
    for k, v in lines:
        if v is None:
            fig.text(0.63, yy, k, fontsize=11, color=TEXT, weight='bold')
            yy -= 0.09
            continue
        fig.text(0.63, yy, k, fontsize=9, color=TEXT2)
        fig.text(0.63, yy - 0.045, v, fontsize=10, color=TEXT)
        yy -= 0.12
    out = os.path.join(ROOT, 'docs', 'img', 'prog_result.png')
    fig.savefig(out, dpi=150)
    print(out)


if __name__ == '__main__':
    main()
