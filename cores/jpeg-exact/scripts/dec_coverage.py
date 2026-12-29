#!/usr/bin/env python3
"""Decoder (v3.0) Verilator line coverage.

Builds the --coverage-line decoder harness and runs, with DEC_COV_DIR set (every runner then
uses the coverage build): the quick pixel campaign, the directed error / unsupported tests and
500 corruption seeds. The .dat files are merged with verilator_coverage.
Writes reports/dec_coverage/{merged.dat,annotated/,summary.json,summary.md}.
Coverage is reported (metric); the decoder target is >= 95 % line points in rtl/dec/.
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COV = os.path.join(ROOT, 'reports', 'dec_coverage')
DAT = os.path.join(ROOT, 'build', 'dec_coverage_dat')
py = sys.executable


def run(cmd, env=None):
    print('+', ' '.join(cmd), flush=True)
    return subprocess.run(cmd, cwd=ROOT, env=env).returncode


def main():
    shutil.rmtree(DAT, ignore_errors=True)
    os.makedirs(DAT)
    shutil.rmtree(COV, ignore_errors=True)
    os.makedirs(COV)
    rc = run(['make', '-C', 'tb/verilator', '-s', 'dec_cov'])
    env = dict(os.environ, DEC_COV_DIR=DAT)
    rcs = {}
    side = os.path.join(ROOT, 'build', 'dec_cov_reports')          # keep reports/ for the real campaigns
    rcs['cases_quick'] = run([py, 'scripts/run_dec_cases.py', '--campaign', 'quick', '--report-dir', side], env)
    rcs['directed'] = run([py, 'scripts/run_dec_directed.py'], env)
    rcs['corrupt_500'] = run([py, 'scripts/run_dec_corrupt.py', '--seeds', '500', '--report-dir',
                              os.path.join(ROOT, 'build', 'dec_cov_reports')], env)
    dats = sorted(glob.glob(os.path.join(DAT, '*.dat')))
    merged = os.path.join(COV, 'merged.dat')
    subprocess.run(['verilator_coverage', '--write', merged] + dats, check=True, cwd=ROOT)
    ann = os.path.join(COV, 'annotated')
    # every file, a point counts as uncovered only when it was never hit (count 0)
    subprocess.run(['verilator_coverage', '--annotate', ann, '--annotate-all', '--annotate-min', '1', merged],
                   capture_output=True, text=True, cwd=ROOT)
    per, hit, tot, other = {}, 0, 0, {}
    for f in sorted(glob.glob(os.path.join(ann, '*.sv*'))):
        name = os.path.basename(f)
        dec_file = os.path.exists(os.path.join(ROOT, 'rtl', 'dec', name)) or name == 'skid_buf.sv'
        unc = cov = 0
        for line in open(f):
            mm = re.match(r'^([ %~])(\d+)\s', line)
            if mm:
                if mm.group(1) == '%':
                    unc += 1
                else:
                    cov += 1
        row = dict(covered=cov, uncovered=unc, pct=round(100 * cov / max(1, cov + unc), 1))
        if not dec_file:
            other[name] = row          # shared include: zigzag.svh also holds the encoder's zz_of_nat
            continue
        per[name] = row
        hit += cov
        tot += cov + unc
    pct = 100 * hit / max(1, tot)
    res = dict(line_points_hit=hit, line_points_total=tot, line_coverage_pct=round(pct, 2), runs=len(dats),
               per_file=per, shared_includes=other, runner_rc=rcs, build_rc=rc, pass_=pct >= 95.0 and rc == 0)
    json.dump(res, open(os.path.join(COV, 'summary.json'), 'w'), indent=1)
    md = ['# Decoder line coverage (Verilator)', '',
          f'**{pct:.2f}%** ({hit}/{tot} annotated line points in rtl/dec + skid_buf) over {len(dats)} runs: '
          'quick pixel campaign, directed error / unsupported tests, 500 corruption seeds.', '',
          '| file | covered | uncovered | % |', '|---|---|---|---|']
    md += [f"| {k} | {v['covered']} | {v['uncovered']} | {v['pct']} |" for k, v in per.items()]
    why = {'zigzag.svh': "the encoder's zz_of_nat is never called by the decoder",
           'std_huff.svh': 'ROM case items: only the slots a DHT-less test file needs are read'}
    md += ['', 'Include files of ROM / helper functions (not counted): ' + '; '.join(
        f"{k} {v['covered']}/{v['covered'] + v['uncovered']} ({why.get(k, 'shared include')})"
        for k, v in other.items()),
        '', 'A point is uncovered when its count is 0; such lines are marked `%000000` in `annotated/`.']
    open(os.path.join(COV, 'summary.md'), 'w').write('\n'.join(md) + '\n')
    print('\n'.join(md))
    sys.exit(0 if res['pass_'] else 1)


if __name__ == '__main__':
    main()
