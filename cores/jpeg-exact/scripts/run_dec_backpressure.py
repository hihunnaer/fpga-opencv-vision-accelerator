#!/usr/bin/env python3
"""Decoder back-pressure sweep: a few cases (gray / 4:4:4 / 4:2:0 at 641x479 and small sizes) x seeds x
output TREADY profiles {10, 50, bursty} x input TVALID gaps {0, 20, 50} -> pixels must equal the
Pillow reference exactly (plus the usual protocol / register checks of run_dec_cases.py).

  python scripts/run_dec_backpressure.py [--seeds 5] [--jobs 4] [--small-only] [--profiles 10,50,bursty]
         [--gaps 0,20,50] [--harness EXE] [--report-dir DIR] [--run-dir DIR]

Report reports/dec_backpressure.json; per-run artefacts in build/dec_backpressure/. Exit 1 on any failure.
"""
import argparse
import json
import multiprocessing as mp
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import dec_cases as DC  # noqa: E402
import run_dec_cases as RD  # noqa: E402

CASES = ['pil_gray_astronaut_641x479_q50', 'pil_444_noise_641x479_q50', 'pil_420_china_641x479_q50',
         'pil_gray_noise_33x31_q90_opt', 'pil_444_noise_33x31_q90_opt', 'pil_420_noise_33x31_q90_opt',
         'pil_420_noise_31x17_q25_opt', 'pil_420_noise_16x16_q1_opt', 'pil_420_noise_1023x33_q90_opt']


def run_one(job):
    case, profile, seed, gap, harness, run_dir = job
    name = case['name']
    rdir = os.path.join(run_dir, name, f'{profile}_g{gap}_s{seed}')
    os.makedirs(rdir, exist_ok=True)
    jpg = RD.case_jpg(name)
    L = [f'# backpressure {name}'] + RD.setup_lines(0) + [RD.file_line(jpg, RD.fmt_for(case['mode'])), 'WAIT_IDLE']
    L += RD.readback_lines()
    script = os.path.join(rdir, 'script.txt')
    with open(script, 'w') as f:
        f.write('\n'.join(L) + '\n')
    ref = RD.case_ref(name)
    px = case['w'] * case['h']
    res, regs = RD.run_dec(script, rdir, seed=seed, profile=profile, gap=gap, harness=harness,
                           max_cycles=RD.max_cycles_for(px, os.path.getsize(jpg), profile), timeout=4 * 3600)
    d = RD.pixel_diff(RD.read_frame(rdir, 0), ref)
    errs = list(res.get('errors', []))
    if res.get('rc') != 0 and not errs:
        errs.append(f"harness rc={res.get('rc')}")
    if len(res.get('frames', [])) != 1:
        errs.append(f"expected 1 frame, got {len(res.get('frames', []))}")
    if d is not None:
        errs.append('pixel mismatch: ' + RD.diff_str(d))
    st = regs.get('STATUS')
    if st is None or st & (RD.STATUS_ERR_MASK | RD.STATUS_BUSY):
        errs.append(RD.status_str(st) + f" ERRCODE={regs.get('ERRCODE')}")
    if regs.get('FRAMES') != 1:
        errs.append(f"FRAMES={regs.get('FRAMES')}")
    return dict(case=name, mode=case['mode'], size=f"{case['w']}x{case['h']}", profile=profile, gap=gap, seed=seed,
                match=not errs, first_diff=RD.diff_str(d), errors=errs, cycles=regs.get('CYCLES'),
                harness_cycles=res.get('cycles'), s_stall_cycles=res.get('stall_cycles'),
                m_stall_cycles=res.get('m_stall_cycles'), wall_s=res.get('wall_s'),
                repro=f"{harness} {script} {rdir} --seed {seed} --tready {profile} --tvalid-gap {gap}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--seeds', type=int, default=5)
    ap.add_argument('--jobs', type=int, default=4)
    ap.add_argument('--profiles', default='10,50,bursty')
    ap.add_argument('--gaps', default='0,20,50')
    ap.add_argument('--small-only', action='store_true', help='skip the 641x479 / 1023x33 cases')
    RD.common_args(ap)
    args = ap.parse_args()
    RD.apply_common(args)
    run_dir = os.path.abspath(args.run_dir) if args.run_dir else os.path.join(RD.ROOT, 'build', 'dec_backpressure')
    harness = args.harness or RD.HARNESS
    RD.check_harness(harness)
    allc = {c['name']: c for c in DC.case_list()}
    cases = [allc[n] for n in CASES]
    if args.small_only:
        cases = [c for c in cases if c['w'] * c['h'] <= 64 * 64]
    profiles = [p for p in args.profiles.replace(',', ' ').split() if p]
    gaps = [int(g) for g in args.gaps.replace(',', ' ').split() if g]
    jobs = [(c, p, s, g, harness, run_dir) for c in cases for p in profiles for g in gaps
            for s in range(1, args.seeds + 1)]
    jobs.sort(key=lambda j: -j[0]['w'] * j[0]['h'] * (1 if j[0]['mode'] == 'gray' else 3))
    print(f'{len(cases)} cases, {len(jobs)} runs, {args.jobs} jobs', flush=True)
    t0 = time.time()
    rows = []
    with mp.Pool(args.jobs) as pool:
        for i, r in enumerate(pool.imap_unordered(run_one, jobs), 1):
            rows.append(r)
            print(f"[{i}/{len(jobs)}] {'ok  ' if r['match'] else 'FAIL'} {r['case']} {r['profile']} gap{r['gap']} "
                  f"s{r['seed']} {r['wall_s']}s" + ('' if r['match'] else '  ' + '; '.join(r['errors'])[:300]),
                  flush=True)
    rows.sort(key=lambda r: (CASES.index(r['case']), r['profile'], r['gap'], r['seed']))
    fails = [r for r in rows if not r['match']]
    by = {}
    for r in rows:
        b = by.setdefault(f"{r['case']}", dict(run=0, matched=0))
        b['run'] += 1
        b['matched'] += r['match']
    res = dict(runs=len(rows), matched=len(rows) - len(fails), profiles=profiles, gaps=gaps, seeds=args.seeds,
               by_case=by, failures=[dict(case=r['case'], profile=r['profile'], gap=r['gap'], seed=r['seed'],
                                         errors=r['errors'], repro=r['repro']) for r in fails],
               rows=rows, wall_seconds=round(time.time() - t0, 1))
    os.makedirs(RD.REPORTS, exist_ok=True)
    with open(os.path.join(RD.REPORTS, 'dec_backpressure.json'), 'w') as f:
        json.dump(res, f, indent=1)
    print(f"{res['matched']}/{res['runs']} back-pressure runs pixel-exact in {res['wall_seconds']}s -> "
          f"{RD.REPORTS}/dec_backpressure.json")
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
