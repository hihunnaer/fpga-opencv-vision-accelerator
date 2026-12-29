#!/usr/bin/env python3
"""v4.0 result figure (docs/img/opt_result.png): file-size gain of optimized Huffman tables on
the G4 frames (q 75), and the v4.0 gate results. Reads reports/opt_{perf,golden,tgen,sim}.json
and reports/ppa.json."""
import json
import os

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
R = os.path.join(ROOT, 'reports')
BLUE, TEXT, TEXT2, GRID = '#257de0', '#191919', '#666666', '#e6e6e6'


def load(n):
    return json.load(open(os.path.join(R, n)))


def main():
    perf = load('opt_perf.json')['rows']
    rows = [r for r in perf if r['q'] == 75]
    rows.sort(key=lambda r: r['size_pct'])
    labels = [f"{r['content']} {r['w']}x{r['h']} {r['mode']}" for r in rows]
    vals = [r['size_pct'] for r in rows]
    og, ot, osim = load('opt_golden.json'), load('opt_tgen.json'), load('opt_sim.json')
    ppa = load('ppa.json')
    fig = plt.figure(figsize=(12, 5.2), facecolor='white')
    ax = fig.add_axes([0.2, 0.12, 0.38, 0.74])
    y = range(len(rows))
    ax.barh(y, vals, height=0.55, color=BLUE)
    for i, v in enumerate(vals):
        ax.text(v + 0.2, i, f'{v:.1f} %', va='center', fontsize=9, color=TEXT)
    ax.set_yticks(list(y))
    ax.set_yticklabels(labels, fontsize=9, color=TEXT)
    ax.set_xlabel('file size reduction vs standard tables (%)', fontsize=9, color=TEXT2)
    ax.xaxis.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for s in ('top', 'right', 'left'):
        ax.spines[s].set_visible(False)
    ax.spines['bottom'].set_color(GRID)
    ax.tick_params(colors=TEXT2, length=0)
    ax.set_title('Optimized Huffman tables, q 75, RTL output == Pillow optimize=True',
                 fontsize=10, color=TEXT, loc='left')
    sm = og['summary']
    fx = [g['fmax_mhz'] for g in ppa['pnr_runs'] if g.get('gate')]
    gen = [r['opt_gen_cycles'] for r in perf]
    ratio = [r['ratio'] for r in perf if r['content'] != 'noise']
    lines = [
        ('v4.0 gates', None),
        ('G1 golden == libjpeg optimize_coding', f"Pillow {sm['pillow_opt']['match']}/{sm['pillow_opt']['files']}, OpenCV {sm['opencv_opt']['match']}/{sm['opencv_opt']['files']}"),
        ('G2 table generator == C (ctypes)', f"golden {og['g2']['mismatches']} / RTL {ot['mismatches']} mismatches in {ot['distributions']}"),
        ('G3 RTL == Pillow, random back-pressure', f"{osim['opt_exact']}/{osim['cases']} files, decoder {osim['decoder_exact']}/{osim['decoder_files']}"),
        ('G4 two-pass time, table generation', f"x{min(ratio)}..x{max(ratio)}, {min(gen)}..{max(gen)} clk"),
        ('G5 ECP5 P&R (3 seeds)', ' / '.join(f'{f:.1f}' for f in fx) + ' MHz' if fx else 'n/a'),
    ]
    yy = 0.86
    for k, v in lines:
        if v is None:
            fig.text(0.63, yy, k, fontsize=11, color=TEXT, weight='bold')
            yy -= 0.09
            continue
        fig.text(0.63, yy, k, fontsize=9, color=TEXT2)
        fig.text(0.63, yy - 0.045, v, fontsize=10, color=TEXT)
        yy -= 0.12
    out = os.path.join(ROOT, 'docs', 'img', 'opt_result.png')
    fig.savefig(out, dpi=150)
    print(out)


if __name__ == '__main__':
    main()
