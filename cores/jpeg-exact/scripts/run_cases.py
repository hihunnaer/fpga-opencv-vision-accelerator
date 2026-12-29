#!/usr/bin/env python3
"""RTL regression runner: every case of cases.case_list() through the Verilator
harness (tb/verilator/harness.cpp), compared byte-for-byte against the golden
model (data/golden/<case>.jpg, from `python scripts/golden_gate.py`) and Pillow.

  python scripts/run_cases.py [--build] [--campaign full|quick] [--group G[,G]]
         [--name SUBSTR] [--max-pixels N] [--profiles 100,90,50,10,bursty]
         [--seeds N] [--jobs 4] [--tvalid-gap P] [--coverage DIR]

Campaign policy
  full  (default): cases with w*h <= 640*480 run all 5 TREADY profiles x 3 seeds;
        1920x1080 cases run 100 and 90 (seed 1) plus one bursty (seed 1).
        TVALID gap 20 % everywhere.
  quick: profiles 100 + bursty, 1 seed, cases with w*h <= 64*64 only.
--profiles / --seeds override the campaign's profile set / seed count.

Outputs reports/sha_table.csv, reports/sha_table.md, reports/sim_summary.json;
per-run artefacts in build/runs/<case>/<profile>_s<seed>/.  Exit 1 on any mismatch.
"""
import argparse
import csv
import hashlib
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
import cases as C  # noqa: E402
import pillow_ref as P  # noqa: E402

PROFILES = ['100', '90', '50', '10', 'bursty']
# most stressful first (used to pick the representative row in sha_table.md)
STRESS_ORDER = ['10', 'bursty', '50', '90', '100']
HARNESS = os.path.join(ROOT, 'build', 'verilator', 'Vjpeg_enc_top')
HARNESS_COV = os.path.join(ROOT, 'build', 'verilator_cov', 'Vjpeg_enc_top')
IMG_DIR = os.path.join(ROOT, 'data', 'img')
GOLD_DIR = os.path.join(ROOT, 'data', 'golden')
RUN_DIR = os.path.join(ROOT, 'build', 'runs')
REPORTS = os.path.join(ROOT, 'reports')
PREFIX = ''

# register map (docs/spec.md section 2)
REG = dict(ID=0x00, VERSION=0x04, CTRL=0x08, WIDTH=0x0C, HEIGHT=0x10, QTAB_SEL=0x14,
           QTAB_ADDR=0x18, QTAB_DATA=0x1C, STATUS=0x20, BYTES_OUT=0x24, STALL_CYCLES=0x28,
           CYCLES=0x2C, FRAMES=0x30, ERRORS=0x34, RESTART=0x3C)
CTRL_EN, CTRL_SRST, CTRL_MODE = 1, 2, 4
CTRL_MODE420 = 8                      # CTRL[3:2] = 2: 4:2:0
READBACK = ['STATUS', 'BYTES_OUT', 'STALL_CYCLES', 'CYCLES', 'FRAMES', 'ERRORS']


def sha(b):
    return hashlib.sha256(b).hexdigest()


# --------------------------------------------------------------------------
# shared helpers (also used by run_protocol.py)
# --------------------------------------------------------------------------
def write_pnm(path, img):
    img = np.ascontiguousarray(img, dtype=np.uint8)
    h, w = img.shape[:2]
    magic = b'P6' if img.ndim == 3 else b'P5'
    tmp = path + '.tmp%d' % os.getpid()
    with open(tmp, 'wb') as f:
        f.write(magic + b'\n%d %d\n255\n' % (w, h) + img.tobytes())
    os.replace(tmp, path)


def read_pnm(path):
    with open(path, 'rb') as f:
        data = f.read()
    toks, i = [], 0
    while len(toks) < 4:
        while data[i:i + 1].isspace():
            i += 1
        if data[i:i + 1] == b'#':
            while data[i:i + 1] != b'\n':
                i += 1
            continue
        j = i
        while not data[j:j + 1].isspace():
            j += 1
        toks.append(data[i:j])
        i = j
    i += 1
    w, h = int(toks[1]), int(toks[2])
    ch = 3 if toks[0] == b'P6' else 1
    a = np.frombuffer(data[i:i + w * h * ch], np.uint8)
    return a.reshape((h, w, 3) if ch == 3 else (h, w))


def case_image_path(case):
    return os.path.join(IMG_DIR, case['name'] + ('.ppm' if case['color'] else '.pgm'))


def ensure_image(case):
    p = case_image_path(case)
    if not os.path.exists(p):
        os.makedirs(IMG_DIR, exist_ok=True)
        write_pnm(p, C.make_image(case['content'], case['w'], case['h'], case['color']))
    return p


def config_lines(w, h, color, qt, soft_reset=True):
    """Register programming: soft reset, MODE, WIDTH, HEIGHT, both Q tables, enable."""
    mode = CTRL_MODE420 if color == '420' else (CTRL_MODE if color else 0)
    L = []
    if soft_reset:
        L.append(f'W 0x{REG["CTRL"]:02X} 0x{CTRL_SRST:X}   # soft_reset')
    L.append(f'W 0x{REG["CTRL"]:02X} 0x{mode:X}   # MODE={mode >> 2}, disabled')
    L.append(f'W 0x{REG["WIDTH"]:02X} {w}')
    L.append(f'W 0x{REG["HEIGHT"]:02X} {h}')
    tables = [qt[0], qt[1] if len(qt) > 1 else qt[0]]
    for t, tab in enumerate(tables):
        assert len(tab) == 64 and all(1 <= v <= 255 for v in tab)
        L.append(f'W 0x{REG["QTAB_SEL"]:02X} {t}')
        L.append(f'W 0x{REG["QTAB_ADDR"]:02X} 0')
        L.extend(f'W 0x{REG["QTAB_DATA"]:02X} {int(v)}' for v in tab)
    L.append(f'W 0x{REG["CTRL"]:02X} 0x{mode | CTRL_EN:X}   # enable')
    return L


def readback_lines(names=READBACK, suffix=''):
    return [f'R 0x{REG[n]:02X} {n}{suffix}' for n in names]


def case_script(case, img_path):
    L = [f"# {case['name']}"]
    L += config_lines(case['w'], case['h'], '420' if case.get('sub') == '420' else case['color'], case['qt'])
    L.append(f'FRAME {img_path}')
    L.append('WAIT_IDLE')
    L += readback_lines()
    return '\n'.join(L) + '\n'


def run_harness(script_path, outdir, seed=1, profile='100', gap=20, max_cycles=None,
                coverage=None, timeout=None, harness=None):
    exe = harness or (HARNESS_COV if coverage else HARNESS)
    cmd = [exe, script_path, outdir, '--seed', str(seed), '--tready', str(profile),
           '--tvalid-gap', str(gap)]
    if max_cycles:
        cmd += ['--max-cycles', str(max_cycles)]
    if coverage:
        cmd += ['--coverage', coverage]
    os.makedirs(outdir, exist_ok=True)
    for f in os.listdir(outdir):
        if f.startswith('out_') or f in ('result.json', 'regs.json'):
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
        res = dict(pass_=False, errors=[f'no result.json ({e}); rc={rc}; {log[-500:]}'])
    try:
        with open(os.path.join(outdir, 'regs.json')) as f:
            regs = json.load(f)
    except Exception:  # noqa
        pass
    res['rc'] = rc
    res['wall_s'] = round(time.time() - t0, 2)
    return res, regs


def first_diff(a, b):
    n = min(len(a), len(b))
    for i in range(n):
        if a[i] != b[i]:
            return i
    return n if len(a) != len(b) else None


def compare(rtl, ref):
    """header/scan split at the start of ref's entropy-coded segment."""
    try:
        hdr_len = next(off for m, L, p, off in P.parse_markers(ref) if m == 'SCAN')
    except Exception:  # unparsable reference: still compare bytes, never crash
        hdr_len = 0
    k = first_diff(rtl, ref)
    try:
        seg = None if k is None else P.segment_of(ref, k)
    except Exception:
        seg = 'unparsable'
    return dict(header_match=rtl[:hdr_len] == ref[:hdr_len], scan_match=rtl[hdr_len:] == ref[hdr_len:],
                match=rtl == ref, first_diff=k, segment=seg)


# --------------------------------------------------------------------------
def run_job(job):
    case, profile, seed, gap, cov_dir = job
    img_path = case_image_path(case)
    rdir = os.path.join(RUN_DIR, case['name'], f'{profile}_s{seed}')
    os.makedirs(rdir, exist_ok=True)
    script = os.path.join(rdir, 'script.txt')
    with open(script, 'w') as f:
        f.write(case_script(case, img_path))
    cov = os.path.join(cov_dir, f"{case['name']}_{profile}_s{seed}.dat") if cov_dir else None
    res, regs = run_harness(script, rdir, seed, profile, gap, coverage=cov, timeout=4 * 3600)

    gold = open(os.path.join(GOLD_DIR, case['name'] + '.jpg'), 'rb').read()
    img = read_pnm(img_path)
    pil = P.pillow_jpeg(img, case)
    out0 = os.path.join(rdir, 'out_0.jpg')
    rtl = open(out0, 'rb').read() if os.path.exists(out0) else b''
    cg, cp = compare(rtl, gold), compare(rtl, pil)

    errs = list(res.get('errors', []))
    if res.get('rc') != 0 and not errs:
        errs.append(f"harness rc={res.get('rc')}")
    if res.get('files') != 1:
        errs.append(f"expected 1 output file, got {res.get('files')}")
    if regs.get('BYTES_OUT') != len(rtl):
        errs.append(f"BYTES_OUT={regs.get('BYTES_OUT')} != file length {len(rtl)}")
    st = regs.get('STATUS')
    if st is None or st & 0xF01:
        errs.append(f'STATUS=0x{st or 0:X} (busy or error bits set)')
    if regs.get('FRAMES') != 1:
        errs.append(f"FRAMES={regs.get('FRAMES')} != 1")
    if regs.get('ERRORS') != 0:
        errs.append(f"ERRORS={regs.get('ERRORS')} != 0")
    if not cg['match']:
        errs.append(f"golden mismatch: first diff byte {cg['first_diff']} in {cg['segment']} "
                    f"(rtl {len(rtl)} B, golden {len(gold)} B)")
    if not cp['match']:
        errs.append(f"pillow mismatch: first diff byte {cp['first_diff']} in {cp['segment']}")
    if gold != pil:
        errs.append('golden != pillow (re-run scripts/golden_gate.py)')
    return dict(case=case['name'], group=case['group'], size=f"{case['w']}x{case['h']}",
                mode=('420' if case.get('sub') == '420' else '444') if case['color'] else 'gray', tag=case['tag'], q=case['q'],
                profile=str(profile), seed=seed, rtl_sha=sha(rtl) if rtl else '', golden_sha=sha(gold),
                pillow_sha=sha(pil), header_match=cg['header_match'] and cp['header_match'],
                scan_match=cg['scan_match'] and cp['scan_match'], match=not errs and cg['match'] and cp['match'],
                bytes=len(rtl), cycles=regs.get('CYCLES'), stall_cycles=regs.get('STALL_CYCLES'),
                pixels=case['w'] * case['h'], harness_cycles=res.get('cycles'),
                harness_stall_cycles=res.get('stall_cycles'), first_diff=cg['first_diff'],
                segment=cg['segment'], errors='; '.join(errs), wall_s=res.get('wall_s'))


def plan(cases, args):
    jobs = []
    for c in cases:
        px = c['w'] * c['h']
        if args.profiles:
            runs = [(p, s) for p in args.profiles for s in range(1, (args.seeds or 1) + 1)]
        elif args.campaign == 'quick':
            runs = [(p, s) for p in ['100', 'bursty'] for s in range(1, (args.seeds or 1) + 1)]
        elif px <= 640 * 480:
            runs = [(p, s) for p in PROFILES for s in range(1, (args.seeds or 3) + 1)]
        else:
            runs = [('100', 1), ('90', 1), ('bursty', 1)]
            if args.seeds:
                runs = [(p, s) for p, _ in runs for s in range(1, args.seeds + 1)]
        jobs += [(c, p, s, args.tvalid_gap, args.coverage) for p, s in runs]
    # biggest first for better load balance
    jobs.sort(key=lambda j: -j[0]['w'] * j[0]['h'] * (3 if j[0]['color'] else 1))
    return jobs


def build(cov=False):
    cmd = ['make', '-C', os.path.join(ROOT, 'tb', 'verilator')] + (['coverage'] if cov else [])
    print(' '.join(cmd), flush=True)
    subprocess.run(cmd, check=True)


def versions():
    import PIL
    import PIL.features
    return PIL.__version__, PIL.features.version('libjpeg_turbo')


def write_reports(rows, cases, args, t0):
    os.makedirs(REPORTS, exist_ok=True)
    cols = ['case', 'size', 'mode', 'tag', 'profile', 'seed', 'rtl_sha', 'golden_sha', 'pillow_sha',
            'header_match', 'scan_match', 'match', 'bytes', 'cycles', 'stall_cycles', 'pixels',
            'harness_cycles', 'harness_stall_cycles', 'errors']
    order = {c['name']: i for i, c in enumerate(cases)}
    rows.sort(key=lambda r: (order[r['case']], PROFILES.index(r['profile']), r['seed']))
    with open(os.path.join(REPORTS, PREFIX + 'sha_table.csv'), 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction='ignore')
        w.writeheader()
        w.writerows(rows)

    by_case = {}
    for r in rows:
        by_case.setdefault(r['case'], []).append(r)
    pil_v, tj_v = versions()
    md = ['# RTL SHA-256 table', '',
          f'Pillow {pil_v}, libjpeg-turbo {tj_v}. Campaign `{args.campaign}`'
          f'{" (filtered)" if (args.group or args.name or args.max_pixels or args.profiles or args.seeds) else ""}; '
          f'TVALID gap {args.tvalid_gap} %. One row per case at its most stressful TREADY profile '
          '(order 10 > bursty > 50 > 90 > 100); "runs" = passing runs / all profile x seed runs.', '',
          '| case | size | mode | q/table | profile | seed | rtl sha256 | golden sha256 | pillow sha256 | '
          'header | scan | match | runs | bytes | cycles | stalls |',
          '|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|']
    for name in sorted(by_case, key=order.get):
        rs = by_case[name]
        bad = [r for r in rs if not r['match']]
        pick = bad or rs
        r = min(pick, key=lambda r: (STRESS_ORDER.index(r['profile']), r['seed']))

        def yn(v):
            return 'yes' if v else '**NO**'
        md.append(f"| {name} | {r['size']} | {r['mode']} | {r['tag']} | {r['profile']} | {r['seed']} | "
                  f"`{r['rtl_sha'][:16]}` | `{r['golden_sha'][:16]}` | `{r['pillow_sha'][:16]}` | "
                  f"{yn(r['header_match'])} | {yn(r['scan_match'])} | {yn(r['match'])} | "
                  f"{len(rs) - len(bad)}/{len(rs)} | {r['bytes']} | {r['cycles']} | {r['stall_cycles']} |")
    fails = [r for r in rows if not r['match']]
    md += ['', f'{len(rows) - len(fails)}/{len(rows)} runs match; '
               f'{sum(all(r["match"] for r in v) for v in by_case.values())}/{len(by_case)} cases fully match.']
    if fails:
        md += ['', '## Failures', ''] + [f"- {r['case']} {r['profile']}/s{r['seed']}: {r['errors']}"
                                          for r in fails]
    with open(os.path.join(REPORTS, PREFIX + 'sha_table.md'), 'w') as f:
        f.write('\n'.join(md) + '\n')

    cmeta = {c['name']: c for c in cases}
    ok_cases = [n for n, v in by_case.items() if all(r['match'] for r in v)]
    summ = dict(
        campaign=args.campaign, filtered=bool(args.group or args.name or args.max_pixels or args.profiles
                                              or args.seeds),
        pillow=pil_v, libjpeg_turbo=tj_v, tvalid_gap=args.tvalid_gap,
        cases_run=len(by_case), runs=len(rows), runs_matched=len(rows) - len(fails),
        cases_matched=len(ok_cases),
        gray_cases_matched=sum(not cmeta[n]['color'] for n in ok_cases),
        colour_cases_matched=sum(bool(cmeta[n]['color']) for n in ok_cases),
        rqt_cases_matched=sum(cmeta[n]['q'] is None for n in ok_cases),
        gray_cases_run=sum(not cmeta[n]['color'] for n in by_case),
        colour_cases_run=sum(bool(cmeta[n]['color']) for n in by_case),
        rqt_cases_run=sum(cmeta[n]['q'] is None for n in by_case),
        groups={g: dict(run=sum(cmeta[n]['group'] == g for n in by_case),
                        matched=sum(cmeta[n]['group'] == g for n in ok_cases))
                for g in sorted({cmeta[n]['group'] for n in by_case})},
        profiles_x_seeds_per_case={n: [f"{r['profile']}/s{r['seed']}" for r in v] for n, v in by_case.items()},
        failures=[dict(case=r['case'], profile=r['profile'], seed=r['seed'], first_diff=r['first_diff'],
                       segment=r['segment'], errors=r['errors']) for r in fails],
        wall_seconds=round(time.time() - t0, 1),
    )
    with open(os.path.join(REPORTS, PREFIX + 'sim_summary.json'), 'w') as f:
        json.dump(summ, f, indent=1)
    return fails, summ


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--campaign', choices=['full', 'quick'], default='full')
    ap.add_argument('--group', help='comma-separated group names (gray,rqt,craft,c444,c444rqt)')
    ap.add_argument('--name', help='case-name substring')
    ap.add_argument('--max-pixels', type=int)
    ap.add_argument('--profiles', help='comma/space separated subset of 100,90,50,10,bursty')
    ap.add_argument('--seeds', type=int, help='number of seeds (1..N)')
    ap.add_argument('--jobs', type=int, default=4)
    ap.add_argument('--tvalid-gap', type=int, default=20)
    ap.add_argument('--build', action='store_true', help='(re)build the harness first (make -C tb/verilator)')
    ap.add_argument('--report-prefix', default='', help='prefix for report file names')
    ap.add_argument('--coverage', metavar='DIR', help='use the --coverage build, write per-run .dat files to DIR')
    args = ap.parse_args()
    global PREFIX
    PREFIX = args.report_prefix
    if args.profiles:
        args.profiles = [p for p in args.profiles.replace(',', ' ').split() if p]
        for p in args.profiles:
            if p not in PROFILES:
                ap.error(f'bad profile {p}')
    if args.build:
        build(cov=bool(args.coverage))
    exe = HARNESS_COV if args.coverage else HARNESS
    if not os.path.exists(exe):
        sys.exit(f'{exe} missing: run with --build (or make -C tb/verilator)')
    if args.coverage:
        args.coverage = os.path.abspath(args.coverage)
        os.makedirs(args.coverage, exist_ok=True)

    cases = C.case_list()
    if args.group:
        gs = set(args.group.split(','))
        cases = [c for c in cases if c['group'] in gs]
    if args.name:
        cases = [c for c in cases if args.name in c['name']]
    if args.max_pixels:
        cases = [c for c in cases if c['w'] * c['h'] <= args.max_pixels]
    if args.campaign == 'quick':
        cases = [c for c in cases if c['w'] * c['h'] <= 64 * 64]
    if not cases:
        sys.exit('no cases selected')
    missing = [c['name'] for c in cases if not os.path.exists(os.path.join(GOLD_DIR, c['name'] + '.jpg'))]
    if missing:
        sys.exit(f'missing golden files ({missing[:3]}...): run python scripts/golden_gate.py')
    for c in cases:
        ensure_image(c)

    jobs = plan(cases, args)
    print(f'{len(cases)} cases, {len(jobs)} runs, {args.jobs} jobs', flush=True)
    t0 = time.time()
    rows = []
    with mp.Pool(args.jobs) as pool:
        for i, r in enumerate(pool.imap_unordered(run_job, jobs), 1):
            rows.append(r)
            tag = 'ok  ' if r['match'] else 'FAIL'
            print(f"[{i}/{len(jobs)}] {tag} {r['case']} {r['profile']}/s{r['seed']} "
                  f"{r['bytes']}B cyc={r['cycles']} {r['wall_s']}s"
                  + ('' if r['match'] else f"  {r['errors']}"), flush=True)
    fails, summ = write_reports(rows, cases, args, t0)
    print(f"{summ['runs_matched']}/{summ['runs']} runs match, {summ['cases_matched']}/{summ['cases_run']} cases "
          f"(gray {summ['gray_cases_matched']}, colour {summ['colour_cases_matched']}, "
          f"rqt {summ['rqt_cases_matched']}) in {summ['wall_seconds']}s -> reports/sha_table.{{csv,md}}, "
          f"reports/sim_summary.json")
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
