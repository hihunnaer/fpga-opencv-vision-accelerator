#!/usr/bin/env python3
"""make opt_perf (v4.0 gate G4): cost and gain of two-pass optimized Huffman coding.

Full-rate input (no TVALID gaps) and TREADY 100 %, photo frames 320x240 and 640x480 (plus a
noise frame), gray / 4:4:4 / 4:2:0, q 50 / 75 / 95. For each frame: CYCLES of a standard-table
run and of an optimized run (pass-1 start to the last output byte, both copies streamed back
to back), OPT_CYCLES (table generation), output bytes. Outputs are checked byte-exact against
Pillow (standard / optimize=True) as in opt_sim. Writes reports/opt_perf.{json,md}.
"""
import json
import os
import sys
from multiprocessing import Pool

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE]
import run_opt_cases as ROC  # noqa: E402

FRAMES = [('chelsea', 320, 240), ('astronaut', 640, 480), ('coffee', 640, 480), ('noise', 320, 240)]


def main():
    cl, i = [], 9000
    for content, w, h in FRAMES:
        for mode in ('gray', '444', '420'):
            for q in (50, 75, 95):
                cl.append(dict(i=i, mode=mode, w=w, h=h, q=q, content=content, profile='100', gap=0, seed=i))
                i += 1
    with Pool(os.cpu_count()) as p:
        rows = p.map(ROC.run_case, cl, chunksize=1)
    ok = all(r['opt_match'] and r['std_match'] for r in rows)
    for r in rows:
        r['extra_cycles'] = r['opt_cycles'] - r['std_cycles']
        r['ratio'] = round(r['opt_cycles'] / r['std_cycles'], 3)
        r['size_pct'] = round(100 * (1 - r['opt_bytes'] / r['std_bytes']), 2)
        r['px'] = r['w'] * r['h']
    json.dump(dict(rows=rows, pass_=ok), open(os.path.join(ROOT, 'reports', 'opt_perf.json'), 'w'), indent=1)
    md = ['# v4.0 G4: two-pass optimized Huffman coding, cost and gain', '',
          'TREADY 100 %, no input gaps; CYCLES = pass-1 start to the last output byte (both copies streamed back to '
          'back); gen = OPT_CYCLES (4 tables, or 2 for gray); size = optimized vs standard tables. '
          f"All outputs byte-exact vs Pillow: **{'yes' if ok else 'NO'}**.", '',
          '| frame | mode | q | std cycles | opt cycles | x | extra cycles | gen cycles | std bytes | opt bytes | smaller |',
          '|---|---|---|---|---|---|---|---|---|---|---|']
    for r in rows:
        md.append(f"| {r['content']} {r['w']}x{r['h']} | {r['mode']} | {r['q']} | {r['std_cycles']} | {r['opt_cycles']} | "
                  f"{r['ratio']} | {r['extra_cycles']} | {r['opt_gen_cycles']} | {r['std_bytes']} | {r['opt_bytes']} | {r['size_pct']} % |")
    photo = [r for r in rows if r['content'] != 'noise']
    gen = [r['opt_gen_cycles'] for r in rows]
    md += ['', f"Photos: size {min(r['size_pct'] for r in photo)} .. {max(r['size_pct'] for r in photo)} % smaller "
           f"(mean {sum(r['size_pct'] for r in photo) / len(photo):.1f} %); time x{min(r['ratio'] for r in photo)} .. "
           f"x{max(r['ratio'] for r in photo)}. Table generation {min(gen)} .. {max(gen)} cycles "
           f"({min(gen) / 50e3:.2f} .. {max(gen) / 50e3:.2f} ms at 50 MHz)."]
    open(os.path.join(ROOT, 'reports', 'opt_perf.md'), 'w').write('\n'.join(md) + '\n')
    print('\n'.join(md))
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
