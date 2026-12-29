#!/usr/bin/env python3
"""Frame-protocol / error-injection tests for jpeg_enc_top (docs/spec.md section 3).

Each scenario programs the core, streams one or more corrupted frames (harness
`FRAME <img> ERR <kind> <index>`) followed back-to-back by a good frame of the same
geometry, waits for idle and checks:
  * the sticky STATUS error bits equal exactly the injected kinds
    (bit8 short/early-EOL, bit9 long/late-EOL, bit10 missing-SOF, bit11 mid-frame-SOF)
  * ERRORS increments by the number of injected errors, FRAMES by the number of files
  * one file per frame that produces output (nosof frames produce none), each with
    exactly one TLAST on its final FF D9 (harness protocol checks), and the
    error-terminated file carries the correct header
  * the file after the error is byte-identical to Pillow; BYTES_OUT == its length
  * STATUS W1C: writing 0 leaves the bits set, writing the bits clears them.

  python scripts/run_protocol.py [--build] [--jobs 4] [--name SUBSTR]
Writes reports/protocol.json and reports/protocol.md; exit 1 on failure.
"""
import argparse
import json
import multiprocessing as mp
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, 'golden'))

import jpeg_ref as jr  # noqa: E402
import cases as C  # noqa: E402
import pillow_ref as P  # noqa: E402
import run_cases as RC  # noqa: E402

BIT = dict(short=1 << 8, long=1 << 9, nosof=1 << 10, midsof=1 << 11, trunc=1 << 11)
OUT_DIR = os.path.join(ROOT, 'build', 'protocol')

# name, content(good), w, h, colour, q, [(kind, index), ...] error frames, TREADY profile, seed
SCENARIOS = [
    # trunc = the frame stops after <index> pixels and the next frame's SOF arrives mid-frame
    # (mid-frame-SOF error; the held SOF pixel starts the next frame after the fill)
    ('midsof_trunc_gray_64x64', 'camera', 64, 64, False, 75, [('trunc', 1000)], '100', 1),
    ('midsof_trunc_c444_17x23', 'coffee', 17, 23, True, 90, [('trunc', 5 * 17 + 3)], '50', 2),
    ('midsof_trunc_gray_9x1_lastpx', 'moon', 9, 1, False, 50, [('trunc', 8)], 'bursty', 3),
    ('midsof_trunc_gray_17x23_10lines', 'text', 17, 23, False, 60, [('trunc', 10 * 17)], '10', 13),
    ('short_gray_101x77', 'text', 101, 77, False, 50, [('short', 40 * 101 + 10)], '90', 4),
    ('short_c444_33x9_lastline', 'astronaut', 33, 9, True, 75, [('short', 8 * 33 + 5)], '10', 5),
    ('short_gray_7x5_firstpx', 'coins', 7, 5, False, 25, [('short', 0)], 'bursty', 6),
    ('long_gray_17x23', 'page', 17, 23, False, 95, [('long', 3 * 17)], '100', 7),
    ('long_c444_64x64_lastpx', 'chelsea', 64, 64, True, 50, [('long', 64 * 64 - 1)], 'bursty', 8),
    ('long_gray_1x8_w1', 'camera', 1, 8, False, 75, [('long', 2)], '50', 9),
    ('nosof_gray_8x8', 'camera', 8, 8, False, 75, [('nosof', 0)], '100', 10),
    ('nosof_c444_40x24', 'rocket', 40, 24, True, 25, [('nosof', 0)], 'bursty', 11),
    ('multi_midsof_short_long_c444_16x16', 'china', 16, 16, True, 85,
     [('trunc', 100), ('short', 17), ('long', 200)], '90', 12),
]


def special_script(name, w, h, color, qt, good_p):
    """Scenarios that need register writes between/inside frames."""
    L = [f'# {name}'] + RC.config_lines(w, h, color, qt)
    L += ['W 0x20 0x1F00', 'R 0x20 STATUS0', 'R 0x34 ERRORS0', 'R 0x30 FRAMES0']
    if name.startswith('badcfg'):
        # WIDTH out of range (2049): the frame is refused, STATUS bit12, no output file
        L += ['W 0x0C 2049', f'FRAME {good_p}', 'WAIT_IDLE', 'R 0x20 STATUS_BAD', 'R 0x30 FRAMES_BAD',
              f'W 0x0C {w}', f'FRAME {good_p}', 'WAIT_IDLE']
    else:
        # soft reset requested while the first frame streams: it is deferred until that
        # file's TLAST, then clears counters and sticky bits; both files must match Pillow
        L += [f'FRAME {good_p}', 'W 0x08 0x' + ('7' if color else '3'), 'WAIT_IDLE',
              'R 0x30 FRAMES_SR', f'FRAME {good_p}', 'WAIT_IDLE']
    L += ['R 0x20 STATUS1', 'R 0x34 ERRORS1', 'R 0x30 FRAMES1', 'R 0x24 BYTES_OUT']
    return L


SPECIAL = [
    ('badcfg_width2049_gray_17x23', 'camera', 17, 23, False, 75, 'bursty', 21),
    ('softreset_midframe_gray_64x64', 'camera', 64, 64, False, 75, '10', 22),
    ('softreset_midframe_c444_40x24', 'coffee', 40, 24, True, 90, 'bursty', 23),
]


def run_special(sc):
    name, content, w, h, color, q, profile, seed = sc
    d = os.path.join(OUT_DIR, name)
    os.makedirs(d, exist_ok=True)
    qt = [jr.quality_table(q), jr.quality_table(q, True)]
    good = C.make_image(content, w, h, color)
    good_p = os.path.join(d, 'good' + ('.ppm' if color else '.pgm'))
    RC.write_pnm(good_p, good)
    script = os.path.join(d, 'script.txt')
    with open(script, 'w') as f:
        f.write('\n'.join(special_script(name, w, h, color, qt, good_p)) + '\n')
    cov = os.path.join(COV_DIR, name + '.dat') if COV_DIR else None
    res, regs = RC.run_harness(script, d, seed, profile, 20, coverage=cov, timeout=3600)
    g = lambda k: regs.get(k, -1)  # noqa: E731
    checks = {}

    def chk(k, ok, detail=''):
        checks[k] = dict(ok=bool(ok), detail=detail)
    pil = P.pillow_jpeg(good, dict(q=q, qt=qt))
    files = [open(os.path.join(d, f'out_{i}.jpg'), 'rb').read() for i in range(res.get('files') or 0)]
    chk('harness_protocol', res.get('rc') == 0 and not res.get('errors'), '; '.join(res.get('errors', [])))
    if name.startswith('badcfg'):
        chk('file_count', len(files) == 1, f'files={len(files)} expected 1 (bad frame refused)')
        chk('badcfg_bit', g('STATUS_BAD') & 0x1000 != 0, f"STATUS=0x{g('STATUS_BAD') & 0xFFFFFFFF:X}")
        chk('no_frame_for_bad', g('FRAMES_BAD') - g('FRAMES0') == 0, f"FRAMES {g('FRAMES0')}->{g('FRAMES_BAD')}")
        chk('errors_increment', g('ERRORS1') - g('ERRORS0') == 1, f"ERRORS {g('ERRORS0')}->{g('ERRORS1')}")
    else:
        chk('file_count', len(files) == 2, f'files={len(files)} expected 2')
        chk('counters_cleared_by_soft_reset', g('FRAMES_SR') == 0 and g('FRAMES1') == 1,
            f"FRAMES after reset {g('FRAMES_SR')}, after 2nd frame {g('FRAMES1')}")
        chk('sticky_clear', g('STATUS1') & 0x1F00 == 0, f"STATUS1=0x{g('STATUS1') & 0xFFFFFFFF:X}")
    chk('all_files_match_pillow', files and all(f == pil for f in files),
        f'{sum(f == pil for f in files)}/{len(files)} files == Pillow')
    chk('bytes_out', g('BYTES_OUT') == len(pil), f"BYTES_OUT={g('BYTES_OUT')}")
    return dict(name=name, size=f'{w}x{h}', mode='444' if color else 'gray', q=q,
                errors_injected=['WIDTH=2049' if name.startswith('badcfg') else 'soft reset mid-frame'],
                profile=profile, seed=seed, pass_=all(c['ok'] for c in checks.values()), checks=checks,
                files=res.get('file_bytes'), regs=regs, cycles=res.get('cycles'))


def run_any(sc):
    return run_special(sc) if len(sc) == 8 else run_scenario(sc)


def run_scenario(sc):
    name, content, w, h, color, q, errs, profile, seed = sc
    d = os.path.join(OUT_DIR, name)
    os.makedirs(d, exist_ok=True)
    qt = [jr.quality_table(q), jr.quality_table(q, True)]
    case = dict(q=q, qt=qt)
    ext = '.ppm' if color else '.pgm'
    good = C.make_image(content, w, h, color)
    bad = C.make_image('noise', w, h, color, seed=seed)
    good_p, bad_p = os.path.join(d, 'good' + ext), os.path.join(d, 'bad' + ext)
    RC.write_pnm(good_p, good)
    RC.write_pnm(bad_p, bad)
    exp_bits = 0
    for k, _ in errs:
        exp_bits |= BIT[k]

    L = [f'# {name}'] + RC.config_lines(w, h, color, qt)
    L += ['W 0x20 0x1F00   # clear stale sticky bits', 'R 0x20 STATUS0', 'R 0x34 ERRORS0', 'R 0x30 FRAMES0']
    for k, i in errs:
        L.append(f'FRAME {bad_p} ERR {k} {i}')
    L += [f'FRAME {good_p}', 'WAIT_IDLE',
          'R 0x20 STATUS1', 'R 0x34 ERRORS1', 'R 0x30 FRAMES1', 'R 0x24 BYTES_OUT',
          'W 0x20 0x0   # W1C with zero: no change', 'R 0x20 STATUS2',
          f'W 0x20 0x{exp_bits:X}   # W1C the injected bits', 'R 0x20 STATUS3']
    script = os.path.join(d, 'script.txt')
    with open(script, 'w') as f:
        f.write('\n'.join(L) + '\n')
    cov = os.path.join(COV_DIR, name + '.dat') if COV_DIR else None
    res, regs = RC.run_harness(script, d, seed, profile, 20, coverage=cov, timeout=3600)

    checks = {}

    def chk(k, ok, detail=''):
        checks[k] = dict(ok=bool(ok), detail=detail)

    n_files_exp = sum(k != 'nosof' for k, _ in errs) + 1
    chk('harness_protocol', res.get('rc') == 0 and not res.get('errors'), '; '.join(res.get('errors', [])))
    chk('file_count', res.get('files') == n_files_exp, f"files={res.get('files')} expected {n_files_exp}")
    g = lambda k: regs.get(k, -1)  # noqa: E731
    chk('status0_clear', g('STATUS0') & 0x1F00 == 0, f"STATUS0=0x{g('STATUS0') & 0xFFFFFFFF:X}")
    chk('sticky_bits', g('STATUS1') & 0x1F00 == exp_bits,
        f"STATUS1=0x{g('STATUS1') & 0xFFFFFFFF:X} expected bits 0x{exp_bits:X}")
    chk('not_busy', g('STATUS1') & 1 == 0, f"STATUS1=0x{g('STATUS1') & 0xFFFFFFFF:X}")
    chk('errors_increment', g('ERRORS1') - g('ERRORS0') == len(errs),
        f"ERRORS {g('ERRORS0')} -> {g('ERRORS1')} (expected +{len(errs)})")
    chk('frames_increment', g('FRAMES1') - g('FRAMES0') == n_files_exp,
        f"FRAMES {g('FRAMES0')} -> {g('FRAMES1')} (expected +{n_files_exp})")
    chk('w1c_zero_keeps', g('STATUS2') & 0x1F00 == exp_bits, f"STATUS2=0x{g('STATUS2') & 0xFFFFFFFF:X}")
    chk('w1c_clears', g('STATUS3') & 0x1F00 == 0, f"STATUS3=0x{g('STATUS3') & 0xFFFFFFFF:X}")

    pil = P.pillow_jpeg(good, case)
    hdr_len = next(off for m, L_, p, off in P.parse_markers(pil) if m == 'SCAN')
    files = [open(os.path.join(d, f'out_{i}.jpg'), 'rb').read() for i in range(res.get('files') or 0)]
    if files:
        last = files[-1]
        k = RC.first_diff(last, pil)
        chk('good_frame_matches_pillow', last == pil,
            '' if k is None else f'first diff byte {k} in {P.segment_of(pil, k)} '
                                 f'(rtl {len(last)} B, pillow {len(pil)} B)')
        chk('bytes_out', g('BYTES_OUT') == len(last), f"BYTES_OUT={g('BYTES_OUT')} file={len(last)}")
        bad_files = files[:-1]
        hdr_ok = all(f[:hdr_len] == pil[:hdr_len] for f in bad_files)
        chk('error_file_header', hdr_ok, f'{len(bad_files)} error-terminated file(s), header {hdr_len} B')
        chk('one_tlast_per_file', all(f[-2:] == b'\xff\xd9' for f in files),
            'each file closed by a single TLAST on FF D9 (harness-enforced)')
    else:
        chk('good_frame_matches_pillow', False, 'no output file')
    ok = all(c['ok'] for c in checks.values())
    return dict(name=name, size=f'{w}x{h}', mode='444' if color else 'gray', q=q,
                errors_injected=[f'{k}@{i}' for k, i in errs], profile=profile, seed=seed,
                pass_=ok, checks=checks, files=res.get('file_bytes'), regs=regs,
                cycles=res.get('cycles'))


COV_DIR = None
PFX = ''


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--build', action='store_true')
    ap.add_argument('--jobs', type=int, default=4)
    ap.add_argument('--name', help='scenario-name substring')
    ap.add_argument('--coverage', metavar='DIR', help='use the coverage build; write .dat files to DIR')
    ap.add_argument('--report-prefix', default='')
    args = ap.parse_args()
    global COV_DIR, PFX
    PFX = args.report_prefix
    if args.coverage:
        COV_DIR = os.path.abspath(args.coverage)
        os.makedirs(COV_DIR, exist_ok=True)
        subprocess.run(['make', '-C', os.path.join(ROOT, 'tb', 'verilator'), 'coverage'], check=True)
    if args.build:
        subprocess.run(['make', '-C', os.path.join(ROOT, 'tb', 'verilator')], check=True)
    if not COV_DIR and not os.path.exists(RC.HARNESS):
        sys.exit(f'{RC.HARNESS} missing: run with --build')
    scs = [s for s in SCENARIOS + SPECIAL if not args.name or args.name in s[0]]
    with mp.Pool(args.jobs) as pool:
        results = pool.map(run_any, scs)
    os.makedirs(RC.REPORTS, exist_ok=True)
    with open(os.path.join(RC.REPORTS, PFX + 'protocol.json'), 'w') as f:
        json.dump(dict(pass_=all(r['pass_'] for r in results), scenarios=results), f, indent=1)
    md = ['# Frame-protocol / error-injection tests', '',
          'STATUS bits: 8 early-EOL (short), 9 late-EOL (long), 10 missing-SOF, 11 mid-frame-SOF, 12 WIDTH/HEIGHT out of range. '
          'Each error frame is followed back-to-back by a good frame that must match Pillow.', '',
          '| scenario | size | mode | q | injected | profile | seed | files (bytes) | result | failed checks |',
          '|---|---|---|---|---|---|---|---|---|---|']
    for r in results:
        bad = [f"{k}: {v['detail']}" for k, v in r['checks'].items() if not v['ok']]
        md.append(f"| {r['name']} | {r['size']} | {r['mode']} | {r['q']} | {', '.join(r['errors_injected'])} | "
                  f"{r['profile']} | {r['seed']} | {r['files']} | {'PASS' if r['pass_'] else '**FAIL**'} | "
                  f"{'<br>'.join(bad)} |")
    n = sum(r['pass_'] for r in results)
    md += ['', f'{n}/{len(results)} scenarios pass.']
    with open(os.path.join(RC.REPORTS, PFX + 'protocol.md'), 'w') as f:
        f.write('\n'.join(md) + '\n')
    for r in results:
        bad = [f"{k}: {v['detail']}" for k, v in r['checks'].items() if not v['ok']]
        print(f"{'PASS' if r['pass_'] else 'FAIL'} {r['name']}" + ('' if r['pass_'] else '  ' + ' | '.join(bad)))
    print(f'{n}/{len(results)} scenarios pass -> reports/protocol.{{json,md}}')
    sys.exit(0 if n == len(results) else 1)


if __name__ == '__main__':
    main()
