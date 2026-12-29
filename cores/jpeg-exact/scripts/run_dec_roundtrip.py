#!/usr/bin/env python3
"""Encoder -> decoder round trip, RTL only.

For a deterministic spread of encoder cases (scripts/cases.py; every group: gray, 4:4:4, 4:2:0,
random-table groups, odd sizes and 1x1; w*h <= 640*480), run the ENCODER harness
(build/verilator/Vjpeg_enc_top via run_cases.py helpers), take its out_0.jpg, stream exactly those
bytes through the DECODER harness and require decoder pixels == np.asarray(PIL.Image.open(bytes)).

  python scripts/run_dec_roundtrip.py [--per-group 5] [--max-pixels N] [--name SUBSTR] [--jobs 4]
         [--harness DEC_EXE] [--enc-harness ENC_EXE] [--report-dir DIR] [--run-dir DIR]

Reports reports/dec_roundtrip.{json,md}; per-run artefacts in build/dec_roundtrip/<case>/.
Exit 1 on any failure.
"""
import argparse
import hashlib
import io
import json
import multiprocessing as mp
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402
import cases as C  # noqa: E402
import run_cases as RC  # noqa: E402
import run_dec_cases as RD  # noqa: E402

DEC_PROFILES = ['100', 'bursty', '50', '90', '10']
RUN_DIR = os.path.join(RD.ROOT, 'build', 'dec_roundtrip')


def mode_of(c):
    return ('420' if c.get('sub') == '420' else '444') if c['color'] else 'gray'


def select(per_group, max_px):
    out = []
    groups = {}
    for c in C.case_list():
        if c['w'] * c['h'] <= max_px:
            groups.setdefault(c['group'], []).append(c)
    for g, cs in groups.items():
        cs = sorted(cs, key=lambda c: (c['w'] * c['h'], c['name']))
        n = len(cs)
        idx = sorted({round(i * (n - 1) / max(1, per_group - 1)) for i in range(per_group)})
        pick = [cs[i] for i in idx]
        # make sure every group has an odd-sized case
        if not any(c['w'] % 2 or c['h'] % 2 for c in pick):
            odd = [c for c in cs if (c['w'] % 2 or c['h'] % 2) and c not in pick]
            if odd:
                pick.append(odd[len(odd) // 2])
        out += pick
    return out


def run_one(job):
    case, k, gap, dec_exe, enc_exe, run_dir = job
    name = case['name']
    rdir = os.path.join(run_dir, name)
    edir, ddir = os.path.join(rdir, 'enc'), os.path.join(rdir, 'dec')
    os.makedirs(edir, exist_ok=True)
    img_path = RC.ensure_image(case)
    escript = os.path.join(edir, 'script.txt')
    with open(escript, 'w') as f:
        f.write(RC.case_script(case, img_path))
    eprof = ['100', 'bursty'][k % 2]
    eres, eregs = RC.run_harness(escript, edir, seed=1, profile=eprof, gap=gap, harness=enc_exe,
                                 timeout=4 * 3600)
    row = dict(case=name, group=case['group'], mode=mode_of(case), size=f"{case['w']}x{case['h']}",
               tag=case['tag'], enc_profile=eprof, errors=[])
    jpg = os.path.join(edir, 'out_0.jpg')
    if eres.get('rc') != 0 or not os.path.exists(jpg):
        row['errors'].append('encoder run failed: ' + '; '.join(eres.get('errors', []))[:300])
        row['match'] = False
        return row
    data = open(jpg, 'rb').read()
    row['jpg_bytes'] = len(data)
    row['jpg_sha256'] = hashlib.sha256(data).hexdigest()
    gold = os.path.join(RC.GOLD_DIR, name + '.jpg')
    row['enc_equals_golden'] = os.path.exists(gold) and open(gold, 'rb').read() == data
    ref = np.asarray(Image.open(io.BytesIO(data)))
    dprof = DEC_PROFILES[k % len(DEC_PROFILES)]
    row['dec_profile'] = dprof
    os.makedirs(ddir, exist_ok=True)
    dscript = os.path.join(ddir, 'script.txt')
    L = [f'# round trip {name}'] + RD.setup_lines(0) + [RD.file_line(jpg, RD.fmt_for(row['mode'])), 'WAIT_IDLE']
    L += RD.readback_lines()
    with open(dscript, 'w') as f:
        f.write('\n'.join(L) + '\n')
    px = case['w'] * case['h']
    dres, dregs = RD.run_dec(dscript, ddir, seed=1 + k, profile=dprof, gap=gap, harness=dec_exe,
                             max_cycles=RD.max_cycles_for(px, len(data), dprof), timeout=4 * 3600)
    rtl = RD.read_frame(ddir, 0)
    d = RD.pixel_diff(rtl, ref)
    errs = row['errors']
    errs += dres.get('errors', [])
    if dres.get('rc') != 0 and not dres.get('errors'):
        errs.append(f"decoder harness rc={dres.get('rc')}")
    if len(dres.get('frames', [])) != 1:
        errs.append(f"expected 1 decoded frame, got {len(dres.get('frames', []))}")
    if d is not None:
        errs.append('pixel mismatch: ' + RD.diff_str(d))
    st = dregs.get('STATUS')
    if st is None or st & (RD.STATUS_ERR_MASK | RD.STATUS_BUSY):
        errs.append(RD.status_str(st) + f" ERRCODE={dregs.get('ERRCODE')}")
    if dregs.get('FRAMES') != 1:
        errs.append(f"FRAMES={dregs.get('FRAMES')}")
    row.update(match=not errs, diff=d, first_diff=RD.diff_str(d), dec_cycles=dregs.get('CYCLES'),
               symbols=dregs.get('SYMBOLS'), scan_cycles=dregs.get('SCAN_CYCLES'),
               enc_cycles=eregs.get('CYCLES'), wall_s=round(eres.get('wall_s', 0) + dres.get('wall_s', 0), 2))
    return row


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--per-group', type=int, default=5)
    ap.add_argument('--max-pixels', type=int, default=640 * 480)
    ap.add_argument('--name', help='case-name substring')
    ap.add_argument('--jobs', type=int, default=4)
    ap.add_argument('--tvalid-gap', type=int, default=20)
    ap.add_argument('--enc-harness', default=RC.HARNESS)
    RD.common_args(ap)
    args = ap.parse_args()
    RD.apply_common(args)
    run_dir = os.path.abspath(args.run_dir) if args.run_dir else RUN_DIR
    dec_exe = args.harness or RD.HARNESS
    RD.check_harness(dec_exe)
    if not os.path.exists(args.enc_harness):
        sys.exit(f'{args.enc_harness} missing: make -C tb/verilator')
    cases = select(args.per_group, args.max_pixels)
    if args.name:
        cases = [c for c in cases if args.name in c['name']]
    if not cases:
        sys.exit('no cases selected')
    print(f'{len(cases)} round-trip cases, {args.jobs} jobs', flush=True)
    t0 = time.time()
    jobs = [(c, k, args.tvalid_gap, dec_exe, args.enc_harness, run_dir) for k, c in enumerate(cases)]
    rows = []
    with mp.Pool(args.jobs) as pool:
        for i, r in enumerate(pool.imap_unordered(run_one, jobs), 1):
            rows.append(r)
            print(f"[{i}/{len(jobs)}] {'ok  ' if r['match'] else 'FAIL'} {r['case']} {r['size']} {r['mode']} "
                  f"dec {r.get('dec_profile')}" + ('' if r['match'] else '  ' + '; '.join(r['errors'])), flush=True)
    order = {c['name']: i for i, c in enumerate(cases)}
    rows.sort(key=lambda r: order[r['case']])
    fails = [r for r in rows if not r['match']]
    by_mode = {}
    for r in rows:
        b = by_mode.setdefault(r['mode'], dict(run=0, matched=0))
        b['run'] += 1
        b['matched'] += r['match']
    res = dict(cases=len(rows), matched=len(rows) - len(fails), by_mode=by_mode,
               enc_equals_golden=sum(bool(r.get('enc_equals_golden')) for r in rows),
               sizes=sorted({r['size'] for r in rows}, key=lambda s: tuple(map(int, s.split('x')))),
               failures=[dict(case=r['case'], errors=r['errors'], diff=r.get('diff')) for r in fails],
               rows=rows, wall_seconds=round(time.time() - t0, 1))
    os.makedirs(RD.REPORTS, exist_ok=True)
    with open(os.path.join(RD.REPORTS, 'dec_roundtrip.json'), 'w') as f:
        json.dump(res, f, indent=1)
    md = ['# Encoder RTL -> decoder RTL round trip', '',
          'Encoder harness output (out_0.jpg) streamed into the decoder harness; reference = '
          'np.asarray(PIL.Image.open(those bytes)).', '',
          '| case | group | mode | size | q/table | jpg bytes | enc == golden | dec profile | match | first diff | '
          'dec cycles | symbols |', '|---|---|---|---|---|---|---|---|---|---|---|---|']
    for r in rows:
        md.append(f"| {r['case']} | {r['group']} | {r['mode']} | {r['size']} | {r['tag']} | {r.get('jpg_bytes')} | "
                  f"{'yes' if r.get('enc_equals_golden') else 'no'} | {r.get('dec_profile')} | "
                  f"{'yes' if r['match'] else '**NO**'} | {r.get('first_diff', '')} | {r.get('dec_cycles')} | "
                  f"{r.get('symbols')} |")
    md += ['', f"{res['matched']}/{res['cases']} round trips pixel-exact "
               + ' '.join(f"({m}: {v['matched']}/{v['run']})" for m, v in by_mode.items()) + '.']
    if fails:
        md += ['', '## Failures', ''] + [f"- {r['case']}: {'; '.join(r['errors'])}" for r in fails]
    with open(os.path.join(RD.REPORTS, 'dec_roundtrip.md'), 'w') as f:
        f.write('\n'.join(md) + '\n')
    print(f"{res['matched']}/{res['cases']} round trips match in {res['wall_seconds']}s -> "
          f"{RD.REPORTS}/dec_roundtrip.{{json,md}}")
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
