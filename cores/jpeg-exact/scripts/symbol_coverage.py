#!/usr/bin/env python3
"""Annex-K Huffman symbol coverage per table over every case whose RTL file is
SHA-identical (reports/sha_table.csv). Identical files imply identical symbol
streams, so the symbols are taken from the golden model's tap.
Writes reports/symbol_coverage.{json,md}. Metric only (not a gate)."""
import csv
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, 'golden'))
import jpeg_ref as jr  # noqa: E402
import cases as C  # noqa: E402


def main():
    summ = json.load(open(os.path.join(ROOT, 'reports', 'sim_summary.json')))
    if summ.get('campaign') != 'full' or summ.get('filtered'):
        sys.exit('symbol_coverage: reports/sha_table.csv is not from an unfiltered full campaign (run make sim first)')
    ok = {}
    with open(os.path.join(ROOT, 'reports', 'sha_table.csv')) as f:
        for r in csv.DictReader(f):
            ok.setdefault(r['case'], True)
            ok[r['case']] &= r['match'] == 'True'
    seen = {('dc', 0): set(), ('dc', 1): set(), ('ac', 0): set(), ('ac', 1): set()}
    used = 0
    for case in C.case_list():
        if not ok.get(case['name']) or case['w'] * case['h'] > 640 * 480:
            continue
        used += 1
        img = C.make_image(case['content'], case['w'], case['h'], case['color'])
        t = jr.encode(img, case['qt'])
        for syms, comp in zip(t['symbols'], t['comp']):
            tbl = 0 if comp == 0 else 1
            for run, size, _ in syms:
                if run < 0:
                    seen[('dc', tbl)].add(size)
                else:
                    seen[('ac', tbl)].add((run << 4) | size)
    res = {'cases_used': used}
    md = ['# Annex-K symbol coverage (metric, not a gate)', '',
          f'Cases used: {used} SHA-identical RTL cases (<= 640x480).', '',
          '| table | covered | total | % | missing |', '|---|---|---|---|---|']
    for (kind, tbl), s in seen.items():
        allsyms = set(jr.DC_CODES[tbl] if kind == 'dc' else jr.AC_CODES[tbl])
        miss = sorted(allsyms - s)
        name = f"{kind.upper()} {'luma' if tbl == 0 else 'chroma'}"
        extra = ''
        if kind == 'ac':
            extra = f" (ZRL {'yes' if 0xF0 in s else 'no'}, EOB {'yes' if 0x00 in s else 'no'})"
        res[name] = dict(covered=len(s & allsyms), total=len(allsyms), missing=[hex(m) for m in miss])
        md.append(f"| {name}{extra} | {len(s & allsyms)} | {len(allsyms)} | {100 * len(s & allsyms) / len(allsyms):.1f} | "
                  f"{' '.join('%02X' % m for m in miss[:40])}{' ...' if len(miss) > 40 else ''} |")
    os.makedirs(os.path.join(ROOT, 'reports'), exist_ok=True)
    json.dump(res, open(os.path.join(ROOT, 'reports', 'symbol_coverage.json'), 'w'), indent=1)
    open(os.path.join(ROOT, 'reports', 'symbol_coverage.md'), 'w').write('\n'.join(md) + '\n')
    print('\n'.join(md))


if __name__ == '__main__':
    main()
