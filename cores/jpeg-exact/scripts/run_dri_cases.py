#!/usr/bin/env python3
"""make dri_sim (v4.2): the encoder RTL with RESTART (0x3C) != 0 == Pillow restart_marker_blocks.

R1  >= 100 frames: gray / 4:4:4 / 4:2:0, baseline and OPTIMIZE alternating, q 1..100, odd sizes,
    restart intervals 1 .. 65535 MCUs (incl. interval == MCU count and > MCU count), random TVALID
    gaps and TREADY profiles. Output must equal Pillow save(..., restart_marker_blocks=ri[, optimize])
    and golden/jpeg_enc_opt.py byte for byte.
R2  every RTL file decoded by the decoder RTL: pixels == Pillow's decode.
R3  directed: RESTART readback; DRI frame then RESTART=0 frame on the same core; OPTIMIZE + DRI then
    baseline + DRI; PROGRESSIVE ignores RESTART (file == Pillow progressive=True, no DRI).
Writes reports/dri_sim.{json,md}.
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
from PIL import Image  # noqa: E402
import cases as C  # noqa: E402
import jpeg_enc_opt as E  # noqa: E402
import jpeg_ref as jr  # noqa: E402
import run_cases as RC  # noqa: E402
import run_dec_cases as RD  # noqa: E402

CTRL_OPT, CTRL_PROG = 0x10, 0x20
WORK = os.path.join(ROOT, 'build', 'dri_runs')
SIZES = [(1, 1), (7, 5), (8, 8), (9, 17), (16, 16), (17, 9), (23, 31), (33, 17), (40, 24), (47, 33),
         (64, 48), (71, 53), (97, 61), (113, 87), (160, 120), (3, 40), (130, 2), (200, 150)]
CONTENTS = ['chelsea', 'astronaut', 'coffee', 'camera', 'noise', 'ramp', 'checker', 'blockdc', 'flat_rand']
QS = [1, 5, 10, 25, 50, 75, 85, 90, 95, 100]
PROFILES = ['bursty', '50', '10', '90', 'bursty']


def nmcu(mode, w, h):
    if mode == '420':
        return ((w + 15) // 16) * ((h + 15) // 16)
    return ((w + 7) // 8) * ((h + 7) // 8)


def cases(n, seed):
    rng = np.random.default_rng(seed)
    out = []
    for i in range(n):
        mode = ['gray', '444', '420'][i % 3]
        w, h = SIZES[int(rng.integers(len(SIZES)))]
        m = nmcu(mode, w, h)
        k = i % 8
        ri = [1, 2, 3, 7, m, m + 1, 65535, int(rng.integers(1, max(2, m)))][k]
        out.append(dict(i=i, mode=mode, w=w, h=h, ri=int(min(max(ri, 1), 65535)), opt=bool((i // 3) % 2),
                        q=int(QS[int(rng.integers(len(QS)))]) if i % 4 else int(rng.integers(1, 101)),
                        content=CONTENTS[int(rng.integers(len(CONTENTS)))], profile=PROFILES[i % len(PROFILES)],
                        gap=int(rng.choice([0, 10, 30])), seed=3000 + i))
    return out


def ctrl_or(L, bit):
    out = []
    for ln in L:
        if ln.startswith(f"W 0x{RC.REG['CTRL']:02X}") and 'soft_reset' not in ln:
            p = ln.split()
            ln = f"W {p[1]} 0x{int(p[2], 16) | bit:X}"
        out.append(ln)
    return out


def cfg(mode, w, h, q, ri, opt=False, prog=False):
    color = '420' if mode == '420' else (mode == '444')
    L = RC.config_lines(w, h, color, [jr.quality_table(q), jr.quality_table(q, True)])
    L = ctrl_or(L, (CTRL_OPT if opt else 0) | (CTRL_PROG if prog else 0))
    # RESTART before the enabling CTRL write is not required (latched at frame start), but put it first
    return [f"W 0x{RC.REG['RESTART']:02X} {ri}"] + L


def frames(pnm, opt):
    return [f'FRAME {pnm}'] * (2 if opt else 1)


def pillow(img, mode, q, **kw):
    kw = dict(quality=q, **kw)
    if mode != 'gray':
        kw['subsampling'] = 0 if mode == '444' else 2
    b = io.BytesIO()
    Image.fromarray(img).save(b, 'JPEG', **kw)
    return b.getvalue()


def ref_kw(ri, opt):
    kw = dict(restart_marker_blocks=ri) if ri else {}
    if opt:
        kw['optimize'] = True
    return kw


def run_case(c, coverage=None):
    d = os.path.join(WORK, f"c{c['i']:04d}")
    os.makedirs(d, exist_ok=True)
    img = C.make_image(c['content'], c['w'], c['h'], c['mode'] != 'gray', seed=c['i'])
    pnm = os.path.join(d, 'img.pnm')
    RC.write_pnm(pnm, img)
    sp = os.path.join(d, 'script.txt')
    L = cfg(c['mode'], c['w'], c['h'], c['q'], c['ri'], c['opt']) + frames(pnm, c['opt']) + ['WAIT_IDLE'] + \
        RC.readback_lines(RC.READBACK + ['RESTART'])
    open(sp, 'w').write('\n'.join(L) + '\n')
    res, regs = RC.run_harness(sp, d, seed=c['seed'], profile=c['profile'], gap=c['gap'], timeout=900,
                               coverage=os.path.join(coverage, f"dri_{c['i']}.dat") if coverage else None)
    f = os.path.join(d, 'out_0.jpg')
    out = open(f, 'rb').read() if os.path.exists(f) else b''
    ref = pillow(img, c['mode'], c['q'], **ref_kw(c['ri'], c['opt']))
    gold = E.encode(img, [jr.quality_table(c['q']), jr.quality_table(c['q'], True)], c['mode'], c['opt'], c['ri'])['jpeg']
    nf = len([x for x in os.listdir(d) if x.startswith('out_')])
    return dict(c, match=out == ref and nf == 1, golden_match=gold == ref, rc=res.get('rc'), bytes=len(out),
                ref_bytes=len(ref), rst_markers=sum(1 for k in range(len(ref) - 1) if ref[k] == 0xFF and 0xD0 <= ref[k + 1] <= 0xD7),
                restart_rb=regs.get('RESTART'), cycles=regs.get('CYCLES'), status=regs.get('STATUS'), file=f)


def directed(coverage=None):
    def cov(name):
        return os.path.join(coverage, f'dri_dir_{name}.dat') if coverage else None

    def run(name, L, seed, expect, profile='bursty', gap=10):
        d = os.path.join(WORK, f'dir_{name}')
        os.makedirs(d, exist_ok=True)
        sp = os.path.join(d, 'script.txt')
        open(sp, 'w').write('\n'.join(L) + '\n')
        res, regs = RC.run_harness(sp, d, seed=seed, profile=profile, gap=gap, timeout=900, coverage=cov(name))
        files = sorted(x for x in os.listdir(d) if x.startswith('out_'))
        got = [open(os.path.join(d, x), 'rb').read() for x in files]
        return d, regs, len(got) == len(expect) and all(g == e for g, e in zip(got, expect))

    out = []
    i1 = C.make_image('chelsea', 40, 24, True, seed=11)
    i2 = C.make_image('coffee', 33, 17, True, seed=12)
    os.makedirs(os.path.join(WORK, 'dir_img'), exist_ok=True)
    p1, p2 = os.path.join(WORK, 'dir_img', 'a.pnm'), os.path.join(WORK, 'dir_img', 'b.pnm')
    RC.write_pnm(p1, i1)
    RC.write_pnm(p2, i2)
    # 1. DRI frame then RESTART=0 frame (same core, no reset between) + register readback
    L = cfg('444', 40, 24, 80, 4) + [f'FRAME {p1}', 'WAIT_IDLE'] + RC.readback_lines(['RESTART'], '_A') + \
        [f"W 0x{RC.REG['RESTART']:02X} 0", f'FRAME {p1}', 'WAIT_IDLE'] + RC.readback_lines(['RESTART', 'FRAMES'])
    _, regs, ok = run('dri_then_none', L, 21, [pillow(i1, '444', 80, restart_marker_blocks=4), pillow(i1, '444', 80)])
    ok = ok and regs.get('RESTART_A') == 4 and regs.get('RESTART') == 0
    out.append(dict(name='dri_then_no_dri_and_readback', ok=bool(ok), restart_a=regs.get('RESTART_A'), restart=regs.get('RESTART')))
    # 2. OPTIMIZE + DRI (4:2:0), then baseline + DRI 1 (gray CTRL not changed: 4:2:0 still)
    L = cfg('420', 33, 17, 60, 2, opt=True) + frames(p2, True) + ['WAIT_IDLE'] + \
        ctrl_or([f"W 0x{RC.REG['CTRL']:02X} 0x9"], 0) + [f"W 0x{RC.REG['RESTART']:02X} 1", f'FRAME {p2}', 'WAIT_IDLE'] + RC.readback_lines()
    _, regs, ok = run('opt_dri_then_base_dri', L, 22, [pillow(i2, '420', 60, restart_marker_blocks=2, optimize=True),
                                                        pillow(i2, '420', 60, restart_marker_blocks=1)], profile='50', gap=30)
    out.append(dict(name='optimize_dri_then_baseline_dri', ok=bool(ok)))
    # 3. PROGRESSIVE ignores RESTART
    L = cfg('444', 40, 24, 75, 3, prog=True) + [f'FRAME {p1}', 'WAIT_IDLE'] + RC.readback_lines(['RESTART'])
    _, regs, ok = run('prog_ignores', L, 23, [pillow(i1, '444', 75, progressive=True)])
    out.append(dict(name='progressive_ignores_restart', ok=bool(ok and regs.get('RESTART') == 3)))
    # 5. OPTIMIZE: RESTART changed after pass 1 -> the next frame is a new pass 1 (B45), then pass 2;
    #    exactly one file, == Pillow optimize with the new interval
    L = cfg('444', 40, 24, 75, 0, opt=True) + [f'FRAME {p1}', 'WAIT_IDLE', f"W 0x{RC.REG['RESTART']:02X} 2"] + \
        frames(p1, True) + ['WAIT_IDLE'] + RC.readback_lines()
    _, regs, ok = run('opt_ri_changed_between_passes', L, 25, [pillow(i1, '444', 75, restart_marker_blocks=2, optimize=True)])
    out.append(dict(name='optimize_restart_changed_after_pass1', ok=bool(ok and (regs.get('STATUS', 0) >> 13) & 1 == 0)))
    # 4. restart interval == 1 on gray, heavy back-pressure
    g = C.make_image('noise', 23, 31, False, seed=13)
    pg = os.path.join(WORK, 'dir_img', 'g.pnm')
    RC.write_pnm(pg, g)
    L = cfg('gray', 23, 31, 95, 1) + [f'FRAME {pg}', 'WAIT_IDLE'] + RC.readback_lines()
    _, regs, ok = run('gray_ri1_slow', L, 24, [pillow(g, 'gray', 95, restart_marker_blocks=1)], profile='10', gap=30)
    out.append(dict(name='gray_interval_1_slow_sink', ok=bool(ok)))
    return out


def decode_check(rows):
    """Decoder RTL on every RTL DRI file: pixels == Pillow's decode."""
    d = os.path.join(WORK, 'dec')
    os.makedirs(d, exist_ok=True)
    ok = 0
    files = [(r['file'], 'gray' if r['mode'] == 'gray' else 'rgb') for r in rows if r['match']]
    for k in range(0, len(files), 40):
        grp = files[k:k + 40]
        dd = os.path.join(d, f'g{k}')
        os.makedirs(dd, exist_ok=True)
        sp = os.path.join(dd, 'script.txt')
        open(sp, 'w').write('\n'.join(RD.setup_lines() + [RD.file_line(f, fm) for f, fm in grp] + ['WAIT_IDLE']) + '\n')
        RD.run_dec(sp, dd, seed=k + 7, profile='bursty', max_cycles=200_000_000)
        for j, (f, _) in enumerate(grp):
            got = RD.read_frame(dd, j)
            ref = np.asarray(Image.open(f))
            ok += got is not None and got.shape == ref.shape and bool((got == ref).all())
    return ok, len(files)


def coverage_main(dat):
    """Called by scripts/coverage.py: DRI frames and the directed scenarios on the coverage build."""
    rows = [run_case(c, coverage=dat) for c in cases(12, 4801)]
    dr = directed(dat)
    ok = all(r['match'] for r in rows) and all(x['ok'] for x in dr)
    print(f"coverage DRI runs: {sum(r['match'] for r in rows)}/{len(rows)} exact, directed {sum(x['ok'] for x in dr)}/{len(dr)}")
    return 0 if ok else 1


def main():
    if len(sys.argv) > 2 and sys.argv[1] == '--coverage':
        sys.exit(coverage_main(sys.argv[2]))
    n = int(os.environ.get('DRI_N', '120'))
    t0 = time.time()
    with Pool(os.cpu_count()) as p:
        rows = p.map(run_case, cases(n, 4801), chunksize=2)
    dr = directed()
    dec_ok, dec_n = decode_check(rows)
    exact = sum(1 for r in rows if r['match'] and r['rc'] == 0)
    gold = sum(1 for r in rows if r['golden_match'])
    rb = sum(1 for r in rows if r['restart_rb'] == r['ri'])
    res = dict(cases=len(rows), exact=exact, golden_exact=gold, readback_ok=rb, decoder_exact=dec_ok, decoder_files=dec_n,
               directed=dr, rows=[{k: v for k, v in r.items() if k != 'file'} for r in rows], seconds=round(time.time() - t0, 1))
    res['pass_'] = (exact == len(rows) >= 100 and gold == len(rows) and rb == len(rows) and dec_ok == dec_n == len(rows)
                    and all(x['ok'] for x in dr))
    json.dump(res, open(os.path.join(ROOT, 'reports', 'dri_sim.json'), 'w'), indent=1)
    nopt = sum(1 for r in rows if r['opt'])
    md = ['# v4.2 R1-R3: encoder RTL with RESTART (DRI / RSTn) == Pillow restart_marker_blocks', '',
          f"* R1: {len(rows)} frames (gray / 4:4:4 / 4:2:0; {nopt} OPTIMIZE, {len(rows) - nopt} baseline; q 1..100; "
          f"intervals {min(r['ri'] for r in rows)}..{max(r['ri'] for r in rows)} MCUs; "
          f"{sum(r['rst_markers'] for r in rows)} RSTn markers in total), random TVALID gaps and TREADY profiles: "
          f"**{exact}/{len(rows)} byte-exact** (golden == Pillow: {gold}/{len(rows)}; RESTART readback {rb}/{len(rows)})",
          f"* R2: decoder RTL on every file, pixels == Pillow decode: **{dec_ok}/{dec_n}**",
          '* R3 directed: ' + ', '.join(f"{x['name']} {'ok' if x['ok'] else 'FAIL'}" for x in dr), '',
          '| mode | opt | frames | exact | RSTn markers |', '|---|---|---|---|---|']
    for m in ('gray', '444', '420'):
        for o in (False, True):
            s = [r for r in rows if r['mode'] == m and r['opt'] == o]
            md.append(f"| {m} | {'yes' if o else 'no'} | {len(s)} | {sum(r['match'] for r in s)} | {sum(r['rst_markers'] for r in s)} |")
    md += ['', f"Overall: **{'PASS' if res['pass_'] else 'FAIL'}** ({res['seconds']} s)"]
    open(os.path.join(ROOT, 'reports', 'dri_sim.md'), 'w').write('\n'.join(md) + '\n')
    print('\n'.join(md))
    for r in rows:
        if not r['match']:
            print('BAD', {k: r[k] for k in ('i', 'mode', 'opt', 'w', 'h', 'q', 'ri', 'content', 'profile', 'rc', 'bytes', 'ref_bytes', 'status')})
    sys.exit(0 if res['pass_'] else 1)


if __name__ == '__main__':
    main()
