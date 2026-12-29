#!/usr/bin/env python3
"""Verilator line coverage: quick SHA campaign + 2 bursty 640x480 runs + all
protocol scenarios + v4.0 OPTIMIZE cases on the --coverage-line build, merged with verilator_coverage.
Writes reports/coverage/{merged.dat,annotated/,summary.json,summary.md}."""
import glob, json, os, re, shutil, subprocess, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COV = os.path.join(ROOT, 'reports', 'coverage')
DAT = os.path.join(ROOT, 'build', 'coverage_dat')
py = sys.executable

def run(cmd):
    print('+', ' '.join(cmd), flush=True)
    return subprocess.run(cmd, cwd=ROOT).returncode

shutil.rmtree(DAT, ignore_errors=True)
os.makedirs(DAT, exist_ok=True)
shutil.rmtree(COV, ignore_errors=True)
os.makedirs(COV, exist_ok=True)
rc = subprocess.run(['make', '-C', 'tb/verilator', 'coverage'], cwd=ROOT).returncode  # never measure stale RTL
rc |= run([py, 'scripts/run_cases.py', '--campaign', 'quick', '--coverage', DAT, '--report-prefix', 'cov_'])
rc |= run([py, 'scripts/run_cases.py', '--name', '640x480', '--profiles', 'bursty', '--seeds', '1',
           '--coverage', DAT, '--report-prefix', 'cov_'])
rc |= run([py, 'scripts/run_protocol.py', '--coverage', DAT, '--report-prefix', 'cov_'])
rc |= run([py, 'scripts/run_opt_cases.py', '--coverage', DAT])     # v4.0 OPTIMIZE cases + directed
rc |= run([py, 'scripts/run_prog_cases.py', '--coverage', DAT])    # v4.1 PROGRESSIVE frames + directed
rc |= run([py, 'scripts/run_dri_cases.py', '--coverage', DAT])     # v4.2 RESTART (DRI / RSTn) frames + directed
dats = sorted(glob.glob(os.path.join(DAT, '*.dat')))
merged = os.path.join(COV, 'merged.dat')
subprocess.run(['verilator_coverage', '--write', merged] + dats, check=True, cwd=ROOT)
ann = os.path.join(COV, 'annotated')
out = subprocess.run(['verilator_coverage', '--annotate', ann, '--annotate-min', '1', merged],
                     capture_output=True, text=True, cwd=ROOT).stdout
m = re.search(r'Total coverage \((\d+)/(\d+)\)\s+([\d.]+)%', out)
hit, tot = (int(m.group(1)), int(m.group(2))) if m else (0, 1)
# per-file: count annotated lines marked '%' (uncovered) vs ' ' covered points
per = {}
for f in sorted(glob.glob(os.path.join(ann, '*.sv'))):
    unc = cov = 0
    for line in open(f):
        mm = re.match(r'^([ %~])(\d+)\s', line)
        if mm:
            if mm.group(1) == '%': unc += 1
            else: cov += 1
    per[os.path.basename(f)] = dict(covered=cov, uncovered=unc,
                                    pct=round(100 * cov / max(1, cov + unc), 1))
pct = 100 * hit / tot
res = dict(line_points_hit=hit, line_points_total=tot, line_coverage_pct=round(pct, 2),
           runs=len(dats), per_file=per, pass_=pct >= 95.0 and rc == 0)
json.dump(res, open(os.path.join(COV, 'summary.json'), 'w'), indent=1)
md = ['# Verilator line coverage', '', f'**{pct:.2f}%** ({hit}/{tot} line points) over {len(dats)} runs '
      '(quick SHA campaign, 640x480 bursty runs, all error-injection scenarios, OPTIMIZE and '
      'PROGRESSIVE frames and their control-path scenarios).', '',
      '| file | covered | uncovered | % |', '|---|---|---|---|']
md += [f"| {k} | {v['covered']} | {v['uncovered']} | {v['pct']} |" for k, v in per.items()]
open(os.path.join(COV, 'summary.md'), 'w').write('\n'.join(md) + '\n')
print('\n'.join(md))
sys.exit(0 if res['pass_'] else 1)
