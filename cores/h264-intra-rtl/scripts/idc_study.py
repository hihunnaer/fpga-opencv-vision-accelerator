#!/usr/bin/env python3
"""v2.1 study: how much does the choice of cabac_init_idc matter for this encoder's P pictures?

For the 4 QCIF sequences of rd_cabac.py (IDR + 11 P) and QP 18..42, the golden encodes the GOP with
cabac_init_idc 0, 1 and 2 (the decisions do not depend on it, so only the P slice bytes change).
Policies compared on the P-slice bytes:
  fixed 0 / 1 / 2;  oracle (best idc per picture);  'prev' (the idc that would have been best for the
  previous P picture -- what a causal per-picture selector with 3 bit-count estimators can do).
Output: reports/idc_study.md / .json.
usage: scripts/idc_study.py [--jobs N]
"""
import argparse
import json
import multiprocessing as mp
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
import pframe as pf                          # noqa: E402
from rd_cabac import SEQS, QPS, seq_frames   # noqa: E402


SLR = 0


def run(task):
    name, qp, slr = task
    kind, dx, dy = [s for s in SEQS if s[0] == name][0]
    frames = seq_frames(kind, dx, dy)
    lists = [tuple(np.asarray(p).tolist() for p in f) for f in frames]
    per = []
    for idc in range(3):
        rs = pf.encode_gop(lists, qp, gop=len(lists), cabac=True, cabac_init_idc=idc, i4=True, slice_rows=slr)
        per.append([len(r.bytes) for r in rs[1:]])          # P pictures only
    return name, qp, per


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--jobs', type=int, default=2)
    ap.add_argument('--slice-rows', type=int, default=0)
    a = ap.parse_args()
    tasks = [(s[0], q, a.slice_rows) for s in SEQS for q in QPS]
    suffix = '' if a.slice_rows == 0 else '_slr%d' % a.slice_rows
    with mp.Pool(a.jobs) as p:
        res = p.map(run, tasks)
    tot = {'idc 0': 0, 'idc 1': 0, 'idc 2': 0, 'oracle': 0, 'prev': 0}
    wins = [0, 0, 0]
    rows = []
    for name, qp, per in res:
        n = len(per[0])
        t = {f'idc {i}': sum(per[i]) for i in range(3)}
        best = [min(range(3), key=lambda i: per[i][k]) for k in range(n)]
        t['oracle'] = sum(per[best[k]][k] for k in range(n))
        t['prev'] = sum(per[0 if k == 0 else best[k - 1]][k] for k in range(n))
        for b in best:
            wins[b] += 1
        for k_ in tot:
            tot[k_] += t[k_]
        rows.append((name, qp, t))
    base = tot['idc 0']
    L = ['# v2.1 study: cabac_init_idc choice for P pictures' +
         ('' if a.slice_rows == 0 else ' (slices of %d MB row(s))' % a.slice_rows), '',
         'Golden encoder, 4 QCIF sequences x QP ' + ', '.join(map(str, QPS)) + ', IDR + 11 P each; '
         'bytes of the P slice NAL units (the decisions and the reconstruction do not depend on the idc).', '',
         '| policy | P bytes | vs idc 0 |', '|---|---|---|']
    for k_, v in tot.items():
        L.append(f'| {k_} | {v} | {100.0 * (v - base) / base:+.2f} % |')
    L += ['', f'Best idc per picture: idc 0 {wins[0]}x, idc 1 {wins[1]}x, idc 2 {wins[2]}x.', '',
          '| sequence | QP | idc 0 | idc 1 | idc 2 | oracle | prev |', '|---|---|---|---|---|---|---|']
    for name, qp, t in rows:
        L.append(f"| {name} | {qp} | {t['idc 0']} | {t['idc 1']} | {t['idc 2']} | {t['oracle']} | {t['prev']} |")
    open(os.path.join(ROOT, 'reports', 'idc_study%s.md' % suffix), 'w').write('\n'.join(L) + '\n')
    json.dump({'totals': tot, 'wins': wins, 'rows': rows},
              open(os.path.join(ROOT, 'reports', 'idc_study%s.json' % suffix), 'w'), indent=1)
    print('\n'.join(L[:12]))


if __name__ == '__main__':
    main()
