#!/usr/bin/env python3
"""Rate control report (Stretch 4): golden encoder + golden/ratecontrol.py on a 60-picture
CIF-ish sequence (panning photo, a scene cut at picture 30, a 3-picture noise burst at 45),
three byte targets.  The RTL produces the same QP sequence (system gate scenarios rc_*:
identical bytes), so this is also the RTL's behaviour.  Writes reports/rc_report.{md,json,png}."""
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
sys.path.insert(0, os.path.join(ROOT, 'tb', 'verilator'))
import h264_golden as g  # noqa: E402
from ratecontrol import encode_sequence  # noqa: E402
from run_system import natural, rgb_to_ycc, to422  # noqa: E402

W, H, N = 176, 144, 60


def frames():
    rng = np.random.default_rng(0)
    out = []
    for t in range(N):
        if 45 <= t < 48:
            y = rng.integers(0, 256, (H, W)); c = rng.integers(0, 256, (H, W // 2)); d = rng.integers(0, 256, (H, W // 2))
        else:
            img = natural('astronaut' if t < 30 else 'coffee')
            ox, oy = 100 + 5 * (t % 30), 60 + 2 * (t % 30)
            y, cb, cr = rgb_to_ycc(img[oy:oy + H, ox:ox + W])
            c, d = to422(cb), to422(cr)
        Y, U, V, crop = g.pad_to_mbs(np.asarray(y).tolist(), np.asarray(c).tolist(), np.asarray(d).tolist())
        out.append((Y, U, V))
    return out


def main():
    fr = frames()
    res = {}
    for target in (1500, 3000, 6000):
        rs, qps = encode_sequence(fr, 30, target, lambda f, qp, k: g.encode_frame(f[0], f[1], f[2], qp, idr_pic_id=k & 1))
        sizes = [len(r.bytes) for r in rs]
        res[target] = {'qp': qps, 'bytes': sizes,
                       'mean_bytes_10_29': float(np.mean(sizes[10:30])), 'mean_bytes_all': float(np.mean(sizes))}
        print(target, 'mean all %.0f, steady (10-29) %.0f' % (res[target]['mean_bytes_all'], res[target]['mean_bytes_10_29']),
              'qp range', min(qps), max(qps), flush=True)
    json.dump({'W': W, 'H': H, 'frames': N, 'qp_init': 30, 'results': res},
              open(os.path.join(ROOT, 'reports', 'rc_report.json'), 'w'), indent=1)
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(2, 1, figsize=(11, 6.5), dpi=120, sharex=True)
    cols = {1500: '#257de0', 3000: '#f47230', 6000: '#00b894'}
    for t, r in res.items():
        ax[0].plot(r['bytes'], color=cols[t], lw=1.6, label=f'target {t} B')
        ax[0].axhline(t, color=cols[t], ls='--', lw=0.9)
        ax[1].plot(r['qp'], color=cols[t], lw=1.6, drawstyle='steps-mid')
    for a in ax:
        a.axvspan(45, 48, color='#dddddd', zorder=0)
        a.axvline(30, color='#999999', lw=0.8, ls=':')
        a.grid(True, color='#eeeeee')
        for s in ('top', 'right'):
            a.spines[s].set_visible(False)
    ax[0].set_ylabel('bytes per picture')
    ax[0].set_yscale('log')
    ax[0].legend(frameon=False, fontsize=9)
    ax[1].set_ylabel('QP')
    ax[1].set_xlabel('picture (scene cut at 30, noise burst 45-47 shaded)')
    fig.suptitle(f'Frame-level rate control, {W}x{H}, QP_init 30 (golden == RTL)', fontsize=12)
    fig.tight_layout()
    fig.savefig(os.path.join(ROOT, 'reports', 'rc_report.png'))
    L = ['# Rate control (Stretch 4)', '', 'Golden encoder with `golden/ratecontrol.py` (bit-exact with `rtl/h264_rc.sv`; '
         'the system gate scenarios `rc_*` check that the RTL bytes are identical under back-pressure).', '',
         f'{W}x{H}, {N} pictures, QP_init 30, scene cut at 30, noise pictures 45-47.', '',
         '| target bytes | mean bytes (all) | mean bytes (pictures 10-29) | QP range |', '|---|---|---|---|']
    for t, r in res.items():
        L.append(f"| {t} | {r['mean_bytes_all']:.0f} | {r['mean_bytes_10_29']:.0f} | {min(r['qp'])}-{max(r['qp'])} |")
    L += ['', '![rate control](rc_report.png)', '',
          'The controller is deliberately simple (integer thresholds, dead band 7/8..9/8, steps of 1-3 QP, '
          'two-picture lag): it converges to the target within a few pictures and recovers from the scene cut and '
          'the noise burst, but it is not a VBV-constrained CBR controller (no buffer model, no MB-level QP).']
    open(os.path.join(ROOT, 'reports', 'rc_report.md'), 'w').write('\n'.join(L) + '\n')


if __name__ == '__main__':
    main()
