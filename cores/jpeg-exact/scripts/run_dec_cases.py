#!/usr/bin/env python3
"""Decoder RTL regression: every case of dec_cases.case_list() through the Verilator decoder
harness (tb/verilator/dec_harness.cpp), pixels compared exactly with data/dec/<case>.ref.npy
(Pillow decode, written by `python scripts/dec_golden_gate.py`).

  python scripts/run_dec_cases.py [--build] [--campaign full|quick] [--name SUBSTR]
         [--max-pixels N] [--profiles 100,90,50,10,bursty] [--seeds N] [--jobs 4]
         [--tvalid-gap P] [--report-prefix P] [--coverage DIR] [--harness EXE]

Campaign policy
  full  (default): every case at TREADY profiles 100 + bursty (seed 1); cases with
        w*h <= 64*64 additionally under all 5 profiles x 3 seeds.
  quick: cases with w*h <= 33*31 at 100 + bursty (seed 1).
--profiles / --seeds override the campaign's profile set / seed count. TVALID gap 20 % default.

Each run: soft reset, CTRL enable (OUTFMT 0 = RGB), FILE <case>.jpg FMT gray|rgb, WAIT_IDLE,
register readback. Pass = harness clean, frame_0 == ref exactly (shape and values), FRAMES == 1,
ERRORS == 0, STATUS without busy / error bits, WIDTH/HEIGHT == ref shape.
Reports: reports/<prefix>dec_pixel_table.{csv,md}, reports/<prefix>dec_sim_summary.json.
Per-run artefacts in build/dec_runs/<case>/<profile>_s<seed>/. Exit 1 on any mismatch.

The helpers (REG, script lines, run_dec, read_frame, pixel_diff) are shared with
run_dec_roundtrip.py, run_dec_corrupt.py and run_dec_backpressure.py.
"""
import argparse
import csv
import json
import multiprocessing as mp
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, 'golden'))

import numpy as np  # noqa: E402

PROFILES = ['100', '90', '50', '10', 'bursty']
STRESS_ORDER = ['10', 'bursty', '50', '90', '100']
HARNESS = os.path.join(ROOT, 'build', 'verilator_dec', 'Vjpeg_dec_top')
HARNESS_COV = os.path.join(ROOT, 'build', 'verilator_dec_cov', 'Vjpeg_dec_top')
DEC_DIR = os.path.join(ROOT, 'data', 'dec')
RUN_DIR = os.path.join(ROOT, 'build', 'dec_runs')
REPORTS = os.path.join(ROOT, 'reports')

# register map (docs/dec_spec.md section 2)
REG = dict(ID=0x00, VERSION=0x04, CTRL=0x08, WIDTH=0x0C, HEIGHT=0x10, FORMAT=0x14, STATUS=0x20,
           ERRCODE=0x24, SYMBOLS=0x28, CYCLES=0x2C, FRAMES=0x30, ERRORS=0x34, SCAN_CYCLES=0x38)
CTRL_EN, CTRL_SRST, CTRL_OUTFMT = 1, 2, 4
STATUS_BUSY = 0x1
STATUS_ERR_MASK = 0x1F00          # bits 8..12
STATUS_BITS = {8: 'unsupported', 9: 'syntax', 10: 'bad_huffman', 11: 'truncated', 12: 'coef_overflow'}
ERRCODE_BIT = {1: 9, 2: 8, 3: 9, 4: 10, 5: 11, 6: 12, 7: 10}
ERRCODE_NAME = {0: 'none', 1: 'no_soi', 2: 'unsupported', 3: 'syntax', 4: 'bad_huffman', 5: 'truncated',
                6: 'coef_overflow', 7: 'bad_huffman_table'}
READBACK = ['STATUS', 'ERRCODE', 'SYMBOLS', 'CYCLES', 'SCAN_CYCLES', 'FRAMES', 'ERRORS', 'WIDTH', 'HEIGHT',
            'FORMAT']


# --------------------------------------------------------------------------
# shared helpers
# --------------------------------------------------------------------------
def setup_lines(outfmt=0):
    return [f'W 0x{REG["CTRL"]:02X} 0x{CTRL_SRST:X}   # soft_reset',
            f'W 0x{REG["CTRL"]:02X} 0x{CTRL_EN | (CTRL_OUTFMT if outfmt else 0):X}   # enable, OUTFMT {outfmt}']


def readback_lines(names=READBACK, suffix=''):
    return [f'R 0x{REG[n]:02X} {n}{suffix}' for n in names]


def file_line(path, fmt, trunc=None, flip=None):
    s = f'FILE {path}'
    if trunc is not None:
        s += f' TRUNC {int(trunc)}'
    if flip is not None:
        s += f' FLIP {int(flip[0])} {int(flip[1])}'
    return s + f' FMT {fmt}'


def fmt_for(mode):
    return 'gray' if mode == 'gray' else 'rgb'


def case_jpg(name):
    return os.path.join(DEC_DIR, name + '.jpg')


def case_ref(name):
    return np.load(os.path.join(DEC_DIR, name + '.ref.npy'))


def max_cycles_for(pixels, nbytes, profile='100'):
    slow = {'10': 12, '50': 3, 'bursty': 3, '90': 2}.get(str(profile), 1)
    return int(5_000_000 + 200 * pixels * slow + 400 * nbytes)


def run_dec(script_path, outdir, seed=1, profile='100', gap=20, max_cycles=None, watchdog=200000,
            coverage=None, timeout=None, harness=None):
    if coverage is None and os.environ.get('DEC_COV_DIR'):      # coverage for every runner (dec_coverage.py)
        d = os.environ['DEC_COV_DIR']
        os.makedirs(d, exist_ok=True)
        coverage = os.path.join(d, f'run_{os.getpid()}_{time.time_ns()}.dat')
        harness = HARNESS_COV
    exe = harness or (HARNESS_COV if coverage else HARNESS)
    cmd = [exe, script_path, outdir, '--seed', str(seed), '--tready', str(profile), '--tvalid-gap', str(gap)]
    if max_cycles:
        cmd += ['--max-cycles', str(max_cycles)]
    if watchdog:
        cmd += ['--watchdog', str(watchdog)]
    if coverage:
        cmd += ['--coverage', coverage]
    os.makedirs(outdir, exist_ok=True)
    for f in os.listdir(outdir):
        if f.startswith(('frame_', 'in_')) or f in ('result.json', 'regs.json'):
            os.remove(os.path.join(outdir, f))
    t0 = time.time()
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        rc, log = p.returncode, p.stdout + p.stderr
    except subprocess.TimeoutExpired:
        rc, log = -1, 'wall-clock timeout'
    res, regs = {}, {}
    try:
        with open(os.path.join(outdir, 'result.json')) as f:
            res = json.load(f)
    except Exception as e:  # noqa
        res = dict(pass_=False, frames=[], files=[], errors=[f'no result.json ({e}); rc={rc}; {log[-500:]}'])
    try:
        with open(os.path.join(outdir, 'regs.json')) as f:
            regs = json.load(f)
    except Exception:  # noqa
        pass
    res['rc'] = rc
    res['wall_s'] = round(time.time() - t0, 2)
    return res, regs


def read_frame(outdir, n):
    """frame_<n>.raw -> uint8 array (h, w) for 1 byte/px or (h, w, 3); None if missing."""
    jp = os.path.join(outdir, f'frame_{n}.json')
    if not os.path.exists(jp):
        return None
    meta = json.load(open(jp))
    raw = np.fromfile(os.path.join(outdir, f'frame_{n}.raw'), np.uint8)
    w, h, b = meta['w'], meta['h'], meta['bytes_per_px']
    if w * h * b != raw.size:          # incomplete frame: return flat data
        return raw
    return raw.reshape((h, w) if b == 1 else (h, w, b))


def pixel_diff(rtl, ref):
    """None if equal, else a dict describing the first difference (raster order, then channel)."""
    if rtl is None:
        return dict(kind='no frame')
    if rtl.shape != ref.shape:
        return dict(kind='shape', rtl=list(rtl.shape), ref=list(ref.shape))
    ne = rtl != ref
    if not ne.any():
        return None
    idx = np.argwhere(ne)[0]
    y, x = int(idx[0]), int(idx[1])
    c = int(idx[2]) if ref.ndim == 3 else 0
    return dict(kind='pixel', x=x, y=y, ch=c, nch=3 if ref.ndim == 3 else 1, rtl=int(rtl[tuple(idx)]),
                ref=int(ref[tuple(idx)]), ndiff=int(ne.any(axis=2).sum() if ref.ndim == 3 else ne.sum()))


def diff_str(d, chans='RGB'):
    if d is None:
        return ''
    if d['kind'] == 'pixel':
        ch = f"ch={d['ch']}({chans[d['ch']]}) " if d.get('nch', 1) == 3 else ''
        return (f"first diff x={d['x']} y={d['y']} {ch}rtl={d['rtl']} ref={d['ref']} "
                f"({d['ndiff']} px differ)")
    if d['kind'] == 'shape':
        return f"shape rtl {d['rtl']} vs ref {d['ref']}"
    return d['kind']


def status_str(st):
    if st is None:
        return 'STATUS=?'
    bits = [n for b, n in STATUS_BITS.items() if st >> b & 1]
    return f'STATUS=0x{st:X}' + (f" ({','.join(bits)})" if bits else '') + (' busy' if st & 1 else '')


def common_args(ap):
    ap.add_argument('--harness', help='harness executable (default build/verilator_dec[_cov]/Vjpeg_dec_top)')
    ap.add_argument('--report-dir', default=REPORTS, help='report directory (default reports/)')
    ap.add_argument('--run-dir', default=None, help='per-run artefact directory (default build/dec_*)')


def apply_common(args):
    global REPORTS, RUN_DIR
    REPORTS = os.path.abspath(args.report_dir)
    if args.run_dir:
        RUN_DIR = os.path.abspath(args.run_dir)


def build(cov=False):
    cmd = ['make', '-C', os.path.join(ROOT, 'tb', 'verilator'), 'dec_cov' if cov else 'dec']
    print(' '.join(cmd), flush=True)
    subprocess.run(cmd, check=True)


def check_harness(exe):
    if not os.path.exists(exe):
        sys.exit(f'{exe} missing: run with --build (or make -C tb/verilator dec)')


def versions():
    import PIL
    import PIL.features
    return PIL.__version__, PIL.features.version('libjpeg_turbo')


# --------------------------------------------------------------------------
def qopt(c):
    if c['src'] == 'pil':
        return f"q{c['q']}{'/opt' if c['opt'] else ''}"
    if c['src'] == 'craft':
        return 'crafted'
    return 'enc:' + c['enc_case'].rsplit('_', 1)[-1]


def run_job(job):
    case, profile, seed, gap, cov_dir, harness = job
    name = case['name']
    rdir = os.path.join(RUN_DIR, name, f'{profile}_s{seed}')
    os.makedirs(rdir, exist_ok=True)
    script = os.path.join(rdir, 'script.txt')
    jpg = case_jpg(name)
    L = [f'# {name}'] + setup_lines(0) + [file_line(jpg, fmt_for(case['mode'])), 'WAIT_IDLE'] + readback_lines()
    with open(script, 'w') as f:
        f.write('\n'.join(L) + '\n')
    ref = case_ref(name)
    px = ref.shape[0] * ref.shape[1]
    cov = os.path.join(cov_dir, f'{name}_{profile}_s{seed}.dat') if cov_dir else None
    res, regs = run_dec(script, rdir, seed, profile, gap, coverage=cov, harness=harness,
                        max_cycles=max_cycles_for(px, os.path.getsize(jpg), profile), timeout=4 * 3600)
    rtl = read_frame(rdir, 0)
    d = pixel_diff(rtl, ref)
    errs = list(res.get('errors', []))
    if res.get('rc') != 0 and not errs:
        errs.append(f"harness rc={res.get('rc')}")
    nfr = len(res.get('frames', []))
    if nfr != 1:
        errs.append(f'expected 1 output frame, got {nfr}')
    if d is not None:
        errs.append('pixel mismatch: ' + diff_str(d))
    st = regs.get('STATUS')
    if st is None or st & (STATUS_ERR_MASK | STATUS_BUSY):
        errs.append(status_str(st) + f" ERRCODE={regs.get('ERRCODE')}")
    if regs.get('FRAMES') != 1:
        errs.append(f"FRAMES={regs.get('FRAMES')} != 1")
    if regs.get('ERRORS') != 0:
        errs.append(f"ERRORS={regs.get('ERRORS')} != 0")
    if (regs.get('WIDTH'), regs.get('HEIGHT')) != (ref.shape[1], ref.shape[0]):
        errs.append(f"WIDTH/HEIGHT={regs.get('WIDTH')}x{regs.get('HEIGHT')} != {ref.shape[1]}x{ref.shape[0]}")
    cyc, sym, scyc = regs.get('CYCLES'), regs.get('SYMBOLS'), regs.get('SCAN_CYCLES')
    return dict(case=name, src=case['src'], mode=case['mode'], size=f"{ref.shape[1]}x{ref.shape[0]}",
                qopt=qopt(case), opt=bool(case.get('opt')), profile=str(profile), seed=seed,
                match=not errs, first_diff=diff_str(d), diff=d, cycles=cyc, symbols=sym, scan_cycles=scyc,
                pixels=px, cycles_per_px=round(cyc / px, 3) if cyc else None,
                symbols_per_clk=round(sym / scyc, 4) if sym and scyc else None,
                harness_cycles=res.get('cycles'), errors='; '.join(errs), wall_s=res.get('wall_s'))


def _init_worker(run_dir):
    global RUN_DIR
    RUN_DIR = run_dir


def plan(cases, args):
    jobs = []
    for c in cases:
        px = c['w'] * c['h']
        ns = args.seeds or 1
        if args.profiles:
            runs = [(p, s) for p in args.profiles for s in range(1, ns + 1)]
        elif args.campaign == 'quick':
            runs = [(p, s) for p in ['100', 'bursty'] for s in range(1, ns + 1)]
        elif px <= 64 * 64:
            runs = [(p, s) for p in PROFILES for s in range(1, (args.seeds or 3) + 1)]
        else:
            runs = [(p, s) for p in ['100', 'bursty'] for s in range(1, ns + 1)]
        jobs += [(c, p, s, args.tvalid_gap, args.coverage, args.harness) for p, s in runs]
    jobs.sort(key=lambda j: -j[0]['w'] * j[0]['h'] * (1 if j[0]['mode'] == 'gray' else 3))
    return jobs


def write_reports(rows, cases, args, t0, prefix):
    os.makedirs(REPORTS, exist_ok=True)
    cols = ['case', 'src', 'mode', 'size', 'qopt', 'profile', 'seed', 'match', 'first_diff', 'cycles', 'symbols',
            'scan_cycles', 'pixels', 'cycles_per_px', 'symbols_per_clk', 'harness_cycles', 'errors']
    order = {c['name']: i for i, c in enumerate(cases)}
    rows.sort(key=lambda r: (order[r['case']], PROFILES.index(r['profile']), r['seed']))
    with open(os.path.join(REPORTS, prefix + 'dec_pixel_table.csv'), 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction='ignore')
        w.writeheader()
        w.writerows(rows)
    by_case = {}
    for r in rows:
        by_case.setdefault(r['case'], []).append(r)
    pil_v, tj_v = versions()
    filtered = bool(args.name or args.max_pixels or args.profiles or args.seeds)
    md = ['# Decoder RTL pixel table', '',
          f'Reference: Pillow {pil_v} / libjpeg-turbo {tj_v} decode (data/dec/*.ref.npy). '
          f'Campaign `{args.campaign}`{" (filtered)" if filtered else ""}; input TVALID gap {args.tvalid_gap} %. '
          'One row per case at its most stressful TREADY profile (10 > bursty > 50 > 90 > 100; a failing run '
          'if any); "runs" = passing / all runs. cyc/px = CYCLES / (W*H); sym/clk = SYMBOLS / SCAN_CYCLES.', '',
          '| case | mode | size | q/opt | profile | seed | match | runs | first diff | cycles | symbols | '
          'cyc/px | sym/clk |',
          '|---|---|---|---|---|---|---|---|---|---|---|---|---|']
    for name in sorted(by_case, key=order.get):
        rs = by_case[name]
        bad = [r for r in rs if not r['match']]
        r = min(bad or rs, key=lambda r: (STRESS_ORDER.index(r['profile']), r['seed']))
        md.append(f"| {name} | {r['mode']} | {r['size']} | {r['qopt']} | {r['profile']} | {r['seed']} | "
                  f"{'yes' if r['match'] else '**NO**'} | {len(rs) - len(bad)}/{len(rs)} | {r['first_diff']} | "
                  f"{r['cycles']} | {r['symbols']} | {r['cycles_per_px']} | {r['symbols_per_clk']} |")
    fails = [r for r in rows if not r['match']]
    ok_cases = [n for n, v in by_case.items() if all(r['match'] for r in v)]
    md += ['', f'{len(rows) - len(fails)}/{len(rows)} runs match; {len(ok_cases)}/{len(by_case)} cases fully match.']
    if fails:
        md += ['', '## Failures', ''] + [f"- {r['case']} {r['profile']}/s{r['seed']}: {r['errors']}" for r in fails]
    with open(os.path.join(REPORTS, prefix + 'dec_pixel_table.md'), 'w') as f:
        f.write('\n'.join(md) + '\n')

    cmeta = {c['name']: c for c in cases}

    def count(key):
        out = {}
        for n in by_case:
            k = str(key(cmeta[n]))
            out.setdefault(k, dict(run=0, matched=0))
            out[k]['run'] += 1
            out[k]['matched'] += n in ok_cases
        return out

    cpp = [r['cycles_per_px'] for r in rows if r['match'] and r['profile'] == '100' and r['cycles_per_px']]
    spc = [r['symbols_per_clk'] for r in rows if r['match'] and r['profile'] == '100' and r['symbols_per_clk']]
    summ = dict(
        campaign=args.campaign, filtered=filtered, pillow=pil_v, libjpeg_turbo=tj_v, tvalid_gap=args.tvalid_gap,
        cases_run=len(by_case), cases_matched=len(ok_cases), runs=len(rows), runs_matched=len(rows) - len(fails),
        by_mode=count(lambda c: c['mode']), by_optimize=count(lambda c: bool(c.get('opt'))),
        by_source=count(lambda c: c['src']),
        cycles_per_px_profile100=dict(min=min(cpp), max=max(cpp), mean=round(float(np.mean(cpp)), 3)) if cpp else None,
        symbols_per_clk_profile100=dict(min=min(spc), max=max(spc), mean=round(float(np.mean(spc)), 4)) if spc else None,
        failures=[dict(case=r['case'], profile=r['profile'], seed=r['seed'], diff=r['diff'], errors=r['errors'])
                  for r in fails],
        wall_seconds=round(time.time() - t0, 1))
    with open(os.path.join(REPORTS, prefix + 'dec_sim_summary.json'), 'w') as f:
        json.dump(summ, f, indent=1)
    return fails, summ


def main():
    import dec_cases as DC
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--campaign', choices=['full', 'quick'], default='full')
    ap.add_argument('--name', help='case-name substring')
    ap.add_argument('--max-pixels', type=int)
    ap.add_argument('--profiles', help='comma/space separated subset of 100,90,50,10,bursty')
    ap.add_argument('--seeds', type=int, help='number of seeds (1..N)')
    ap.add_argument('--jobs', type=int, default=4)
    ap.add_argument('--tvalid-gap', type=int, default=20)
    ap.add_argument('--build', action='store_true', help='(re)build the harness first (make -C tb/verilator dec)')
    ap.add_argument('--report-prefix', default='')
    ap.add_argument('--coverage', metavar='DIR', help='use the dec_cov build, write per-run .dat files to DIR')
    common_args(ap)
    args = ap.parse_args()
    apply_common(args)
    if args.profiles:
        args.profiles = [p for p in args.profiles.replace(',', ' ').split() if p]
        for p in args.profiles:
            if p not in PROFILES:
                ap.error(f'bad profile {p}')
    if args.build:
        build(cov=bool(args.coverage))
    args.harness = args.harness or (HARNESS_COV if args.coverage else HARNESS)
    check_harness(args.harness)
    if args.coverage:
        args.coverage = os.path.abspath(args.coverage)
        os.makedirs(args.coverage, exist_ok=True)

    cases = DC.case_list()
    if args.name:
        cases = [c for c in cases if args.name in c['name']]
    if args.max_pixels:
        cases = [c for c in cases if c['w'] * c['h'] <= args.max_pixels]
    if args.campaign == 'quick':
        cases = [c for c in cases if c['w'] * c['h'] <= 33 * 31]
    if not cases:
        sys.exit('no cases selected')
    missing = [c['name'] for c in cases if not os.path.exists(os.path.join(DEC_DIR, c['name'] + '.ref.npy'))]
    if missing:
        sys.exit(f'missing data/dec files ({missing[:3]}...): run python scripts/dec_golden_gate.py')

    jobs = plan(cases, args)
    print(f'{len(cases)} cases, {len(jobs)} runs, {args.jobs} jobs', flush=True)
    t0 = time.time()
    rows = []
    with mp.Pool(args.jobs, initializer=_init_worker, initargs=(RUN_DIR,)) as pool:
        for i, r in enumerate(pool.imap_unordered(run_job, jobs), 1):
            rows.append(r)
            print(f"[{i}/{len(jobs)}] {'ok  ' if r['match'] else 'FAIL'} {r['case']} {r['profile']}/s{r['seed']} "
                  f"cyc={r['cycles']} sym={r['symbols']} {r['wall_s']}s"
                  + ('' if r['match'] else f"  {r['errors']}"), flush=True)
    fails, summ = write_reports(rows, cases, args, t0, args.report_prefix)
    print(f"{summ['runs_matched']}/{summ['runs']} runs match, {summ['cases_matched']}/{summ['cases_run']} cases "
          f"in {summ['wall_seconds']}s -> {REPORTS}/{args.report_prefix}dec_pixel_table.{{csv,md}}, "
          f"{args.report_prefix}dec_sim_summary.json")
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
