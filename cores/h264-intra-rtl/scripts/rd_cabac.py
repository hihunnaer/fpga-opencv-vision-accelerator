#!/usr/bin/env python3
"""v2.0 RD report: CAVLC vs CABAC (same golden decisions) and golden CABAC vs libx264 Main (CABAC).

Content: 8 photos at 320x240 coded all-intra (Intra16x16 + Intra4x4, deblocking on), and 4 QCIF
sequences coded IDR + 11 P (camera pans over photos with odd / even shifts, the moving test pattern).
Fixed QP 18..42.  The golden encodes each picture once: its CAVLC and CABAC streams come from the same
decisions, so the reconstruction (PSNR) is identical and only the rate differs.  Every golden CABAC
stream is decoded by FFmpeg and must equal the golden reconstruction.

x264 (PyAV libx264, profile Main, cabac=1, fixed QP, ipratio = pbratio = 1, no psy / AQ, 1 thread):
  * "x264 Main, our tools": one reference, no B frames, no 8x8 transform, me=dia merange 8, integer-pel
    (subme=0), no trellis, no weighted prediction, partitions none (16x16 only) -- as close to this
    encoder's tool set as x264 allows (x264 still does RDO-free SATD decisions, fast skip, ...);
  * "x264 Main medium": preset medium (quarter-pel ME, all partitions, RDO, trellis, 8x8 off by Main)
    with ref=1, bframes=0 so the GOP structure matches.
Rate = bytes of slice NAL units (type 1 / 5) incl. start codes.  BD-rate: Bjontegaard (cubic in log rate
vs PSNR-Y), per item, averaged.  Output: reports/rd_cabac.{md,json,png}.
usage: scripts/rd_cabac.py [--quick] [--jobs N]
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
sys.path.insert(0, os.path.join(ROOT, 'tb', 'verilator'))
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
import av                                   # noqa: E402
import h264_golden as g                     # noqa: E402
import pframe as pf                         # noqa: E402
import oracle                               # noqa: E402
import testimages as ti                     # noqa: E402
from rd_compare import slice_bytes, psnr, bd_rate  # noqa: E402

REPORTS = os.path.join(ROOT, 'reports')
IMAGES = ['camera', 'astronaut', 'coffee', 'chelsea', 'rocket', 'china', 'flower', 'brick']
SEQS = [('pan:astronaut', 3, 2), ('pan:coffee', 2, 1), ('pan:camera', 5, 3), ('moving', 0, 0)]
QPS = [18, 22, 26, 30, 34, 38, 42]
NPIC = 12
COMMON = ('cabac=1:ipratio=1.0:pbratio=1.0:psy=0:aq-mode=0:threads=1:sliced-threads=0:scenecut=0:'
          'bframes=0:ref=1:weightp=0:8x8dct=0')
X264 = {
    'x264 Main, our tools': ('medium', ':me=dia:merange=8:subme=0:trellis=0:partitions=none:no-fast-pskip=0'),
    'x264 Main medium': ('medium', ''),
}


def seq_frames(kind, dx, dy, W=176, H=144):
    from run_system import make_frame
    out = []
    for t in range(NPIC):
        if kind.startswith('pan:'):
            _, Y, U, V = ti.get_test_image(kind[4:], W + 96, H + 96)
            ox, oy = dx * t, dy * t
            out.append((Y[oy:oy + H, ox:ox + W], U[oy // 2:oy // 2 + H // 2, ox // 2:ox // 2 + W // 2],
                        V[oy // 2:oy // 2 + H // 2, ox // 2:ox // 2 + W // 2]))
        else:
            y, cb, cr = make_frame(kind, W, H, np.random.default_rng(1), t)
            Y, U, V, _ = g.pad_to_mbs(np.asarray(y).tolist(), np.asarray(cb).tolist(), np.asarray(cr).tolist())
            out.append(tuple(np.asarray(p, np.uint8) for p in (Y, U, V)))
    # pan crops of 4:2:0 planes: shifts are applied to chroma at half resolution (rounded down)
    return [tuple(np.ascontiguousarray(p, np.uint8) for p in f) for f in out]


def x264_encode(frames, qp, preset, extra, gop):
    H, W = frames[0][0].shape
    cc = av.CodecContext.create('libx264', 'w')
    cc.width, cc.height, cc.pix_fmt = W, H, 'yuv420p'
    cc.time_base = Fraction(1, 25)
    cc.gop_size = gop
    cc.thread_count = 1
    cc.profile = 'Main'
    cc.options = {'preset': preset, 'qp': str(qp),
                  'x264-params': COMMON + ':keyint=%d:min-keyint=%d' % (gop, gop) + extra}
    pk = []
    for Y, U, V in frames:
        fr = av.VideoFrame.from_ndarray(np.concatenate([Y.ravel(), U.ravel(), V.ravel()]).reshape(H * 3 // 2, W),
                                        format='yuv420p')
        pk += list(cc.encode(fr))
    pk += list(cc.encode(None))
    return b''.join(bytes(p) for p in pk)


def measure(frames, stream):
    dec = oracle.ffmpeg_decode(stream)
    assert len(dec) == len(frames)
    ps = [psnr(f, d) for f, d in zip(frames, dec)]
    return slice_bytes(stream), float(np.mean([p[0] for p in ps])), float(np.mean([p[1] for p in ps])), dec


def run(task):
    item, qp = task
    if item.startswith('img:'):
        _, Y, U, V = ti.get_test_image(item[4:], 320, 240)
        frames, gop, i4 = [(Y, U, V)], 1, True
    else:
        kind, dx, dy = [s for s in SEQS if s[0] == item[4:]][0]
        frames, gop, i4 = seq_frames(kind, dx, dy), NPIC, True
    lists = [tuple(np.asarray(p).tolist() for p in f) for f in frames]
    rs = pf.encode_gop(lists, qp, gop=gop, cabac=True, i4=i4)
    cab = b''.join(r.bytes for r in rs)
    cav = b''.join(r.bytes_cavlc for r in rs)
    rb, py, pa, dec = measure(frames, cab)
    exact = all(oracle.first_mismatch((np.asarray(r.Y), np.asarray(r.Cb), np.asarray(r.Cr)), d) is None
                for r, d in zip(rs, dec))
    out = {'golden CABAC': (rb, py, pa), 'golden CAVLC': (slice_bytes(cav), py, pa)}
    for name, (preset, extra) in X264.items():
        s = x264_encode(frames, qp, preset, extra, gop)
        b, y, a, _ = measure(frames, s)
        out[name] = (b, y, a)
    return item, qp, out, exact, sum(getattr(r, 'cabac_zero_words', 0) for r in rs)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--quick', action='store_true')
    ap.add_argument('--jobs', type=int, default=4)
    a = ap.parse_args()
    items = ['img:' + n for n in (IMAGES[:2] if a.quick else IMAGES)] + ['seq:' + s[0] for s in (SEQS[:1] if a.quick else SEQS)]
    tasks = [(it, qp) for it in items for qp in QPS]
    t0 = time.time()
    with mp.Pool(a.jobs) as pool:
        res = pool.map(run, tasks)
    wall = time.time() - t0
    data = {}
    allexact = True
    zw = 0
    for it, qp, out, exact, z in res:
        data.setdefault(it, {})[qp] = out
        allexact &= exact
        zw += z
    encs = ['golden CAVLC', 'golden CABAC'] + list(X264)
    bd = {}
    for e in encs[1:]:
        for grp in ('img', 'seq'):
            v = []
            for it in items:
                if not it.startswith(grp):
                    continue
                r1 = [data[it][q]['golden CAVLC' if e == 'golden CABAC' else 'golden CABAC'][0] for q in QPS]
                p1 = [data[it][q]['golden CAVLC' if e == 'golden CABAC' else 'golden CABAC'][1] for q in QPS]
                r2 = [data[it][q][e][0] for q in QPS]
                p2 = [data[it][q][e][1] for q in QPS]
                v.append(bd_rate(r1, p1, r2, p2))
            bd[(e, grp)] = float(np.mean(v))
    # equal-QP saving of CABAC vs CAVLC
    sav = {grp: float(np.mean([1 - data[it][q]['golden CABAC'][0] / data[it][q]['golden CAVLC'][0]
                               for it in items if it.startswith(grp) for q in QPS])) for grp in ('img', 'seq')}
    json.dump({'qps': QPS, 'items': items, 'data': {it: {str(q): v for q, v in d.items()} for it, d in data.items()},
               'bd_rate_pct': {'%s|%s' % k: v for k, v in bd.items()}, 'cabac_saving_equal_qp': sav,
               'golden_cabac_recon_eq_ffmpeg': allexact, 'cabac_zero_words': zw, 'wall_s': wall},
              open(os.path.join(REPORTS, 'rd_cabac.json'), 'w'), indent=1)
    plot(data, items, encs)
    L = ['# v2.0 RD: CAVLC vs CABAC, golden CABAC vs libx264 Main', '',
         'Fixed QP %s.  Intra: 8 photos 320x240, all-intra (I16 + I4).  P: 4 QCIF sequences, IDR + %d P '
         '(pans of 2..5 px / picture over photos, moving pattern).  Rate = slice NAL bytes; PSNR-Y averaged over '
         'pictures.  Every golden CABAC stream decoded by FFmpeg == golden reconstruction: **%s**.' % (
             QPS, NPIC - 1, 'yes' if allexact else 'NO'), '',
         '| comparison | intra (8 photos) | IDR + P (4 sequences) |', '|---|---|---|',
         '| CABAC bytes saved vs CAVLC at equal QP (same decisions, same PSNR) | %.1f %% | %.1f %% |' % (100 * sav['img'], 100 * sav['seq']),
         '| BD-rate golden CABAC vs golden CAVLC | %+.1f %% | %+.1f %% |' % (bd[('golden CABAC', 'img')], bd[('golden CABAC', 'seq')])]
    for e in X264:
        L.append('| BD-rate %s vs golden CABAC (negative = x264 smaller) | %+.1f %% | %+.1f %% |' % (
            e, bd[(e, 'img')], bd[(e, 'seq')]))
    L += ['', 'x264 options: common `%s`; per variant: %s' % (COMMON, '; '.join('**%s**: preset `%s` `%s`' % (
        k, v[0], v[1] or '(none)') for k, v in X264.items())), '',
          '![RD](rd_cabac.png)', '']
    open(os.path.join(REPORTS, 'rd_cabac.md'), 'w').write('\n'.join(L))
    print('\n'.join(L))


def plot(data, items, encs):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    fig, axs = plt.subplots(1, 2, figsize=(12, 4.8))
    for ax, grp, title in ((axs[0], 'img', 'all-intra, 8 photos 320x240 (sum)'),
                           (axs[1], 'seq', 'IDR + 11 P, 4 QCIF sequences (sum)')):
        its = [it for it in items if it.startswith(grp)]
        for e, st in zip(encs, ['o-', 's-', '^--', 'v--']):
            r = [sum(data[it][q][e][0] for it in its) * 8 / 1000 for q in QPS]
            p = [np.mean([data[it][q][e][1] for it in its]) for q in QPS]
            ax.plot(r, p, st, label=e, ms=4)
        ax.set_xscale('log')
        ax.set_xlabel('kbit (slice data)')
        ax.set_ylabel('PSNR-Y [dB]')
        ax.set_title(title)
        ax.grid(True, alpha=0.3)
        ax.legend(fontsize=8)
    fig.suptitle('v2.0: CAVLC vs CABAC (same decisions) and libx264 Main, fixed QP 18..42')
    fig.tight_layout()
    fig.savefig(os.path.join(REPORTS, 'rd_cabac.png'), dpi=110)


if __name__ == '__main__':
    main()
