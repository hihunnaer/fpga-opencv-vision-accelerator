#!/usr/bin/env python3
"""GATE: golden encoder vs FFmpeg decode oracle.

Encodes multi-frame Annex-B streams (every frame = SPS+PPS+IDR, idr_pic_id
alternating 0/1) with golden/h264_golden.py, decodes each whole stream with
FFmpeg (PyAV) and requires every decoded frame to equal the golden
reconstruction in Y, U and V (0 mismatching samples).

Additionally
  * every non-PCM MB must report range_ok (decoder intermediates fit int16)
  * I_PCM fallbacks are counted
  * CAVLC syntax coverage is collected by wrapping h264_golden.cavlc_block /
    encode_level_codes from the outside (monkeypatch; the golden file is not
    edited).  The level codewords are also re-parsed with an independent
    decoder-side implementation of 9.2.2.1 and must give back the levels.
  * forced-mode sub-test: every luma(V/H/DC/Plane) x chroma(DC/H/V/Plane)
    combination is forced (other modes made 'unavailable' by wrapping
    pred_luma16/pred_chroma8) and checked against FFmpeg as well.

Writes reports/gate_golden_oracle.json and reports/gate_golden_oracle.md.
Exit status 0 only if the gate passes.

usage: scripts/gate_golden_oracle.py [--quick] [--jobs N]
"""
import argparse
import collections
import json
import multiprocessing as mp
import os
import re
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'golden'))

import h264_golden as g          # noqa: E402
import oracle                    # noqa: E402
import testimages as ti          # noqa: E402
from cavlc_tables import COEFF_TOKEN  # noqa: E402,F401

REPORTS = os.path.join(ROOT, 'reports')
REQUIRED_QPS = [0, 10, 22, 28, 36, 51]
EXTRA_QPS = [1, 4, 7, 13, 17, 20, 25, 31, 33, 40, 44, 47, 50]
LUMA_MODES = ['V', 'H', 'DC', 'Plane']
CHROMA_MODES = ['DC', 'H', 'V', 'Plane']

# ----------------------------------------------------------------------------
# coverage instrumentation (installed in every worker process)
# ----------------------------------------------------------------------------
COV = None
FORCE = {'l': None, 'c': None}
_orig_cavlc_block = g.cavlc_block
_orig_level_codes = g.encode_level_codes
_orig_pred_luma16 = g.pred_luma16
_orig_pred_chroma8 = g.pred_chroma8


def new_cov():
    return {
        'coeff_token': collections.Counter(),     # (table, total, t1)
        'total_zeros': collections.Counter(),     # (tc, tz)   luma-style 4x4 table
        'cdc_total_zeros': collections.Counter(),  # (tc, tz)  chroma DC table
        'run_before': collections.Counter(),      # (min(zl,7), run)
        'level_prefix': collections.Counter(),    # (suffix_len, prefix)
        'block_cat': collections.Counter(),       # luma_dc / ac / chroma_dc
        'level_decode_errors': 0,
    }


def _check_level_codes(levels_rev, t1, total, codes):
    """independent decoder-side parse of level_prefix/level_suffix (9.2.2.1)."""
    j = 0
    sl = 1 if (total > 10 and t1 < 3) else 0
    for i, lev in enumerate(levels_rev):
        n, v = codes[j]
        j += 1
        prefix = n - 1
        if v != 1:
            return False
        COV['level_prefix'][(sl, prefix)] += 1
        if prefix == 14 and sl == 0:
            ssize = 4
        elif prefix >= 15:
            ssize = prefix - 3
        else:
            ssize = sl
        code = min(15, prefix) << sl
        if ssize > 0:
            n2, suf = codes[j]
            j += 1
            if n2 != ssize:
                return False
            code += suf
        if prefix >= 15 and sl == 0:
            code += 15
        if prefix >= 16:
            code += (1 << (prefix - 3)) - 4096
        if i == 0 and t1 < 3:
            code += 2
        dec = (code + 2) >> 1 if code % 2 == 0 else (-code - 1) >> 1
        if dec != lev:
            return False
        if sl == 0:
            sl = 1
        if abs(dec) > (3 << (sl - 1)) and sl < 6:
            sl += 1
    return j == len(codes)


def cov_level_codes(levels_rev, trailing_ones, total_coeff):
    out = _orig_level_codes(levels_rev, trailing_ones, total_coeff)
    if COV is not None and not _check_level_codes(levels_rev, trailing_ones, total_coeff, out):
        COV['level_decode_errors'] += 1
    return out


def cov_cavlc_block(coeffs, nc, max_num):
    codes, tc = _orig_cavlc_block(coeffs, nc, max_num)
    if COV is None:
        return codes, tc
    nz = [i for i, c in enumerate(coeffs) if c != 0]
    total = len(nz)
    t1 = 0
    for i in reversed(nz):
        if abs(coeffs[i]) == 1 and t1 < 3:
            t1 += 1
        else:
            break
    tab = 'cdc' if nc == -1 else 'nC%d' % g.nc_table(nc)
    COV['coeff_token'][(tab, total, t1)] += 1
    COV['block_cat']['chroma_dc' if nc == -1 else ('luma_dc' if max_num == 16 else 'ac')] += 1
    if total:
        if total < max_num:
            tz = nz[-1] + 1 - total
            COV['cdc_total_zeros' if nc == -1 else 'total_zeros'][(total, tz)] += 1
        else:
            tz = 0
        zl = tz
        pos = list(reversed(nz))
        for k in range(total - 1):
            if zl <= 0:
                break
            run = pos[k] - pos[k + 1] - 1
            COV['run_before'][(min(zl, 7), run)] += 1
            zl -= run
    return codes, tc


def forced_pred_luma16(mode, top, left, tl):
    f = FORCE['l']
    if f is not None and mode != f and _orig_pred_luma16(f, top, left, tl) is not None:
        return None
    return _orig_pred_luma16(mode, top, left, tl)


def forced_pred_chroma8(mode, top, left, tl):
    f = FORCE['c']
    if f is not None and mode != f and _orig_pred_chroma8(f, top, left, tl) is not None:
        return None
    return _orig_pred_chroma8(mode, top, left, tl)


def install_hooks():
    g.cavlc_block = cov_cavlc_block
    g.encode_level_codes = cov_level_codes
    g.pred_luma16 = forced_pred_luma16
    g.pred_chroma8 = forced_pred_chroma8


# ----------------------------------------------------------------------------
# one job = one stream of several frames at one size/qp
# ----------------------------------------------------------------------------
def run_job(job):
    global COV
    COV = new_cov()
    FORCE['l'], FORCE['c'] = job.get('force', (None, None))
    W, H, qp = job['W'], job['H'], job['qp']
    t0 = time.time()
    frames = []
    if 'seq' in job:
        for nm, Y, U, V in ti.moving_sequence(job['seq_n'], W, H, job['seq']):
            frames.append((nm, Y.tolist(), U.tolist(), V.tolist()))
    else:
        for nm in job['images']:
            frames.append(ti.get_test_image_lists(nm, W, H))
    stream = b''
    recs = []
    st = {'frames': 0, 'mbs': 0, 'pcm': 0, 'range_bad': [], 'lmode': collections.Counter(),
          'cmode': collections.Counter(), 'cbp': collections.Counter(), 'plane_zero_res': 0,
          'forced_ok': 0, 'forced_total': 0}
    for i, (nm, Y, U, V) in enumerate(frames):
        # deblocking (disable_deblocking_filter_idc 0) on about half of the streams, off on the rest
        db = job.get('deblock', (W // 16 + H // 16 + qp + len(frames)) % 2 == 0)
        r = g.encode_frame(Y, U, V, qp, idr_pic_id=i & 1, deblock=db)
        st['deblock_frames'] = st.get('deblock_frames', 0) + (1 if db else 0)
        stream += r.bytes
        recs.append((nm, r))
        for mi in r.mb_info:
            st['mbs'] += 1
            if mi['pcm']:
                st['pcm'] += 1
                continue
            if not mi.get('range_ok', False):
                st['range_bad'].append((nm, i, mi['mbx'], mi['mby']))
            st['lmode'][LUMA_MODES[mi['lmode']]] += 1
            st['cmode'][CHROMA_MODES[mi['cmode']]] += 1
            st['cbp'][(mi['cbp_l'], mi['cbp_c'])] += 1
            if mi['lmode'] == g.PRED_P and mi['cbp_l'] == 0 and mi['cbp_c'] == 0:
                st['plane_zero_res'] += 1
            if FORCE['l'] is not None:
                st['forced_total'] += 1
                if mi['lmode'] == FORCE['l'] and mi['cmode'] == FORCE['c']:
                    st['forced_ok'] += 1
    t_enc = time.time() - t0
    dec = oracle.ffmpeg_decode(stream)
    t_dec = time.time() - t0 - t_enc
    mism = None
    if len(dec) != len(recs):
        mism = {'what': f'decoded {len(dec)} frames, encoded {len(recs)}'}
    else:
        for i, ((nm, r), d) in enumerate(zip(recs, dec)):
            fm = oracle.first_mismatch((r.Y, r.Cb, r.Cr), d)
            if fm:
                m = re.search(r'MB\((\d+),(\d+)\)', fm)
                mbi = None
                if m:
                    mx, my = int(m.group(1)), int(m.group(2))
                    mbi = dict(r.mb_info[my * (W // 16) + mx])
                    mbi['lmode_name'] = LUMA_MODES[mbi['lmode']]
                    mbi['cmode_name'] = CHROMA_MODES[mbi['cmode']]
                mism = {'frame': i, 'image': nm, 'detail': fm, 'mb_info': mbi}
                fn = os.path.join(REPORTS, f"gate_fail_{job['id']}.264")
                with open(fn, 'wb') as fh:
                    fh.write(stream)
                mism['stream_file'] = fn
                break
    st['frames'] = len(recs)
    for k in ('lmode', 'cmode'):
        st[k] = dict(st[k])
    st['cbp'] = {f'{a},{b}': n for (a, b), n in st['cbp'].items()}
    cov = {k: (dict(v) if isinstance(v, collections.Counter) else v) for k, v in COV.items()}
    COV = None
    return {'job': {k: v for k, v in job.items()}, 'stats': st, 'cov': cov, 'mismatch': mism,
            'bytes': len(stream), 't_enc': t_enc, 't_dec': t_dec}


# ----------------------------------------------------------------------------
# job plan
# ----------------------------------------------------------------------------
def plan(quick):
    nat, syn = ti.natural_names(), ti.synthetic_names()
    allimg = nat + syn
    jobs = []

    def add(W, H, qp, images=None, **kw):
        j = {'id': len(jobs), 'W': W, 'H': H, 'qp': qp}
        if images is not None:
            j['images'] = list(images)
        j.update(kw)
        jobs.append(j)

    if quick:
        for qp in REQUIRED_QPS:
            add(16, 16, qp, allimg)
            add(48, 32, qp, allimg)
        for k, qp in enumerate(REQUIRED_QPS):
            add(176, 144, qp, [allimg[(3 * k + i) % len(allimg)] for i in range(4)])
        add(640, 480, 28, ['camera'])
        add(640, 480, 0, ['noise_mixed'])
        for lm in range(4):
            for cm in range(4):
                add(48, 48, REQUIRED_QPS[(lm * 4 + cm) % 6], ['grad_diag', 'camera', 'noise_mixed'],
                    force=(lm, cm), tag='forced')
        return jobs

    # A: every image, every required QP, tiny sizes (incl. odd MB count 5x3)
    for (W, H) in ((16, 16), (48, 32), (80, 48)):
        for qp in REQUIRED_QPS:
            add(W, H, qp, allimg)
    # B: QCIF, every image, every required QP (split in streams of ~9 frames)
    for qp in REQUIRED_QPS:
        for s in range(0, len(allimg), 9):
            add(176, 144, qp, allimg[s:s + 9])
    # C: 320x240, every image at two QPs (rotating through the required set)
    for k, nm in enumerate(allimg):
        for qp in (REQUIRED_QPS[k % 6], REQUIRED_QPS[(k + 3) % 6]):
            add(320, 240, qp, [nm, nm if k % 2 else allimg[(k + 1) % len(allimg)]])
    # D: 640x480, every natural image + key synthetics, each required QP covered
    for k, nm in enumerate(allimg):
        add(640, 480, REQUIRED_QPS[k % 6], [nm, nm] if k % 2 else [nm])
        if k < len(nat):
            add(640, 480, REQUIRED_QPS[(k + 2) % 6], [nm])
    for qp, nm in ((0, 'camera'), (51, 'astronaut'), (36, 'china'), (10, 'noise_yuv'), (22, 'checker4')):
        add(640, 480, qp, [nm])
    # E: odd / degenerate geometries with extra QPs (single MB row / column)
    for (W, H) in ((208, 112), (16, 128), (128, 16), (240, 16)):
        for k, nm in enumerate(allimg):
            if k % 3 == 0:
                imgs = allimg[k:k + 3]
                add(W, H, EXTRA_QPS[(k // 3 + W) % len(EXTRA_QPS)], imgs)
    # F: extra QP sweep (every QP 0..51) on 64x48 noise_mixed + astronaut
    for qp in range(52):
        add(64, 48, qp, ['noise_mixed', 'astronaut', 'noise_yuv'])
    # G: moving sequences
    add(176, 144, 28, seq='pan', seq_n=24)
    add(176, 144, 36, seq='checker', seq_n=16)
    add(320, 240, 22, seq='pan', seq_n=8)
    # H: forced-mode sub-test: 16 combos x required QPs
    for lm in range(4):
        for cm in range(4):
            for qp in REQUIRED_QPS:
                add(64, 48, qp, ['grad_diag', 'camera', 'noise_mixed', 'flat_color', 'checker4'],
                    force=(lm, cm), tag='forced')
    return jobs


# ----------------------------------------------------------------------------
# coverage summary
# ----------------------------------------------------------------------------
def possible_coeff_token(tab):
    maxt = 4 if tab == 'cdc' else 16
    return {(tab, t, o) for t in range(maxt + 1) for o in range(min(t, 3) + 1)}


def summarize_cov(cov):
    s = {}
    ct = cov['coeff_token']
    s['coeff_token'] = {}
    for tab in ('nC0', 'nC1', 'nC2', 'nC3', 'cdc'):
        poss = possible_coeff_token(tab)
        hit = {k for k in ct if k[0] == tab}
        name = {'nC0': '0<=nC<2', 'nC1': '2<=nC<4', 'nC2': '4<=nC<8', 'nC3': '8<=nC', 'cdc': 'nC=-1 (chroma DC)'}[tab]
        poss15 = {k for k in poss if k[1] <= (4 if tab == 'cdc' else 15)}
        s['coeff_token'][name] = {
            'hit': len(hit), 'possible': len(poss),
            'hit_total<=15': len(hit & poss15), 'possible_total<=15': len(poss15),
            'missing': sorted([f'TC{t}/T1{o}' for (_, t, o) in poss - hit])}
    tz = cov['total_zeros']
    poss = {(tc, z) for tc in range(1, 16) for z in range(0, 17 - tc)}
    s['total_zeros'] = {'hit': len(set(tz) & poss), 'possible': len(poss),
                        'missing': sorted(f'TC{a}/tz{b}' for a, b in poss - set(tz))}
    cz = cov['cdc_total_zeros']
    poss = {(tc, z) for tc in range(1, 4) for z in range(0, 5 - tc)}
    s['chroma_dc_total_zeros'] = {'hit': len(set(cz) & poss), 'possible': len(poss),
                                  'missing': sorted(f'TC{a}/tz{b}' for a, b in poss - set(cz))}
    rb = cov['run_before']
    poss = {(zl, r) for zl in range(1, 8) for r in range(0, (zl if zl < 7 else 14) + 1)}
    s['run_before'] = {'hit': len(set(rb) & poss), 'possible': len(poss),
                       'missing': sorted(f'zl{a}/run{b}' for a, b in poss - set(rb))}
    lp = cov['level_prefix']
    s['level_prefix_hist'] = {str(p): sum(n for (sl, pp), n in lp.items() if pp == p) for p in range(16)}
    s['level_prefix14_escape_sl0'] = lp.get((0, 14), 0)
    s['level_prefix15_escape_sl0'] = lp.get((0, 15), 0)
    s['level_prefix15_escape_sl>0'] = sum(n for (sl, p), n in lp.items() if p == 15 and sl > 0)
    s['level_prefix15_by_suffix_len'] = {str(sl): lp.get((sl, 15), 0) for sl in range(7)}
    s['suffix_len_hist'] = {str(sl): sum(n for (a, p), n in lp.items() if a == sl) for sl in range(7)}
    s['level_decode_errors'] = cov['level_decode_errors']
    s['blocks'] = dict(cov['block_cat'])
    return s


def merge(dst, src):
    for k, v in src.items():
        if isinstance(v, dict):
            dst.setdefault(k, collections.Counter()).update(v)
        else:
            dst[k] = dst.get(k, 0) + v


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--quick', action='store_true', help='~1 minute subset')
    ap.add_argument('--jobs', type=int, default=4)
    args = ap.parse_args()
    os.makedirs(REPORTS, exist_ok=True)
    jobs = plan(args.quick)
    # largest first for load balance
    jobs.sort(key=lambda j: -j['W'] * j['H'] * len(j.get('images', [None] * j.get('seq_n', 1))))
    t0 = time.time()
    results = []
    fail = None
    ctx = mp.get_context('fork')
    with ctx.Pool(args.jobs, initializer=install_hooks) as pool:
        for res in pool.imap_unordered(run_job, jobs):
            results.append(res)
            bad = res['mismatch'] or res['stats']['range_bad'] or res['cov']['level_decode_errors']
            if bad:
                fail = res
                print('FAIL in job', res['job'], file=sys.stderr)
                print('  mismatch:', res['mismatch'], file=sys.stderr)
                print('  range_bad:', res['stats']['range_bad'][:5], file=sys.stderr)
                print('  level_decode_errors:', res['cov']['level_decode_errors'], file=sys.stderr)
                pool.terminate()
                break
            if len(results) % 20 == 0:
                print(f'  {len(results)}/{len(jobs)} streams  {time.time() - t0:.0f}s', flush=True)
    wall = time.time() - t0

    # aggregate
    tot = collections.Counter()
    lm, cm, cbp = collections.Counter(), collections.Counter(), collections.Counter()
    sizes, qps, imgs = collections.Counter(), collections.Counter(), set()
    cov = {}
    forced = collections.Counter()
    for r in results:
        st, j = r['stats'], r['job']
        tot['streams'] += 1
        tot['frames'] += st['frames']
        tot['mbs'] += st['mbs']
        tot['pcm'] += st['pcm']
        tot['deblock_frames'] = tot.get('deblock_frames', 0) + st.get('deblock_frames', 0)
        tot['range_bad'] += len(st['range_bad'])
        tot['plane_zero_res'] += st['plane_zero_res']
        tot['bytes'] += r['bytes']
        tot['cpu_enc_s'] += r['t_enc']
        tot['cpu_dec_s'] += r['t_dec']
        if r['mismatch']:
            tot['mismatching_streams'] += 1
        lm.update(st['lmode']); cm.update(st['cmode']); cbp.update(st['cbp'])
        sizes[f"{j['W']}x{j['H']}"] += st['frames']
        qps[j['qp']] += st['frames']
        imgs.update(j.get('images', [j.get('seq', '')]))
        if j.get('tag') == 'forced':
            forced['frames'] += st['frames']
            forced['mbs'] += st['forced_total']
            forced['forced_mode_used'] += st['forced_ok']
            forced[f'combo_L{LUMA_MODES[j["force"][0]]}_C{CHROMA_MODES[j["force"][1]]}'] += st['frames']
        merge(cov, r['cov'])
    covs = summarize_cov({k: (v if isinstance(v, (int, float)) else collections.Counter(v)) for k, v in cov.items()}) \
        if cov else {}

    checks = {
        'frames>=300': tot['frames'] >= 300 or args.quick,
        'all_jobs_ran': len(results) == len(jobs),
        'zero_mismatch': fail is None and tot['mismatching_streams'] == 0,
        'range_ok_all_mbs': tot['range_bad'] == 0,
        'level_reparse_ok': covs.get('level_decode_errors', 1) == 0,
        'required_qps_covered': all(q in qps for q in REQUIRED_QPS),
        'sizes_16x16_and_640x480': '16x16' in sizes and '640x480' in sizes,
        'all_images_covered': set(ti.all_names()) <= imgs,
    }
    passed = all(checks.values())
    report = {
        'gate': 'golden vs FFmpeg oracle', 'mode': 'quick' if args.quick else 'full',
        'passed': passed, 'checks': checks, 'wall_s': round(wall, 1), 'workers': args.jobs,
        'totals': {k: (round(v, 1) if isinstance(v, float) else v) for k, v in tot.items()},
        'frames_by_size': dict(sizes), 'frames_by_qp': {str(k): v for k, v in sorted(qps.items())},
        'images': sorted(imgs),
        'luma_mode_hist': dict(lm), 'chroma_mode_hist': dict(cm),
        'cbp_hist(luma15,chroma)': dict(cbp),
        'forced_mode_subtest': dict(forced),
        'cavlc_coverage': covs,
        'ffmpeg': {'pyav': __import__('av').__version__},
        'first_failure': fail and {'job': fail['job'], 'mismatch': fail['mismatch'],
                                   'range_bad': fail['stats']['range_bad'][:10]},
    }
    tag = '_quick' if args.quick else ''
    with open(os.path.join(REPORTS, f'gate_golden_oracle{tag}.json'), 'w') as fh:
        json.dump(report, fh, indent=1, default=str)
    write_md(report, os.path.join(REPORTS, f'gate_golden_oracle{tag}.md'))
    print(f"GATE golden-vs-FFmpeg: {'PASS' if passed else 'FAIL'}  frames={tot['frames']} deblocked={tot['deblock_frames']} "
          f"streams={tot['streams']} MBs={tot['mbs']} mismatching_streams={tot['mismatching_streams']} "
          f"PCM={tot['pcm']} range_bad={tot['range_bad']} wall={wall:.0f}s")
    for k, v in checks.items():
        if not v:
            print('  check failed:', k)
    return 0 if passed else 1


def write_md(r, fn):
    t = r['totals']
    L = [f"# GATE: golden vs FFmpeg oracle ({r['mode']})", '',
         f"**Result: {'PASS' if r['passed'] else 'FAIL'}**  (wall {r['wall_s']} s on {r['workers']} workers, "
         f"PyAV {r['ffmpeg']['pyav']})", '',
         '| metric | value |', '|---|---|']
    for k in ('streams', 'frames', 'mbs', 'mismatching_streams', 'range_bad', 'pcm', 'plane_zero_res', 'bytes',
              'cpu_enc_s', 'cpu_dec_s'):
        L.append(f'| {k} | {t.get(k, 0)} |')
    L += ['', '## Checks', ''] + [f"- {'OK ' if v else 'FAIL'} {k}" for k, v in r['checks'].items()]
    if r['first_failure']:
        L += ['', '## First failure', '', '```', json.dumps(r['first_failure'], indent=1, default=str), '```']
    L += ['', '## Coverage of content', '',
          'Frames by size: ' + ', '.join(f'{k}: {v}' for k, v in r['frames_by_size'].items()), '',
          'Frames by QP: ' + ', '.join(f'{k}: {v}' for k, v in r['frames_by_qp'].items()), '',
          'Images: ' + ', '.join(r['images']), '',
          '## Mode histograms (non-PCM MBs, all streams incl. forced sub-test)', '',
          'Luma I16x16: ' + ', '.join(f'{k}: {v}' for k, v in r['luma_mode_hist'].items()), '',
          'Chroma: ' + ', '.join(f'{k}: {v}' for k, v in r['chroma_mode_hist'].items()), '',
          'CBP (luma 0/15, chroma 0/1/2): ' + ', '.join(f'{k}: {v}' for k, v in sorted(r['cbp_hist(luma15,chroma)'].items())),
          '', '## Forced-mode sub-test', '',
          'Every luma x chroma intra mode combination forced from outside (other modes reported unavailable '
          'whenever the forced one is available); all decoded bit-exactly by FFmpeg.', '',
          ', '.join(f'{k}: {v}' for k, v in r['forced_mode_subtest'].items()), '',
          '## CAVLC syntax coverage', '']
    c = r['cavlc_coverage']
    if c:
        L += ['| table | hit / possible | hit / possible (TotalCoeff<=15, i.e. reachable by AC blocks) |',
              '|---|---|---|']
        for k, v in c['coeff_token'].items():
            L.append(f"| coeff_token {k} | {v['hit']} / {v['possible']} | {v['hit_total<=15']} / {v['possible_total<=15']} |")
        for k in ('total_zeros', 'chroma_dc_total_zeros', 'run_before'):
            L.append(f"| {k} | {c[k]['hit']} / {c[k]['possible']} | |")
        L += ['', 'Missing entries:', '']
        for k, v in c['coeff_token'].items():
            if v['missing']:
                L.append(f"- coeff_token {k}: {', '.join(v['missing'])}")
        for k in ('total_zeros', 'chroma_dc_total_zeros', 'run_before'):
            if c[k]['missing']:
                L.append(f"- {k}: {', '.join(c[k]['missing'])}")
        L += ['', f"level_prefix histogram: {c['level_prefix_hist']}", '',
              f"level_prefix 14 escapes (suffixLength 0): {c['level_prefix14_escape_sl0']}", '',
              f"level_prefix 15 escapes: suffixLength 0: {c['level_prefix15_escape_sl0']}, "
              f"suffixLength>0: {c['level_prefix15_escape_sl>0']} (by suffixLength {c['level_prefix15_by_suffix_len']})", '',
              f"suffixLength histogram (per coded level): {c['suffix_len_hist']}", '',
              f"independent level re-parse errors: {c['level_decode_errors']}", '',
              f"blocks coded: {c['blocks']}"]
    with open(fn, 'w') as fh:
        fh.write('\n'.join(L) + '\n')


if __name__ == '__main__':
    sys.exit(main())
