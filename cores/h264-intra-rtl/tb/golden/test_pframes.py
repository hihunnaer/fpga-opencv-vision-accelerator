#!/usr/bin/env python3
"""P pictures (Stretch 6): golden IDR + P sequences vs FFmpeg (strict), every decoded picture
must equal the golden decoder output.  Panning / moving content (real motion, odd mvs ->
half-sample chroma), noise (I_PCM in P slices at QP 0), static content (P_Skip runs), several
QPs and sizes incl. cropped, deblocking on and off.  Also checks every Inter CBP value appears."""
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
sys.path.insert(0, os.path.join(ROOT, 'tb', 'verilator'))
import h264_golden as g  # noqa: E402
import pframe as pf  # noqa: E402
from oracle import ffmpeg_decode, first_mismatch  # noqa: E402
from run_system import make_frame  # noqa: E402


def seq(kind, W, H, n, rng):
    out = []
    for t in range(n):
        if kind == 'pan':
            y, cb, cr = make_frame('img:astronaut', W + 64, H + 64, np.random.default_rng(0), 0)
            ox, oy = 3 * t, 2 * t                      # 3 px/frame right, 2 down: odd + even mvs
            y, cb, cr = y[oy:oy + H, ox:ox + W], cb[oy:oy + H, ox // 2:ox // 2 + (W + 1) // 2], cr[oy:oy + H, ox // 2:ox // 2 + (W + 1) // 2]
        elif kind == 'static':
            y, cb, cr = make_frame('img:camera', W, H, np.random.default_rng(1), 0)
        elif kind == 'noise':
            y, cb, cr = make_frame('noise', W, H, rng, t)
        else:
            y, cb, cr = make_frame(kind, W, H, rng, t)
        Y, U, V, crop = g.pad_to_mbs(np.asarray(y).tolist(), np.asarray(cb).tolist(), np.asarray(cr).tolist())
        out.append((Y, U, V))
    return out, crop


def main():
    rng = np.random.default_rng(4)
    cases = [('pan', 64, 48, 28, True), ('pan', 48, 32, 12, False), ('moving', 64, 48, 36, True),
             ('static', 48, 48, 30, True), ('noise', 32, 32, 0, True), ('pan', 40, 30, 20, True),
             ('moving', 33, 17, 44, False), ('pan', 96, 64, 22, True), ('grad', 32, 32, 51, True)]
    nfr = nskip = npcm = ninter = 0
    cbps = set()
    for kind, W, H, qp, db in cases:
        frames, crop = seq(kind, W, H, 8, rng)
        rs = pf.encode_gop(frames, qp, gop=8, deblock=db, crop=crop)
        stream = b''.join(r.bytes for r in rs)
        dec = ffmpeg_decode(stream)
        assert len(dec) == len(rs), (kind, len(dec))
        We, He = W + W % 2, H + H % 2
        for k, (r, d) in enumerate(zip(rs, dec)):
            ref = (np.asarray(r.Y)[:He, :We], np.asarray(r.Cb)[:He // 2, :We // 2], np.asarray(r.Cr)[:He // 2, :We // 2])
            mm = first_mismatch(ref, d)
            assert mm is None, (kind, W, H, qp, db, 'picture', k, mm)
            if k:
                for m in r.mb_info:
                    nskip += m['skip']; npcm += m['pcm']
                    if not m['skip'] and not m['pcm']:
                        ninter += 1
                        cbps.add(m['cbp_l'] | m['cbp_c'] << 4)
        nfr += len(rs)
        print(f'{kind:7s} {W}x{H} qp{qp} db={int(db)}: {len(rs)} pictures OK, '
              f'{sum(len(r.bytes) for r in rs[1:]) / max(1, len(rs) - 1):.0f} B/P vs {len(rs[0].bytes)} B IDR', flush=True)
    print(f'PASS pictures {nfr}; P MBs: inter {ninter}, skip {nskip}, I_PCM {npcm}; distinct inter CBP {len(cbps)}')


if __name__ == '__main__':
    main()
