#!/usr/bin/env python3
"""P pictures (Stretch 6, golden): rate-distortion of IDR + P (GOP 12, integer ME +-8) vs all-intra
(this encoder's I16 mode) on two CIF-ish moving sequences.  Writes reports/p_report.{md,json,png}."""
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
sys.path.insert(0, os.path.join(ROOT, 'tb', 'verilator'))
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
import h264_golden as g  # noqa: E402
import pframe as pf  # noqa: E402
from oracle import ffmpeg_decode, first_mismatch  # noqa: E402
from run_system import natural, rgb_to_ycc, to422, make_frame  # noqa: E402
from rd_compare import bd_rate, bd_psnr  # noqa: E402

W, H, N = 176, 144, 12
QPS = [22, 26, 30, 34, 38]


def sequence(name):
    out = []
    for t in range(N):
        if name == 'pan':
            img = natural('astronaut')
            ox, oy = 120 + 3 * t, 80 + 1 * t
            y, cb, cr = rgb_to_ycc(img[oy:oy + H, ox:ox + W])
            cb, cr = to422(cb), to422(cr)
        else:
            y, cb, cr = make_frame('moving', W, H, np.random.default_rng(0), t)
        Y, U, V, _ = g.pad_to_mbs(np.asarray(y).tolist(), np.asarray(cb).tolist(), np.asarray(cr).tolist())
        out.append((Y, U, V))
    return out


def psnr_y(src, rec):
    d = np.asarray(src, np.int64) - np.asarray(rec, np.int64)
    m = float((d * d).mean())
    return 99.0 if m == 0 else 10 * np.log10(255 ** 2 / m)


def main():
    res = {}
    for sname in ('pan', 'moving'):
        fr = sequence(sname)
        res[sname] = {}
        for gop, label in ((1, 'all-intra'), (12, 'IDR+P (GOP 12)')):
            pts = []
            for qp in QPS:
                rs = pf.encode_gop(fr, qp, gop=gop)
                stream = b''.join(r.bytes for r in rs)
                dec = ffmpeg_decode(stream)
                assert all(first_mismatch((r.Y, r.Cb, r.Cr), d) is None for r, d in zip(rs, dec)) and len(dec) == N
                p = float(np.mean([psnr_y(f[0], d[0]) for f, d in zip(fr, dec)]))
                pts.append({'qp': qp, 'bytes': len(stream), 'psnr_y': p,
                            'skip': sum(m.get('skip', False) for r in rs for m in r.mb_info)})
                print(sname, label, qp, len(stream), round(p, 2), flush=True)
            res[sname][label] = pts
        a, b = res[sname]['all-intra'], res[sname]['IDR+P (GOP 12)']
        res[sname]['bd_rate_p_vs_intra_pct'] = bd_rate([x['bytes'] for x in a], [x['psnr_y'] for x in a],
                                                       [x['bytes'] for x in b], [x['psnr_y'] for x in b])
        res[sname]['bd_psnr_p_vs_intra_db'] = bd_psnr([x['bytes'] for x in a], [x['psnr_y'] for x in a],
                                                      [x['bytes'] for x in b], [x['psnr_y'] for x in b])
    json.dump(res, open(os.path.join(ROOT, 'reports', 'p_report.json'), 'w'), indent=1)
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    fig, axs = plt.subplots(1, 2, figsize=(11, 4.4), dpi=120)
    for ax, sname in zip(axs, ('pan', 'moving')):
        for label, col, mk in (('all-intra', '#7b8794', 'o'), ('IDR+P (GOP 12)', '#257de0', 's')):
            pts = res[sname][label]
            ax.plot([x['bytes'] * 8 * 25 / N / 1000 for x in pts], [x['psnr_y'] for x in pts], color=col, marker=mk, label=label)
        ax.set_title(f"{sname} {W}x{H}: BD-rate P vs intra {res[sname]['bd_rate_p_vs_intra_pct']:+.0f} %", fontsize=11)
        ax.set_xlabel('kbit/s at 25 fps'); ax.set_ylabel('PSNR-Y (dB)'); ax.grid(True, color='#eeeeee')
        for s_ in ('top', 'right'):
            ax.spines[s_].set_visible(False)
        ax.legend(frameon=False)
    fig.suptitle('P pictures (golden, P_L0_16x16 integer ME +-8, P_Skip) vs all-intra; every point FFmpeg-exact', fontsize=11)
    fig.tight_layout()
    fig.savefig(os.path.join(ROOT, 'reports', 'p_report.png'))
    L = ['# P pictures (Stretch 6) -- golden model', '',
         f'{W}x{H}, {N} pictures, QP {QPS}; every stream decoded by FFmpeg == golden output.', '',
         '| sequence | QP | all-intra bytes / PSNR-Y | IDR+P bytes / PSNR-Y | bytes saved at equal QP |', '|---|---|---|---|---|']
    for sname in ('pan', 'moving'):
        for a_, b_ in zip(res[sname]['all-intra'], res[sname]['IDR+P (GOP 12)']):
            L.append(f"| {sname} | {a_['qp']} | {a_['bytes']} / {a_['psnr_y']:.2f} dB | {b_['bytes']} / {b_['psnr_y']:.2f} dB | "
                     f"{100 * (1 - b_['bytes'] / a_['bytes']):.0f} % |")
    L += ['', 'BD-rate (PSNR-Y) of IDR+P vs all-intra: ' + ', '.join(
        f"{n} {res[n]['bd_rate_p_vs_intra_pct']:+.0f} %" for n in ('pan', 'moving')) +
        ' (the curves overlap only partly, so the BD numbers are indicative; the equal-QP rows are exact).']
    L += ['', '![P vs intra](p_report.png)']
    open(os.path.join(ROOT, 'reports', 'p_report.md'), 'w').write('\n'.join(L) + '\n')


if __name__ == '__main__':
    main()
