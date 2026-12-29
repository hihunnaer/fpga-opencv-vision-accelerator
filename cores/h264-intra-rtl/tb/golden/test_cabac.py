#!/usr/bin/env python3
"""v2.0 G1 + G3: golden CABAC streams (Main profile, I and P pictures) vs FFmpeg (strict), and
context coverage.

G1: every decoded picture must equal the golden decoder output; the CAVLC stream of the same pictures
    (same decisions) must decode to identical samples (entropy coding does not change the
    reconstruction).  QP 0 / 10 / 22 / 28 / 37 / 51, I16 + I4, P_L0_16x16 / P_Skip / I_PCM in P,
    cabac_init_idc 0 / 1 / 2, black / noise / photo pan / fast motion / flashes, several sizes incl.
    cropped ones.
G3: for every ctxIdx the number of MPS and LPS bins over all streams; every ctxIdx this encoder can
    use (list REACHABLE, derived from the syntax it writes) must occur with both an MPS and an LPS.
Outputs reports/gate_golden_cabac.txt, reports/cabac_ctx_coverage.{md,json}.
"""
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
sys.path.insert(0, os.path.join(ROOT, 'tb', 'verilator'))
import h264_golden as g  # noqa: E402
import pframe as pf  # noqa: E402
import cabac as cb  # noqa: E402
from oracle import ffmpeg_decode, first_mismatch  # noqa: E402
from run_system import make_frame  # noqa: E402

QPS = [0, 10, 22, 28, 37, 51]


def reachable():
    """ctxIdx the encoder can use: I mb_type 3..10, mb_skip 11..13, P mb_type 14..16, I_PCM in P: 17
    (suffix bin 0), mvd 40..53, mb_qp_delta 60 (always 0 -> only ctxIdxInc 0 of bin 0), chroma pred
    64..67, I4 modes 68..69, CBP 73..84, coded_block_flag / significance / last / levels 85..275
    (frame), end_of_slice / I_PCM terminate 276 (not a regular context)."""
    r = set(range(3, 11)) | set(range(11, 18)) | set(range(40, 54)) | {60} | set(range(64, 70)) | \
        set(range(73, 276))
    return sorted(r)


# contexts that are coded but can only ever carry one bin value with this encoder: they must occur,
# but an MPS *and* an LPS is impossible (which of the two occurs depends on the initial valMPS)
SINGLE_VALUED = {
    15: 'P mb_type bin 1: always 0 (P_L0_16x16 "000"; an intra MB in P is prefix "1")',
    17: 'mb_type suffix bin 0 of an intra MB in a P slice: always 1 (only I_PCM is coded there)',
    60: 'mb_qp_delta bin 0: always 0 (fixed QP)',
    43: 'mvd_x bin 1: always 1 when coded (integer-pel ME: |mvd| is a multiple of 4 quarter samples)',
    44: 'mvd_x bin 2: always 1 when coded (integer-pel ME)',
    45: 'mvd_x bin 3: always 1 when coded (integer-pel ME)',
    50: 'mvd_y bin 1: always 1 when coded (integer-pel ME)',
    51: 'mvd_y bin 2: always 1 when coded (integer-pel ME)',
    52: 'mvd_y bin 3: always 1 when coded (integer-pel ME)',
}

UNREACHABLE_WHY = [
    ((0, 2), 'mb_type of SI slices (no SI slices)'),
    ((18, 20), 'mb_type suffix bins 2.. of an intra MB in a P slice: only I_PCM is coded there (I16/I4 never chosen in P)'),
    ((21, 23), 'sub_mb_type P (no P_8x8)'),
    ((24, 39), 'B slices (mb_skip / mb_type / sub_mb_type B)'),
    ((54, 59), 'ref_idx (num_ref_idx_l0_active_minus1 = 0)'),
    ((61, 63), 'mb_qp_delta != 0 (fixed QP within a slice)'),
    ((70, 72), 'mb_field_decoding_flag (frame pictures only)'),
    ((277, 398), 'field-coded significance / last (frame pictures only)'),
]


def seq(kind, W, H, n, rng):
    out = []
    for t in range(n):
        if kind == 'pan':
            y, cb_, cr = make_frame('img:astronaut', W + 96, H + 96, np.random.default_rng(0), 0)
            ox, oy = 3 * t, 2 * t
            y, cb_, cr = y[oy:oy + H, ox:ox + W], cb_[oy:oy + H, ox // 2:ox // 2 + (W + 1) // 2], \
                cr[oy:oy + H, ox // 2:ox // 2 + (W + 1) // 2]
        elif kind == 'fastpan':       # 7 px right / 5 px up per picture: large mvs and mvds
            y, cb_, cr = make_frame('img:camera', W + 96, H + 96, np.random.default_rng(0), 0)
            ox, oy = 7 * t, 40 - 5 * t
            y, cb_, cr = y[oy:oy + H, ox:ox + W], cb_[oy:oy + H, ox // 2:ox // 2 + (W + 1) // 2], \
                cr[oy:oy + H, ox // 2:ox // 2 + (W + 1) // 2]
        elif kind.startswith('photo:'):   # static photo: Intra4x4 / Intra16x16 mixtures in I pictures
            y, cb_, cr = make_frame('img:' + kind[6:], W, H, np.random.default_rng(0), 0)
        elif kind == 'flash':         # all-0 / all-255 pictures: maximal residuals, I_PCM in P at low QP
            v = 255 if t % 2 else 0
            y = np.full((H, W), v, np.uint8)
            cb_ = np.full((H, (W + 1) // 2), v, np.uint8)
            cr = np.full((H, (W + 1) // 2), 255 - v, np.uint8)
        else:
            y, cb_, cr = make_frame(kind, W, H, rng, t)
        Y, U, V, crop = g.pad_to_mbs(np.asarray(y).tolist(), np.asarray(cb_).tolist(), np.asarray(cr).tolist())
        out.append((Y, U, V))
    return out, crop


def main():
    rng = np.random.default_rng(20)
    contents = [('black', 32, 32), ('noise', 48, 32), ('pan', 64, 48), ('fastpan', 64, 48), ('moving', 33, 17),
                ('flash', 32, 32), ('extreme', 48, 48), ('grad', 40, 30), ('photo:astronaut', 96, 64),
                ('photo:camera', 80, 48)]
    nidc = 0
    npic = npic_i = npic_p = 0
    kinds = {}
    use = [[0, 0] for _ in range(cb.NCTX)]
    use_i = [[0, 0] for _ in range(cb.NCTX)]
    use_p = [[0, 0] for _ in range(cb.NCTX)]
    zero_words = 0
    max_out = 0
    lines = []
    bytes_cavlc = bytes_cabac = 0
    for qp in QPS:
        for ci, (kind, W, H) in enumerate(contents):
            frames, crop = seq(kind, W, H, 8, rng)
            idc = nidc % 3
            nidc += 1
            i4 = (ci + qp) % 2 == 1
            db = (ci % 3) != 2
            rs = pf.encode_gop(frames, qp, gop=4, deblock=db, crop=crop, cabac=True, cabac_init_idc=idc, i4=i4)
            rv = pf.encode_gop(frames, qp, gop=4, deblock=db, crop=crop, cabac=False, i4=i4)
            st = b''.join(r.bytes for r in rs)
            sv = b''.join(r.bytes for r in rv)
            dec = ffmpeg_decode(st)
            decv = ffmpeg_decode(sv)
            assert len(dec) == len(rs) == len(decv), (kind, qp, len(dec), len(decv))
            We, He = W + W % 2, H + H % 2
            for k, (r, d, dv) in enumerate(zip(rs, dec, decv)):
                ref = (np.asarray(r.Y)[:He, :We], np.asarray(r.Cb)[:He // 2, :We // 2], np.asarray(r.Cr)[:He // 2, :We // 2])
                mm = first_mismatch(ref, d)
                assert mm is None, ('CABAC', kind, W, H, qp, 'picture', k, mm)
                mm = first_mismatch(d, dv)
                assert mm is None, ('CABAC vs CAVLC decode', kind, W, H, qp, 'picture', k, mm)
                sc = r.cabac
                is_i = k % 4 == 0
                for c in range(cb.NCTX):
                    for j in (0, 1):
                        use[c][j] += sc.e.ctx_use[c][j]
                        (use_i if is_i else use_p)[c][j] += sc.e.ctx_use[c][j]
                zero_words += r.cabac_zero_words
                max_out = max(max_out, sc.e.max_outstanding)
                for m in r.mb_info:
                    kinds[m['syn']['t']] = kinds.get(m['syn']['t'], 0) + 1
                npic += 1
                npic_i += is_i
                npic_p += not is_i
            bytes_cavlc += len(sv)
            bytes_cabac += len(st)
            lines.append('qp %2d %-8s %3dx%-3d idc %d i4 %d dbk %d: 8 pictures, CABAC %6d bytes, CAVLC %6d bytes, '
                         'zero words %d  OK' % (qp, kind, W, H, idc, i4, db, len(st), len(sv),
                                                sum(r.cabac_zero_words for r in rs)))
            print(lines[-1], flush=True)
    # ---- G3 coverage
    R = reachable()
    missing = [c for c in R if c != 276 and c not in SINGLE_VALUED and (use[c][0] == 0 or use[c][1] == 0)]
    missing += [c for c in SINGLE_VALUED if use[c][0] + use[c][1] == 0]
    term = use[276]
    md = ['# CABAC context coverage (G3)', '',
          '%d pictures (%d I, %d P) of tb/golden/test_cabac.py. Bins per ctxIdx: MPS / LPS (all pictures; '
          'I / P slices separately in the json).' % (npic, npic_i, npic_p), '',
          'Reachable regular contexts: %d; with both MPS and LPS: %d; missing: %s' % (
              len(R) - 1, len(R) - 1 - len(missing), missing if missing else 'none'), '',
          'ctxIdx 276 (end_of_slice_flag / I_PCM, EncodeTerminate): %d x 0, %d x 1' % (term[0], term[1]), '',
          'Coded, but only one bin value is possible (must occur; MPS and LPS cannot both occur):', '']
    for c, why in SINGLE_VALUED.items():
        md.append('- ctxIdx %d (%d MPS / %d LPS): %s' % (c, use[c][0], use[c][1], why))
    md += ['',
          'Not reachable (never coded by this encoder):', '']
    for (a, b_), why in UNREACHABLE_WHY:
        nz = [c for c in range(a, b_ + 1) if use[c][0] or use[c][1]]
        md.append('- ctxIdx %d-%d: %s%s' % (a, b_, why, (' — BUT USED: %s' % nz) if nz else ''))
    md += ['', '| ctxIdx | MPS | LPS | ctxIdx | MPS | LPS | ctxIdx | MPS | LPS | ctxIdx | MPS | LPS |',
           '|---|---|---|---|---|---|---|---|---|---|---|---|']
    rows = [c for c in R]
    for i in range(0, len(rows), 4):
        md.append('| ' + ' | '.join('%d | %d | %d' % (c, use[c][0], use[c][1]) for c in rows[i:i + 4]) + ' |')
    os.makedirs(os.path.join(ROOT, 'reports'), exist_ok=True)
    open(os.path.join(ROOT, 'reports', 'cabac_ctx_coverage.md'), 'w').write('\n'.join(md) + '\n')
    json.dump({'pictures': npic, 'all': use, 'I': use_i, 'P': use_p, 'reachable': R, 'missing': missing},
              open(os.path.join(ROOT, 'reports', 'cabac_ctx_coverage.json'), 'w'))
    unreach_used = [c for (a, b_), _ in UNREACHABLE_WHY for c in range(a, b_ + 1) if use[c][0] or use[c][1]]
    ok = not missing and not unreach_used and npic >= 300
    summ = ['G1 golden CABAC vs FFmpeg: %d pictures (%d I, %d P), 0 mismatches; CABAC decode == CAVLC decode for '
            'every picture' % (npic, npic_i, npic_p),
            'MB kinds: %s' % dict(sorted(kinds.items())),
            'bytes: CABAC %d, CAVLC %d (CABAC incl. %d cabac_zero_words); max bitsOutstanding %d' % (
                bytes_cabac, bytes_cavlc, zero_words, max_out),
            'G3: %d reachable contexts, missing MPS or LPS: %s; unreachable contexts used: %s' % (
                len(R) - 1, missing if missing else 'none', unreach_used if unreach_used else 'none'),
            'G1+G3 %s' % ('PASS' if ok else 'FAIL')]
    out = '\n'.join(lines + [''] + summ) + '\n'
    open(os.path.join(ROOT, 'reports', 'gate_golden_cabac.txt'), 'w').write(out)
    print('\n'.join(summ))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
