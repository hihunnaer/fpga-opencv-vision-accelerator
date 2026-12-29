#!/usr/bin/env python3
"""make opt_tgen (v4.0 gate G2, RTL): rtl/huff_opt.sv (Verilator, build/verilator_opt) vs the
C oracle jpeg_gen_optimal_table() (libjpeg-turbo 3.2.0 bundled with Pillow, via ctypes).

Distributions from scripts/huff_oracle.py (sparse, dense, ties, 1 / 2 symbols, DC-like,
AC-like, Fibonacci, geometric, large counts; every table total < 10^9). Four distributions per
generation run, one in each table slot (DC0, AC0, DC1, AC1). Checked per table: BITS, HUFFVAL
(read through the DHT byte port) and the code RAM (every symbol's length and code == canonical
codes from BITS / HUFFVAL; symbols outside the table must read length 0). A few distributions
whose code lengths pass 32 check the error flag. Also records generation cycles per table size.
Writes reports/opt_tgen.{json,md}.
"""
import json
import os
import subprocess
import sys
import time
from multiprocessing import Pool

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, os.path.join(ROOT, 'golden')]
import numpy as np  # noqa: E402
import huff_opt as HO  # noqa: E402
import huff_oracle as O  # noqa: E402

BIN = os.path.join(ROOT, 'build', 'verilator_opt', 'Vhuff_opt')
WORK = os.path.join(ROOT, 'build', 'opt_tgen')


def make_jobs(n_dist, seed):
    rng = np.random.default_rng(seed)
    dists, over, k = [], [], 0
    while len(dists) < n_dist:
        fam = O.FAMILIES[k % len(O.FAMILIES)]
        k += 1
        f = O.distribution(rng, fam)
        if sum(f) == 0:
            continue
        if max(HO.code_sizes(f)) > 32:
            if len(over) < 24:
                over.append(f)
            continue
        dists.append((fam, f))
    jobs = []
    for j in range(0, len(dists), 4):
        grp = dists[j:j + 4]
        mask = (1 << len(grp)) - 1
        jobs.append(dict(mask=mask, tables=grp, expect_err=False))
    for j in range(0, len(over), 4):
        grp = [('overflow', f) for f in over[j:j + 4]]
        jobs.append(dict(mask=(1 << len(grp)) - 1, tables=grp, expect_err=True))
    return jobs


def run_chunk(arg):
    idx, jobs = arg
    d = os.path.join(WORK, f'c{idx}')
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, 'in.txt'), 'w') as fo:
        for jb in jobs:
            counts = []
            for t in range(4):
                counts += jb['tables'][t][1] if t < len(jb['tables']) else [0] * 256
            fo.write(f"{jb['mask']} " + ' '.join(map(str, counts)) + '\n')
    subprocess.run([BIN, os.path.join(d, 'in.txt'), os.path.join(d, 'out.txt')], check=True)
    lines = open(os.path.join(d, 'out.txt')).read().split('\n')
    res, li = [], 0
    for jb in jobs:
        _, cyc, err = lines[li].split()
        li += 1
        r = dict(cycles=int(cyc), err=int(err), expect_err=jb['expect_err'], tables=[])
        for t in range(4):
            if not (jb['mask'] >> t) & 1:
                continue
            T = list(map(int, lines[li].split()[1:]))
            Cl = lines[li + 1].split()[2:]
            li += 2
            fam, f = jb['tables'][t]
            nv = T[1]
            got_bits, got_vals = T[2:18], T[18:18 + nv]
            codes = [tuple(map(int, x.split(':'))) for x in Cl]
            ent = dict(family=fam, nsym=sum(1 for x in f if x), over16=False, ok=True)
            if not jb['expect_err']:
                ent['over16'] = max(HO.code_sizes(f)) > 16
                exp_bits, exp_vals = O.c_gen_optimal_table(f)
                ok = got_bits == exp_bits and got_vals == exp_vals
                dc = HO.derived_codes(exp_bits, exp_vals)
                for s in range(256):
                    want = (dc[s][1], dc[s][0]) if s in dc else (0, 0)
                    if s not in dc:
                        ok &= codes[s][0] == 0
                    else:
                        ok &= codes[s] == want
                ent['ok'] = ok
            r['tables'].append(ent)
        res.append(r)
    return res


def main():
    n = int(os.environ.get('G2_RTL_N', '12000'))
    t0 = time.time()
    jobs = make_jobs(n, 4101)
    chunks = [(i, jobs[i::os.cpu_count()]) for i in range(os.cpu_count())]
    with Pool(len(chunks)) as p:
        out = [r for rs in p.map(run_chunk, chunks) for r in rs]
    normal = [r for r in out if not r['expect_err']]
    tabs = [e for r in normal for e in r['tables']]
    mism = sum(1 for e in tabs if not e['ok'])
    errflags_ok = all(r['err'] == 1 for r in out if r['expect_err']) and all(r['err'] == 0 for r in normal)
    single = [r for r in normal if len(r['tables']) == 4]
    cyc = sorted(r['cycles'] for r in single)
    res = dict(distributions=len(tabs), mismatches=mism, over16=sum(e['over16'] for e in tabs),
               overflow_jobs=len(out) - len(normal), err_flag_ok=errflags_ok,
               cycles_4_tables=dict(min=cyc[0], median=cyc[len(cyc) // 2], max=cyc[-1]),
               seconds=round(time.time() - t0, 1))
    res['pass_'] = res['distributions'] >= 10000 and mism == 0 and errflags_ok
    json.dump(res, open(os.path.join(ROOT, 'reports', 'opt_tgen.json'), 'w'), indent=1)
    md = ['# v4.0 G2 (RTL): huff_opt table generator == libjpeg-turbo jpeg_gen_optimal_table()', '',
          f"Verilator `rtl/huff_opt.sv`, {res['distributions']} distributions (4 per generation run), oracle = the C "
          f"function via ctypes: **{mism} mismatches** in BITS / HUFFVAL / code RAM; {res['over16']} distributions "
          f"need the Annex K.2 adjustment (unadjusted length > 16). Error flag for lengths > 32: "
          f"{'OK' if errflags_ok else 'WRONG'} ({res['overflow_jobs']} runs).", '',
          f"Generation cycles for 4 random tables: min {cyc[0]}, median {cyc[len(cyc) // 2]}, max {cyc[-1]}.", '',
          f"Overall: **{'PASS' if res['pass_'] else 'FAIL'}** ({res['seconds']} s)"]
    open(os.path.join(ROOT, 'reports', 'opt_tgen.md'), 'w').write('\n'.join(md) + '\n')
    print('\n'.join(md))
    sys.exit(0 if res['pass_'] else 1)


if __name__ == '__main__':
    main()
