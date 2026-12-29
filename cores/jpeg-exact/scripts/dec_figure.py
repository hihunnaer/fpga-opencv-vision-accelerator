#!/usr/bin/env python3
"""docs/img/dec_result.png: frames decoded by the RTL decoder (Verilator, bursty TREADY) next to
their difference from Pillow, plus the v3.0 gate numbers. Needs a finished
`run_dec_cases.py --campaign full` (build/dec_runs) and the reports it writes."""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import numpy as np  # noqa: E402
import matplotlib  # noqa: E402
matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402
import run_dec_cases as RD  # noqa: E402

CASES = [('pil_gray_astronaut_641x479_q50', 'gray, q50'),
         ('enc_c444_astronaut_640x480_q25', '4:4:4, file from the RTL encoder (q25)'),
         ('pil_420_china_641x479_q50', '4:2:0, q50 (fancy upsampling)')]


def frame(case):
    for prof in ('bursty_s1', '100_s1'):
        d = os.path.join(RD.RUN_DIR, case, prof)
        fr = RD.read_frame(d, 0)
        if fr is not None:
            return fr, prof.split('_')[0]
    raise SystemExit(f'no RTL frame for {case}: run scripts/run_dec_cases.py --campaign full first')


def main():
    ds = json.load(open(os.path.join(RD.REPORTS, 'dec_sim_summary.json')))
    dc = json.load(open(os.path.join(RD.REPORTS, 'dec_corrupt.json')))
    pp = json.load(open(os.path.join(RD.REPORTS, 'dec', 'ppa.json')))
    fig, ax = plt.subplots(2, 3, figsize=(15, 7.4), gridspec_kw=dict(height_ratios=[1, 0.42], hspace=0.06))
    for i, (case, label) in enumerate(CASES):
        fr, prof = frame(case)
        ref = RD.case_ref(case)
        if ref.ndim == 2:                       # gray frames are stored as G of an RGB beat
            rtl = fr[..., 1] if fr.ndim == 3 else fr
            ax[0, i].imshow(rtl, cmap='gray', vmin=0, vmax=255)
        else:
            rtl = fr
            ax[0, i].imshow(rtl)
        diff = np.abs(rtl.astype(int) - ref.astype(int))
        diff = diff.max(axis=2) if diff.ndim == 3 else diff
        h, w = diff.shape
        ax[0, i].set_title(f'RTL decode: {label}\n{w}x{h}, TREADY {prof}', fontsize=11)
        ax[1, i].imshow(diff, cmap='magma', vmin=0, vmax=1, aspect='auto')
        ax[1, i].text(0.5, 0.5, f'|RTL - Pillow| map\nmax {diff.max()}, {int((diff > 0).sum())} of {diff.size} pixels differ',
                      color='white', ha='center', va='center', fontsize=12, transform=ax[1, i].transAxes)
        for a in ax[:, i]:
            a.set_xticks([])
            a.set_yticks([])
    g = ', '.join(f"{x['fmax_mhz']:.1f}" for x in pp['gate'])
    fig.suptitle(
        f"jpeg-exact v3.0 decoder: pixels == Pillow 13.0.0 / libjpeg-turbo 3.2.0 on {ds['cases_matched']}/{ds['cases_run']} "
        f"files ({ds['runs_matched']}/{ds['runs']} runs); corrupt {dc['passed']}/{dc['seeds']} seeds, {dc['hangs']} hangs; "
        f"ECP5-85 P&R {g} MHz", fontsize=12)
    fig.subplots_adjust(left=0.01, right=0.99, top=0.88, bottom=0.02, wspace=0.04)
    out = os.path.join(RD.ROOT, 'docs', 'img', 'dec_result.png')
    fig.savefig(out, dpi=90)
    print('wrote', out)


if __name__ == '__main__':
    main()
