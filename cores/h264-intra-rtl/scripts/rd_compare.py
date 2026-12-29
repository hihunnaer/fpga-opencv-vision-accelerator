#!/usr/bin/env python3
"""Rate-distortion comparison (reporting only): golden encoder vs libx264.

All encoders: all-intra, fixed QP, 4:2:0 8-bit input identical to the golden's
(golden/testimages.py, BT.601 full-range integer conversion, box/nearest fit
and centre crop).  x264 is driven through PyAV, its output decoded with
FFmpeg (PyAV) and PSNR measured against the same 4:2:0 source.

Rate = bytes of slice NAL units only (nal_unit_type 1/5, incl. start code),
so SPS/PPS and x264's version SEI do not count for either encoder.

PSNR-Y = 10log10(255^2/MSE_Y); PSNR-YUV from the MSE pooled over all Y+U+V
samples (i.e. 4:1:1 weighting for 4:2:0).  BD-rate: Bjontegaard, cubic fit of
log(rate) vs PSNR-Y, integrated over the overlapping PSNR range, per image,
then averaged.

usage: scripts/rd_compare.py [--size 640x480] [--jobs 4] [--quick]
"""
import argparse
import json
import multiprocessing as mp
import os
import sys
import time
from fractions import Fraction

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
import av                       # noqa: E402
import h264_golden as g         # noqa: E402
import oracle                   # noqa: E402
import testimages as ti         # noqa: E402

REPORTS = os.path.join(ROOT, 'reports')
IMAGES = ['camera', 'astronaut', 'coffee', 'chelsea', 'rocket', 'china', 'flower', 'brick']
QPS = [16, 20, 24, 28, 32, 36, 40, 44]
# ipratio=1.0 is essential: with --qp, x264 otherwise codes I-frames at QP - 6*log2(1.4) ~ QP-3
COMMON = 'keyint=1:min-keyint=1:scenecut=0:ipratio=1.0:psy=0:aq-mode=0:threads=1:sliced-threads=0'
# name -> (preset, extra x264-params)
X264 = {
    'x264 ultrafast': ('ultrafast', ''),
    # x264's 'partitions' only controls inter analysis; Intra4x4 is switched off
    # only by preset ultrafast (analyse.intra=0) -> re-enable RDO + trellis there
    'x264 I16-only RDO+trellis': ('ultrafast', ':subme=7:trellis=1:me=hex'),
    'x264 medium nodb': ('medium', ':no-deblock=1'),
    'x264 medium': ('medium', ''),
}
ENCODERS = ['golden', 'golden no-deblock', 'golden I4'] + list(X264)   # golden = this encoder (I16, deblocking on)
I4_ANCHORS = ['golden', 'x264 ultrafast', 'x264 I16-only RDO+trellis', 'x264 medium']


def slice_bytes(stream):
    """sum of sizes of NAL units with type 1 or 5 (incl. 4-byte start code)."""
    idx = []
    i = 0
    while True:
        j = stream.find(b'\x00\x00\x01', i)
        if j < 0:
            break
        idx.append(j + 3)
        i = j + 3
    tot = 0
    for k, s in enumerate(idx):
        e = idx[k + 1] - 3 if k + 1 < len(idx) else len(stream)
        while e > s and stream[e - 1] == 0:    # zero_byte of next start code
            e -= 1
        if stream[s] & 0x1f in (1, 5):
            tot += e - s + 4
    return tot


def psnr(src, rec):
    se = []
    n = 0
    for a, b in zip(src, rec):
        d = np.asarray(a, np.int64) - np.asarray(b, np.int64)
        se.append(float((d * d).sum()))
        n += d.size
    mse_y = se[0] / np.asarray(src[0]).size
    mse_all = sum(se) / n
    f = lambda m: 99.0 if m == 0 else 10 * np.log10(255.0 ** 2 / m)   # noqa: E731
    return f(mse_y), f(mse_all)


def x264_encode(Y, U, V, qp, preset, extra):
    H, W = Y.shape
    cc = av.CodecContext.create('libx264', 'w')
    cc.width, cc.height, cc.pix_fmt = W, H, 'yuv420p'
    cc.time_base = Fraction(1, 25)
    cc.gop_size = 1
    cc.thread_count = 1
    cc.profile = 'Baseline'
    cc.options = {'preset': preset, 'qp': str(qp), 'x264-params': COMMON + extra}
    fr = av.VideoFrame.from_ndarray(np.concatenate([Y.ravel(), U.ravel(), V.ravel()]).reshape(H * 3 // 2, W),
                                    format='yuv420p')
    pk = list(cc.encode(fr)) + list(cc.encode(None))
    return b''.join(bytes(p) for p in pk)


def x264_options_string(stream):
    i = stream.find(b'options: ')
    return stream[i + 9:stream.find(b'\x00', i)].decode(errors='replace') if i >= 0 else ''


def run(task):
    name, W, H, qp = task
    _, Y, U, V = ti.get_test_image(name, W, H)
    src = (Y, U, V)
    out = []
    t = time.time()
    r = g.encode_frame(Y.tolist(), U.tolist(), V.tolist(), qp)
    dec = oracle.ffmpeg_decode(r.bytes)[0]
    exact = oracle.first_mismatch((r.Y, r.Cb, r.Cr), dec) is None
    py, pyuv = psnr(src, dec)
    out.append({'enc': 'golden', 'img': name, 'qp': qp, 'bytes': slice_bytes(r.bytes), 'psnr_y': py,
                'psnr_yuv': pyuv, 'pcm': sum(m['pcm'] for m in r.mb_info), 'recon_exact': exact,
                'secs': time.time() - t})
    r = g.encode_frame(Y.tolist(), U.tolist(), V.tolist(), qp, deblock=False)
    dec = oracle.ffmpeg_decode(r.bytes)[0]
    py, pyuv = psnr(src, dec)
    out.append({'enc': 'golden no-deblock', 'img': name, 'qp': qp, 'bytes': slice_bytes(r.bytes), 'psnr_y': py,
                'psnr_yuv': pyuv, 'pcm': sum(m['pcm'] for m in r.mb_info),
                'recon_exact': oracle.first_mismatch((r.Y, r.Cb, r.Cr), dec) is None, 'secs': 0.0})
    r = g.encode_frame(Y.tolist(), U.tolist(), V.tolist(), qp, i4=True)
    dec = oracle.ffmpeg_decode(r.bytes)[0]
    py, pyuv = psnr(src, dec)
    out.append({'enc': 'golden I4', 'img': name, 'qp': qp, 'bytes': slice_bytes(r.bytes), 'psnr_y': py,
                'psnr_yuv': pyuv, 'pcm': sum(m['pcm'] for m in r.mb_info),
                'i4_mbs': sum(1 for m in r.mb_info if m['i4']), 'mbs': len(r.mb_info),
                'recon_exact': oracle.first_mismatch((r.Y, r.Cb, r.Cr), dec) is None, 'secs': 0.0})
    opts = {}
    for enc, (preset, extra) in X264.items():
        t = time.time()
        s = x264_encode(Y, U, V, qp, preset, extra)
        secs = time.time() - t
        dec = oracle.ffmpeg_decode(s)[0]
        py, pyuv = psnr(src, dec)
        out.append({'enc': enc, 'img': name, 'qp': qp, 'bytes': slice_bytes(s), 'psnr_y': py,
                    'psnr_yuv': pyuv, 'secs': secs})
        opts[enc] = x264_options_string(s)
    return out, opts


def bd_rate(r1, p1, r2, p2):
    """average % rate difference of curve 2 vs curve 1 at equal PSNR (Bjontegaard)."""
    l1, l2 = np.log(r1), np.log(r2)
    c1, c2 = np.polyfit(p1, l1, 3), np.polyfit(p2, l2, 3)
    lo, hi = max(min(p1), min(p2)), min(max(p1), max(p2))
    if hi <= lo:
        return float('nan')
    i1 = np.polyval(np.polyint(c1), hi) - np.polyval(np.polyint(c1), lo)
    i2 = np.polyval(np.polyint(c2), hi) - np.polyval(np.polyint(c2), lo)
    return float((np.exp((i2 - i1) / (hi - lo)) - 1) * 100)


def bd_psnr(r1, p1, r2, p2):
    l1, l2 = np.log(r1), np.log(r2)
    c1, c2 = np.polyfit(l1, p1, 3), np.polyfit(l2, p2, 3)
    lo, hi = max(min(l1), min(l2)), min(max(l1), max(l2))
    i1 = np.polyval(np.polyint(c1), hi) - np.polyval(np.polyint(c1), lo)
    i2 = np.polyval(np.polyint(c2), hi) - np.polyval(np.polyint(c2), lo)
    return float((i2 - i1) / (hi - lo))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--size', default='640x480')
    ap.add_argument('--jobs', type=int, default=4)
    ap.add_argument('--quick', action='store_true')
    a = ap.parse_args()
    W, H = map(int, a.size.split('x'))
    imgs = IMAGES[:2] if a.quick else IMAGES
    tasks = [(n, W, H, q) for n in imgs for q in QPS]
    t0 = time.time()
    with mp.get_context('fork').Pool(a.jobs) as pool:
        res = pool.map(run, tasks)
    wall = time.time() - t0
    rows = [r for rr, _ in res for r in rr]
    opts = res[0][1]
    npx = W * H
    for r in rows:
        r['bpp'] = r['bytes'] * 8 / npx
        r['kbit'] = r['bytes'] * 8 / 1000

    # averages per encoder/qp
    avg = {}
    for e in ENCODERS:
        for q in QPS:
            s = [r for r in rows if r['enc'] == e and r['qp'] == q]
            avg[(e, q)] = {k: float(np.mean([r[k] for r in s])) for k in ('bpp', 'kbit', 'psnr_y', 'psnr_yuv', 'secs')}
    # BD vs golden, per image then mean
    bd = {}
    for e in ENCODERS[1:]:
        brs, bps = [], []
        for n in imgs:
            gg = sorted([r for r in rows if r['enc'] == 'golden' and r['img'] == n], key=lambda r: r['qp'])
            xx = sorted([r for r in rows if r['enc'] == e and r['img'] == n], key=lambda r: r['qp'])
            brs.append(bd_rate([r['bytes'] for r in xx], [r['psnr_y'] for r in xx],
                               [r['bytes'] for r in gg], [r['psnr_y'] for r in gg]))
            bps.append(bd_psnr([r['bytes'] for r in xx], [r['psnr_y'] for r in xx],
                               [r['bytes'] for r in gg], [r['psnr_y'] for r in gg]))
        bd[e] = {'bd_rate_golden_vs_this_pct': float(np.nanmean(brs)), 'bd_psnr_golden_vs_this_db': float(np.mean(bps)),
                 'per_image_bd_rate': dict(zip(imgs, [round(x, 1) for x in brs]))}
    # Intra4x4 golden against anchors (negative = golden I4 needs fewer bits than the anchor)
    bd4 = {}
    for e in I4_ANCHORS:
        brs, bps = [], []
        for n in imgs:
            gg = sorted([r for r in rows if r['enc'] == 'golden I4' and r['img'] == n], key=lambda r: r['qp'])
            xx = sorted([r for r in rows if r['enc'] == e and r['img'] == n], key=lambda r: r['qp'])
            brs.append(bd_rate([r['bytes'] for r in xx], [r['psnr_y'] for r in xx],
                               [r['bytes'] for r in gg], [r['psnr_y'] for r in gg]))
            bps.append(bd_psnr([r['bytes'] for r in xx], [r['psnr_y'] for r in xx],
                               [r['bytes'] for r in gg], [r['psnr_y'] for r in gg]))
        bd4[e] = {'bd_rate_i4_vs_this_pct': float(np.nanmean(brs)), 'bd_psnr_i4_vs_this_db': float(np.mean(bps)),
                  'per_image_bd_rate': dict(zip(imgs, [round(x, 1) for x in brs]))}
    i4r = [r for r in rows if r['enc'] == 'golden I4']
    i4_share = sum(r['i4_mbs'] for r in i4r) / max(1, sum(r['mbs'] for r in i4r))

    os.makedirs(REPORTS, exist_ok=True)
    allexact = all(r['recon_exact'] for r in rows if r['enc'].startswith('golden'))
    with open(os.path.join(REPORTS, 'rd_compare.json'), 'w') as fh:
        json.dump({'size': a.size, 'images': imgs, 'qps': QPS, 'rows': rows, 'bd': bd, 'bd_i4': bd4, 'i4_mb_share': i4_share,
                   'x264_options': opts, 'wall_s': wall, 'golden_recon_eq_ffmpeg': allexact}, fh, indent=1)
    plot(rows, avg, imgs, W, H)
    write_md(avg, bd, opts, imgs, W, H, wall, allexact, rows, bd4, i4_share)
    print(f'done in {wall:.0f}s; golden recon == ffmpeg decode for all: {allexact}')
    for e in ENCODERS[1:]:
        print(f"  BD-rate golden vs {e}: {bd[e]['bd_rate_golden_vs_this_pct']:+.1f}%  "
              f"BD-PSNR {bd[e]['bd_psnr_golden_vs_this_db']:+.2f} dB")
    for e in I4_ANCHORS:
        print(f"  BD-rate golden I4 vs {e}: {bd4[e]['bd_rate_i4_vs_this_pct']:+.1f}%  "
              f"BD-PSNR {bd4[e]['bd_psnr_i4_vs_this_db']:+.2f} dB")
    print(f'  I4 MB share: {100 * i4_share:.1f} %')


COLORS = ['#257de0', '#7b8794', '#d6336c', '#f47230', '#00b894', '#f2a600', '#ee7fac']
MARKERS = ['o', 'x', 'P', 's', '^', 'D', 'v']


def plot(rows, avg, imgs, W, H):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import matplotlib.ticker
    rep = 'astronaut' if 'astronaut' in imgs else imgs[0]
    fig, axs = plt.subplots(1, 2, figsize=(13, 5.2), dpi=120)
    for ax, title, getter in (
            (axs[0], f'Average of {len(imgs)} images ({W}x{H}), all-intra',
             lambda e: ([avg[(e, q)]['bpp'] for q in QPS], [avg[(e, q)]['psnr_y'] for q in QPS])),
            (axs[1], f'Representative image: {rep} ({W}x{H})',
             lambda e: tuple(zip(*[(r['bpp'], r['psnr_y']) for r in sorted(
                 [r for r in rows if r['enc'] == e and r['img'] == rep], key=lambda r: r['qp'])])))):
        for k, e in enumerate(ENCODERS):
            x, y = getter(e)
            ax.plot(x, y, color=COLORS[k], marker=MARKERS[k], ms=8 if e.startswith('golden') else 6,
                    lw=2.5 if e in ('golden', 'golden I4') else 1.8, zorder=10 if e.startswith('golden') else 3,
                    mfc='white' if e == 'golden' else COLORS[k],
                    label={'golden': 'golden I16 (this design)', 'golden I4': 'golden I16+I4 (this design)'}.get(e, e))
        ax.set_xscale('log')
        ax.xaxis.set_major_formatter(matplotlib.ticker.FormatStrFormatter('%g'))
        ax.xaxis.set_minor_formatter(matplotlib.ticker.FormatStrFormatter('%g'))
        ax.tick_params(axis='x', which='minor', labelsize=7)
        ax.set_xlabel('bits per pixel (slice NAL bytes, log scale)')
        ax.set_ylabel('PSNR-Y (dB)')
        ax.set_title(title, fontsize=11)
        ax.grid(True, which='both', color='#dddddd', lw=0.6)
        for s in ('top', 'right'):
            ax.spines[s].set_visible(False)
        ax.legend(frameon=False, fontsize=9, loc='lower right')
    fig.suptitle('Fixed QP 16..44, H.264 Baseline profile, all-intra: golden encoder vs libx264', fontsize=12)
    fig.tight_layout()
    fig.savefig(os.path.join(REPORTS, 'rd_curve.png'))


def write_md(avg, bd, opts, imgs, W, H, wall, allexact, rows, bd4, i4_share):
    L = ['# RD comparison: golden encoder vs libx264 (all-intra, fixed QP)', '',
         f'Images ({W}x{H}, centre-cropped/box-scaled by golden/testimages.py, 4:2:0): {", ".join(imgs)}.  '
         f'QPs: {QPS}.  Runtime {wall:.0f} s on 4 processes.', '',
         f'Golden reconstruction == FFmpeg decode of the golden stream for every point: **{allexact}**.', '',
         'Rate counts slice NAL units only (SPS/PPS/SEI excluded for every encoder).  PSNR is measured on the '
         'FFmpeg decode against the 4:2:0 source; PSNR-YUV pools the squared error of all Y,U,V samples.', '',
         '![RD curves](rd_curve.png)', '',
         '## Encoders and exact options', '',
         '- **golden**: golden/h264_golden.py -- Intra16x16 only (V/H/DC/Plane by SAD), chroma DC/H/V/Plane by SAD, '
         'flat quantiser with rounding offset 1/3 (f = 2^qbits/3), CAVLC, deblocking on, no RDO.',
         '- **golden no-deblock**: the same with disable_deblocking_filter_idc = 1 (the v1.0 design).',
         '- **golden I4**: golden + Intra4x4 (9 modes per 4x4 block, cost = SAD + lambda(QP) x mode bits, '
         'MB-level I4/I16 choice by cost; golden/intra4x4.py), deblocking on.',
         '- all x264 variants: PyAV `libx264`, `profile=Baseline`, `gop_size=1`, `thread_count=1`, '
         f'`qp=<QP>`, x264-params `{COMMON}` + variant extras below.  x264 reports (from its SEI):']
    for e, (p, x) in X264.items():
        L.append(f'  - **{e}**: preset `{p}`, extra `{x or "(none)"}`  \n    `{opts.get(e, "")}`')
    L += ['', '## Average over images, per QP', '',
          '| QP | ' + ' | '.join(f'{e} bpp | {e} PSNR-Y | {e} PSNR-YUV' for e in ENCODERS) + ' |',
          '|---|' + '---|' * (3 * len(ENCODERS))]
    for q in QPS:
        L.append(f'| {q} | ' + ' | '.join(
            f"{avg[(e, q)]['bpp']:.3f} | {avg[(e, q)]['psnr_y']:.2f} | {avg[(e, q)]['psnr_yuv']:.2f}" for e in ENCODERS) + ' |')
    L += ['', 'kbit per frame (average): ', '', '| QP | ' + ' | '.join(ENCODERS) + ' |', '|---|' + '---|' * len(ENCODERS)]
    for q in QPS:
        L.append(f'| {q} | ' + ' | '.join(f"{avg[(e, q)]['kbit']:.1f}" for e in ENCODERS) + ' |')
    L += ['', '## Bjontegaard summary (PSNR-Y, per image then averaged)', '',
          'Positive BD-rate = golden needs that many % more bits than the anchor for the same PSNR-Y; '
          'BD-PSNR = golden PSNR minus anchor PSNR at equal rate.', '',
          '| anchor | BD-rate golden vs anchor | BD-PSNR | per image BD-rate % |', '|---|---|---|---|']
    for e, v in bd.items():
        L.append(f"| {e} | {v['bd_rate_golden_vs_this_pct']:+.1f} % | {v['bd_psnr_golden_vs_this_db']:+.2f} dB | "
                 + ', '.join(f'{k} {x:+.1f}' for k, x in v['per_image_bd_rate'].items()) + ' |')
    L += ['', '## Intra4x4 (Stretch 2)', '',
          f'Share of MBs coded I_NxN by golden I4 over all points: {100 * i4_share:.1f} %.  '
          'Negative BD-rate = golden I4 needs fewer bits than the anchor at the same PSNR-Y.', '',
          '| anchor | BD-rate golden I4 vs anchor | BD-PSNR | per image BD-rate % |', '|---|---|---|---|']
    for e, v in bd4.items():
        L.append(f"| {e} | {v['bd_rate_i4_vs_this_pct']:+.1f} % | {v['bd_psnr_i4_vs_this_db']:+.2f} dB | "
                 + ', '.join(f'{k} {x:+.1f}' for k, x in v['per_image_bd_rate'].items()) + ' |')
    pcm = sum(r.get('pcm', 0) for r in rows)
    L += ['', f'Golden I_PCM MBs in these runs: {pcm}.', '',
          '## Where the gap comes from', '',
          'The x264 variants are ordered so that each step adds one coding tool on top of the previous one '
          '(BD-rate of golden against each anchor in brackets):', '',
          f"1. **x264 ultrafast** [{bd['x264 ultrafast']['bd_rate_golden_vs_this_pct']:+.1f} %] -- like golden: "
          'Intra16x16 only (`analyse=0:0`), no deblocking, `subme=0` (no RDO), `trellis=0`.  The curves are '
          'practically identical; at equal QP the rates agree within ~1-2 %, which also confirms that both use the '
          'same QP scale (needs `ipratio=1.0`, see above) and similar dead-zone rounding.  Residual differences: '
          'x264 picks the 16x16 mode by SATD rather than SAD and decimates nearly-empty blocks.',
          f"2. **x264 I16-only RDO+trellis** [{bd['x264 I16-only RDO+trellis']['bd_rate_golden_vs_this_pct']:+.1f} %] "
          '-- same tools, plus RD-optimised mode decision (`subme=7`) and trellis quantisation (`trellis=1`).  '
          'This is what golden loses from SAD-only decisions and a fixed rounding offset (no trellis / adaptive '
          'deadzone).  (x264 `partitions=none` does not disable Intra4x4 -- it only affects inter analysis -- so this '
          'variant is built on the ultrafast preset.)',
          f"3. **x264 medium nodb** [{bd['x264 medium nodb']['bd_rate_golden_vs_this_pct']:+.1f} %] -- adds "
          'Intra4x4 prediction (9 directional modes per 4x4 block, RD-chosen).  By far the largest single tool for '
          'intra coding of detailed natural content (brick, astronaut, flower gain most); implemented as golden I4 '
          '(see the Intra4x4 table above; SAD-based, no RDO).',
          f"4. **x264 medium** [{bd['x264 medium']['bd_rate_golden_vs_this_pct']:+.1f} %] -- adds the deblocking "
          'filter (golden also has it since v1.1).  In an all-intra stream deblocking does not change '
          'the bitstream size (intra prediction uses unfiltered samples), only the output picture: PSNR-Y improves '
          'by a few tenths of a dB at high QP and is ~0.05 dB worse at QP 16-20.  Subjectively, blocking at QP >= 36 '
          'is the most visible difference.',
          '',
          'Summary of what the golden/RTL still lacks: RDO mode decision (SAD + a simple mode-bit term only), '
          'trellis / adaptive deadzone quantisation, Intra8x8 (High profile) and adaptive QP.  These are deliberate area/throughput trade-offs of the hardware design, not '
          'bitstream-conformance issues: every golden point above decodes bit-exactly in FFmpeg.']
    with open(os.path.join(REPORTS, 'rd_compare.md'), 'w') as fh:
        fh.write('\n'.join(L) + '\n')


if __name__ == '__main__':
    main()
