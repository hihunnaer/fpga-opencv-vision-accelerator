#!/usr/bin/env python3
"""v2.1 multi-slice gate (golden): slices of N whole MB rows, CAVLC and CABAC, I and P pictures.

Every picture is decoded by FFmpeg (strict) and must equal the golden decoder output; the CAVLC and
CABAC streams (same decisions) must decode identically; the number of slice NAL units must be
ceil(rows / N); slice_rows = 0 must give exactly the v2.0 bytes (one slice).  Slices make the MB row
above a slice unavailable for intra prediction, nC, ctxIdxInc and mv prediction, so the decisions (and
the reconstruction) differ from the one-slice encode: that is what the decode check covers.
Outputs reports/gate_golden_slices.txt.
"""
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


def nal_types(stream):
    out, i = [], 0
    while True:
        i = stream.find(b'\x00\x00\x01', i)
        if i < 0:
            return out
        out.append(stream[i + 3] & 31)
        i += 3


def frames(kind, W, H, n, seed):
    rng = np.random.default_rng(seed)
    out = []
    for t in range(n):
        y, cb, cr = make_frame(kind, W, H, rng, t)
        Y, U, V, _ = g.pad_to_mbs(np.asarray(y).tolist(), np.asarray(cb).tolist(), np.asarray(cr).tolist())
        out.append((Y, U, V))
    return out


CASES = [   # (content, W, H, pictures, QP, slice_rows, I4)
    ('img:astronaut', 176, 144, 4, 28, 1, True),
    ('img:coffee', 176, 144, 4, 22, 2, True),
    ('pan', 176, 144, 6, 30, 4, True),       # 9 rows / 4: last slice 1 row
    ('extreme', 96, 80, 3, 0, 2, True),      # I_PCM / big levels
    ('moving', 160, 96, 5, 37, 3, False),
    ('grad', 64, 48, 3, 26, 1, True),
    ('img:camera', 320, 240, 2, 34, 5, True),
]


def main():
    lines, fails, pics = [], 0, 0
    for kind, W, H, n, qp, sr, i4 in CASES:
        fr = frames(kind, W, H, n, 7)
        hm = (H + 15) // 16
        nsl = -(-hm // sr)
        rc = pf.encode_gop(fr, qp, gop=n, cabac=True, i4=i4, slice_rows=sr)
        for r, ent in ((rc, 'CABAC'), (rc, 'CAVLC')):
            s = b''.join((x.bytes if ent == 'CABAC' else x.bytes_cavlc) for x in r)
            dec = ffmpeg_decode(s)
            ok = len(dec) == len(r)
            for x, d in zip(r, dec):
                if first_mismatch((np.asarray(x.Y), np.asarray(x.Cb), np.asarray(x.Cr)), d) is not None:
                    ok = False
            ns = sum(1 for t in nal_types(s) if t in (1, 5))
            ok = ok and ns == nsl * len(r)
            fails += not ok
            pics += len(r)
            lines.append(f'{kind:9s} {W}x{H} QP {qp:2d} slice_rows {sr} ({nsl} slices) {ent}: '
                         f'{len(r)} pictures, {ns} slice NALs, {"OK" if ok else "MISMATCH"}')
        # one slice == v2.0 path (no slice_rows) byte for byte
        r0 = pf.encode_gop(fr[:2], qp, gop=n, cabac=True, i4=i4, slice_rows=0)
        r1 = pf.encode_gop(fr[:2], qp, gop=n, cabac=True, i4=i4)
        same = all(a.bytes == b.bytes and a.bytes_cavlc == b.bytes_cavlc for a, b in zip(r0, r1))
        big = pf.encode_gop(fr[:2], qp, gop=n, cabac=True, i4=i4, slice_rows=hm)
        same = same and all(a.bytes == b.bytes for a, b in zip(big, r1))   # slice_rows >= rows: one slice
        fails += not same
        lines.append(f'          slice_rows 0 / {hm} == one-slice bytes: {"OK" if same else "DIFFER"}')
    lines.append(f'multi-slice golden vs FFmpeg: {pics} pictures (CABAC + CAVLC), {fails} failures')
    lines.append('PASS' if fails == 0 else 'FAIL')
    print('\n'.join(lines))
    open(os.path.join(ROOT, 'reports', 'gate_golden_slices.txt'), 'w').write('\n'.join(lines) + '\n')
    sys.exit(0 if fails == 0 else 1)


if __name__ == '__main__':
    main()
