#!/usr/bin/env python3
"""make opt_sim (v4.0 gates G3, G4): the encoder RTL with CTRL.OPTIMIZE == Pillow optimize=True.

Each case streams the frame twice (pass 1 counts, pass 2 encodes) through the Verilator harness
with random input gaps (TVALID) and a random output TREADY profile; the output file must equal
Pillow's save(..., optimize=True) and golden/jpeg_enc_opt.py byte for byte. Gray / 4:4:4 /
4:2:0 (the RTL's modes), q 1..100, odd sizes, photo / noise / flat / ramp / checker content.
Also records, per case, the CYCLES register (pass-1 start to the last output byte), the table
generation cycles (OPT_CYCLES), a standard-table run of the same frame for the cycle and size
comparison (G4), and decodes every optimized file with the decoder RTL (pixels == Pillow).
Writes reports/opt_sim.{json,md}.
"""
import io
import json
import os
import sys
import time
from multiprocessing import Pool

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, os.path.join(ROOT, 'golden')]
import numpy as np  # noqa: E402
from PIL import Image, ImageFile  # noqa: E402

# Pillow sizes its optimize buffer at w*h bytes (2x for q >= 95); an incompressible frame does not
# fit ("broken data stream"). _save uses max(MAXBLOCK, that size).
ImageFile.MAXBLOCK = 1 << 26
import cases as C  # noqa: E402
import jpeg_enc_opt as E  # noqa: E402
import jpeg_ref as jr  # noqa: E402
import run_cases as RC  # noqa: E402
import run_dec_cases as RD  # noqa: E402

RC.REG['OPT_CYCLES'] = 0x38
CTRL_OPT = 0x10
WORK = os.path.join(ROOT, 'build', 'opt_runs')
SIZES = [(1, 1), (7, 5), (8, 8), (9, 17), (16, 16), (17, 9), (23, 31), (33, 17), (40, 24), (47, 33),
         (64, 48), (71, 53), (97, 61), (113, 87), (160, 120), (3, 40), (130, 2), (256, 64), (320, 240)]
CONTENTS = ['chelsea', 'astronaut', 'coffee', 'camera', 'noise', 'ramp', 'checker', 'blockdc', 'flat_rand']
QS = [1, 5, 10, 25, 50, 75, 85, 90, 95, 100]
PROFILES = ['bursty', '50', '10', '90', 'bursty']


def cases(n, seed):
    rng = np.random.default_rng(seed)
    out = []
    for i in range(n):
        mode = ['gray', '444', '420'][i % 3]
        w, h = SIZES[int(rng.integers(len(SIZES)))]
        out.append(dict(i=i, mode=mode, w=w, h=h, q=int(QS[int(rng.integers(len(QS)))]) if i % 4 else int(rng.integers(1, 101)),
                        content=CONTENTS[int(rng.integers(len(CONTENTS)))], profile=PROFILES[i % len(PROFILES)],
                        gap=int(rng.choice([0, 10, 30])), seed=1000 + i))
    return out


def script(c, pnm, opt):
    color = '420' if c['mode'] == '420' else (c['mode'] == '444')
    qt = [jr.quality_table(c['q']), jr.quality_table(c['q'], True)]
    L = RC.config_lines(c['w'], c['h'], color, qt)
    if opt:
        L = [ln if not (ln.startswith(f"W 0x{RC.REG['CTRL']:02X}") and 'soft_reset' not in ln)
             else _or_ctrl(ln, CTRL_OPT) for ln in L]
        L += [f'FRAME {pnm}', f'FRAME {pnm}']          # pass 1, pass 2: the same image twice
    else:
        L += [f'FRAME {pnm}']
    L += ['WAIT_IDLE'] + RC.readback_lines(RC.READBACK + ['OPT_CYCLES'])
    return '\n'.join(L) + '\n'


def _or_ctrl(line, bit):
    parts = line.split()
    v = int(parts[2], 16) | bit
    return f"W {parts[1]} 0x{v:X}   # {'enable' if v & 1 else 'disabled'}, OPTIMIZE"


def pillow(img, c):
    kw = dict(quality=c['q'], optimize=True)
    if c['mode'] != 'gray':
        kw['subsampling'] = 0 if c['mode'] == '444' else 2
    b = io.BytesIO()
    Image.fromarray(img).save(b, 'JPEG', **kw)
    return b.getvalue()


def run_case(c, coverage=None):
    d = os.path.join(WORK, f"c{c['i']:04d}")
    os.makedirs(d, exist_ok=True)
    img = C.make_image(c['content'], c['w'], c['h'], c['mode'] != 'gray', seed=c['i'])
    pnm = os.path.join(d, 'img.pnm')
    RC.write_pnm(pnm, img)
    ref = pillow(img, c)
    qt = [jr.quality_table(c['q']), jr.quality_table(c['q'], True)]
    gold = E.encode(img, qt, c['mode'], True)['jpeg']
    row = dict(c, golden_eq_pillow=gold == ref, bytes=len(ref))
    for opt in (True, False):
        od = os.path.join(d, 'opt' if opt else 'std')
        os.makedirs(od, exist_ok=True)
        sp = os.path.join(od, 'script.txt')
        open(sp, 'w').write(script(c, pnm, opt))
        res, regs = RC.run_harness(sp, od, seed=c["seed"], profile=c["profile"], gap=c["gap"], timeout=600,
                                   coverage=os.path.join(coverage, f"opt_{c['i']}_{int(opt)}.dat") if coverage else None)
        rc = res["rc"]
        f = os.path.join(od, 'out_0.jpg')
        out = open(f, 'rb').read() if os.path.exists(f) else b''
        nfiles = len([x for x in os.listdir(od) if x.startswith('out_')])
        key = 'opt' if opt else 'std'
        row[f'{key}_rc'] = rc
        row[f'{key}_files'] = nfiles
        row[f'{key}_cycles'] = regs.get('CYCLES')
        row[f'{key}_bytes'] = len(out)
        row[f'{key}_status'] = regs.get('STATUS')
        if opt:
            row['opt_match'] = out == ref
            row['opt_gen_cycles'] = regs.get('OPT_CYCLES')
            row['opt_file'] = f
        else:
            b = io.BytesIO()
            kw = dict(quality=c['q'])
            if c['mode'] != 'gray':
                kw['subsampling'] = 0 if c['mode'] == '444' else 2
            Image.fromarray(img).save(b, 'JPEG', **kw)
            row['std_match'] = out == b.getvalue()
    return row


def _std_pillow(img, mode, q):
    b = io.BytesIO()
    kw = dict(quality=q)
    if mode != 'gray':
        kw['subsampling'] = 0 if mode == '444' else 2
    Image.fromarray(img).save(b, 'JPEG', **kw)
    return b.getvalue()


def directed(coverage=None):
    """Control-path scenarios; each lists frames (img, opt) and the expected output files."""
    d0 = os.path.join(WORK, 'directed')
    os.makedirs(d0, exist_ok=True)
    q = 75
    qt = [jr.quality_table(q), jr.quality_table(q, True)]

    def img(content, w, h, mode, seed):
        return C.make_image(content, w, h, mode != 'gray', seed=seed)

    def ctrl(mode, opt):
        m = {'gray': 0, '444': 4, '420': 8}[mode]
        return f"W 0x{RC.REG['CTRL']:02X} 0x{m | 1 | (CTRL_OPT if opt else 0):X}"

    def cfg(mode, w, h):
        color = '420' if mode == '420' else (mode == '444')
        return RC.config_lines(w, h, color, qt)

    A = ('chelsea', 40, 24)
    B = ('coffee', 33, 17)
    sc = []
    # 1. two optimized files back to back
    a, b = img(*A, '444', 1), img(*B, '444', 2)
    sc.append(('two_files', '444', [cfg('444', 40, 24)[:-1] + [ctrl('444', 1)], ('F', a), ('F', a), ('WAIT',),
                                    ('W', f"W 0x{RC.REG['WIDTH']:02X} 33"), ('W', f"W 0x{RC.REG['HEIGHT']:02X} 17"),
                                    ('F', b), ('F', b)],
               [('opt', a), ('opt', b)], 0))
    # 2. optimized, then OPTIMIZE off: standard tables again
    a, b = img(*A, 'gray', 3), img(*A, 'gray', 4)
    sc.append(('opt_then_std', 'gray', [cfg('gray', 40, 24)[:-1] + [ctrl('gray', 1)], ('F', a), ('F', a), ('WAIT',),
                                         ('W', ctrl('gray', 0)), ('F', b)],
               [('opt', a), ('std', b)], 0))
    # 3. size changes after pass 1: that frame becomes a new pass 1 (the first is abandoned)
    a, b = img(*A, '420', 5), img(*B, '420', 6)
    sc.append(('size_change', '420', [cfg('420', 40, 24)[:-1] + [ctrl('420', 1)], ('F', a), ('WAIT',),
                                       ('W', f"W 0x{RC.REG['WIDTH']:02X} 33"), ('W', f"W 0x{RC.REG['HEIGHT']:02X} 17"),
                                       ('F', b), ('F', b)],
               [('opt', b)], 0))
    # 4. copies differ (flat pass 1, noise pass 2): STATUS bit13, no hang; the next pair is exact
    a, b, c = img('flat_rand', 40, 24, '444', 7), img('noise', 40, 24, '444', 8), img(*A, '444', 9)
    sc.append(('copies_differ', '444', [cfg('444', 40, 24)[:-1] + [ctrl('444', 1)], ('F', a), ('F', b), ('WAIT',),
                                         ('F', c), ('F', c)],
               [('any', None), ('opt', c)], 1 << 13))
    # 5. soft reset between the passes: start over, exact
    a = img(*A, '420', 10)
    sc.append(('softreset_between', '420', [cfg('420', 40, 24)[:-1] + [ctrl('420', 1)], ('F', a), ('WAIT',),
                                             ('W', f"W 0x{RC.REG['CTRL']:02X} 0x{CTRL_OPT | 8 | 2:X}"), ('WAIT',),
                                             ('W', ctrl('420', 1)), ('F', a), ('F', a)],
               [('opt', a)], 0))
    out = []
    for name, mode, steps, expect, status_bits in sc:
        d = os.path.join(d0, name)
        os.makedirs(d, exist_ok=True)
        L, k = [], 0
        for st in steps:
            if isinstance(st, list):
                L += st
            elif st[0] == 'F':
                pnm = os.path.join(d, f'f{k}.pnm')
                RC.write_pnm(pnm, st[1])
                L.append(f'FRAME {pnm}')
                k += 1
            elif st[0] == 'WAIT':
                L.append('WAIT_IDLE')
            else:
                L.append(st[1])
        L += ['WAIT_IDLE'] + RC.readback_lines(RC.READBACK + ['OPT_CYCLES'])
        sp = os.path.join(d, 'script.txt')
        open(sp, 'w').write('\n'.join(L) + '\n')
        res, regs = RC.run_harness(sp, d, seed=7, profile='bursty', gap=20, timeout=600,
                                   coverage=os.path.join(coverage, f'opt_dir_{name}.dat') if coverage else None)
        files = sorted(x for x in os.listdir(d) if x.startswith('out_'))
        ok = len(files) == len(expect) and res['rc'] == 0
        for (kind, im), f in zip(expect, files):
            data = open(os.path.join(d, f), 'rb').read()
            if kind == 'opt':
                ok &= data == pillow(im, dict(q=q, mode=mode))
            elif kind == 'std':
                ok &= data == _std_pillow(im, mode, q)
        ok &= (regs.get('STATUS', 0) & (1 << 13)) == status_bits
        out.append(dict(name=name, ok=bool(ok), files=len(files), expected=len(expect), status=regs.get('STATUS')))
    return out


def decode_check(rows):
    """Decoder RTL on every optimized file: pixels == Pillow's decode."""
    d = os.path.join(WORK, 'dec')
    os.makedirs(d, exist_ok=True)
    ok = 0
    files = [(r['opt_file'], 'gray' if r['mode'] == 'gray' else 'rgb') for r in rows if r['opt_match']]
    for k in range(0, len(files), 40):
        grp = files[k:k + 40]
        dd = os.path.join(d, f'g{k}')
        os.makedirs(dd, exist_ok=True)
        sp = os.path.join(dd, 'script.txt')
        open(sp, 'w').write('\n'.join(RD.setup_lines() + [RD.file_line(f, fm) for f, fm in grp] + ['WAIT_IDLE']) + '\n')
        RD.run_dec(sp, dd, seed=k + 1, profile='bursty', max_cycles=200_000_000)
        for j, (f, _) in enumerate(grp):
            got = RD.read_frame(dd, j)
            ref = np.asarray(Image.open(f))
            ok += got is not None and got.shape == ref.shape and bool((got == ref).all())
    return ok, len(files)


def coverage_main(dat):
    """Called by scripts/coverage.py: a few optimize cases + the directed scenarios on the coverage build."""
    cl = cases(12, 4301)
    rows = [run_case(c, dat) for c in cl]
    dr = directed(dat)
    ok = all(r['opt_match'] for r in rows) and all(r['ok'] for r in dr)
    print(f"coverage optimize runs: {sum(r['opt_match'] for r in rows)}/{len(rows)} exact, directed "
          f"{sum(r['ok'] for r in dr)}/{len(dr)}")
    return 0 if ok else 1


def main():
    if len(sys.argv) > 2 and sys.argv[1] == '--coverage':
        sys.exit(coverage_main(sys.argv[2]))
    n = int(os.environ.get('OPT_N', '150'))
    t0 = time.time()
    cl = cases(n, 4201)
    with Pool(os.cpu_count()) as p:
        rows = p.map(run_case, cl, chunksize=2)
    dec_ok, dec_n = decode_check(rows)
    dr = directed()
    good = [r for r in rows if r['opt_match'] and r['opt_rc'] == 0 and r['opt_files'] == 1]
    std_ok = sum(1 for r in rows if r['std_match'] and r['std_rc'] == 0)
    gold_ok = sum(1 for r in rows if r['golden_eq_pillow'])
    res = dict(directed=dr, cases=len(rows), opt_exact=len(good), std_exact=std_ok, golden_eq_pillow=gold_ok,
               decoder_exact=dec_ok, decoder_files=dec_n, seconds=round(time.time() - t0, 1))
    tot_o = sum(r['opt_bytes'] for r in rows)
    tot_s = sum(r['std_bytes'] for r in rows)
    res['bytes_opt'], res['bytes_std'] = tot_o, tot_s
    res['size_reduction_pct'] = round(100 * (1 - tot_o / tot_s), 2)
    perf = []
    for r in rows:
        if r['opt_cycles'] and r['std_cycles']:
            perf.append(dict(i=r['i'], mode=r['mode'], w=r['w'], h=r['h'], q=r['q'], content=r['content'], profile=r['profile'],
                             opt_cycles=r['opt_cycles'], std_cycles=r['std_cycles'], gen_cycles=r['opt_gen_cycles'],
                             opt_bytes=r['opt_bytes'], std_bytes=r['std_bytes']))
    res['perf'] = perf
    res['rows'] = rows
    res['pass_'] = len(good) == len(rows) >= 100 and std_ok == len(rows) and gold_ok == len(rows) and dec_ok == dec_n and all(r['ok'] for r in dr)
    json.dump(res, open(os.path.join(ROOT, 'reports', 'opt_sim.json'), 'w'), indent=1)
    md = ['# v4.0 G3: encoder RTL with OPTIMIZE == Pillow optimize=True', '',
          f"{len(rows)} cases (gray / 4:4:4 / 4:2:0, q 1..100, sizes 1x1 .. 320x240), each frame streamed twice, "
          f"random TVALID gaps and TREADY profiles (bursty / 50 / 10 / 90 %):", '',
          f"* optimized output == Pillow optimize=True byte for byte: **{len(good)}/{len(rows)}**",
          f"* same frames with OPTIMIZE = 0 == Pillow (standard tables): {std_ok}/{len(rows)}",
          f"* golden == Pillow on the same frames: {gold_ok}/{len(rows)}",
          f"* decoder RTL on every optimized file, pixels == Pillow decode: {dec_ok}/{dec_n}",
          f"* size: optimized {tot_o} bytes vs standard {tot_s} bytes (**{res['size_reduction_pct']} % smaller**)",
          f"* directed control-path scenarios: {sum(r['ok'] for r in dr)}/{len(dr)} ("
          + ', '.join(f"{r['name']} {'ok' if r['ok'] else 'FAIL'}" for r in dr) + ')', '',
          f"Overall: **{'PASS' if res['pass_'] else 'FAIL'}** ({res['seconds']} s)"]
    open(os.path.join(ROOT, 'reports', 'opt_sim.md'), 'w').write('\n'.join(md) + '\n')
    print('\n'.join(md))
    for r in rows:
        if not (r['opt_match'] and r['std_match']):
            print('BAD', {k: r[k] for k in ('i', 'mode', 'w', 'h', 'q', 'content', 'profile', 'opt_match', 'std_match',
                                             'opt_rc', 'opt_files', 'opt_bytes', 'bytes', 'opt_status')})
    sys.exit(0 if res['pass_'] else 1)


if __name__ == '__main__':
    main()
