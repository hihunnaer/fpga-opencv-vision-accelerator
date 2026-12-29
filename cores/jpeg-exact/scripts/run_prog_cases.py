#!/usr/bin/env python3
"""make prog_sim (v4.1 gates P3, P4): the encoder RTL with CTRL.PROGRESSIVE == Pillow progressive=True.

P3  >= 100 frames (gray / 4:4:4 / 4:2:0, q 1..100, odd sizes up to the 1800-block buffer,
    photo / noise / flat / ramp / checker content), random TVALID gaps and TREADY profiles;
    the output must equal Pillow save(..., progressive=True) and golden/jpeg_enc_prog.py byte for
    byte. Directed: a frame larger than the buffer is refused (STATUS bit12) and the next frame is
    exact; PROGRESSIVE then a baseline frame; stress frames on the large-buffer simulation build
    (build/verilator_pbig): correction-bit early EOBRUN and EOBRUN at 0x7FFF.
P4  per frame: CYCLES (SOF to the last byte), coefficient-buffer writes / reads (computed from the
    scan script and the geometry, both passes), buffer size, and the file size against the
    baseline file with optimized tables (Pillow optimize=True).
Writes reports/prog_sim.{json,md}.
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
import cases as C  # noqa: E402
import jpeg_enc_prog as P  # noqa: E402
import jpeg_ref as jr  # noqa: E402
import run_cases as RC  # noqa: E402

ImageFile.MAXBLOCK = 1 << 26
CTRL_PROG = 0x20
CAPB = 1800
WORK = os.path.join(ROOT, 'build', 'prog_runs')
PBIG = os.path.join(ROOT, 'build', 'verilator_pbig', 'Vjpeg_enc_top')
SIZES = [(1, 1), (7, 5), (8, 8), (9, 17), (16, 16), (17, 9), (23, 31), (33, 17), (40, 24), (47, 33),
         (64, 48), (71, 53), (97, 61), (113, 87), (160, 120), (3, 40), (130, 2), (200, 150), (320, 240)]
CONTENTS = ['chelsea', 'astronaut', 'coffee', 'camera', 'noise', 'ramp', 'checker', 'blockdc', 'flat_rand']
QS = [1, 5, 10, 25, 50, 75, 85, 90, 95, 100]
PROFILES = ['bursty', '50', '10', '90', 'bursty']


def blocks(mode, w, h):
    if mode == '420':
        return ((w + 15) // 16) * ((h + 15) // 16) * 6
    return ((w + 7) // 8) * ((h + 7) // 8) * (1 if mode == 'gray' else 3)


def mem_traffic(mode, w, h):
    """Coefficient-buffer writes and reads for the whole file (count + emit passes)."""
    geo = P.Geo(w, h, mode)
    script = P.SCRIPT_GRAY if mode == 'gray' else P.SCRIPT_YCC
    reads = 0
    for cis, Ss, Se, Ah, Al in script:
        if len(cis) == 1 and mode != 'gray':
            nblk = geo.wb[cis[0]] * geo.hb[cis[0]]
        else:
            nblk = blocks(mode, w, h)
        passes = 1 if (Ss == 0 and Ah == 1) else 2
        reads += passes * nblk * (Se - Ss + 1)
    return blocks(mode, w, h) * 64, reads


def cases(n, seed):
    rng = np.random.default_rng(seed)
    out = []
    while len(out) < n:
        i = len(out)
        mode = ['gray', '444', '420'][i % 3]
        w, h = SIZES[int(rng.integers(len(SIZES)))]
        if blocks(mode, w, h) > CAPB:
            continue
        out.append(dict(i=i, mode=mode, w=w, h=h, q=int(QS[int(rng.integers(len(QS)))]) if i % 4 else int(rng.integers(1, 101)),
                        content=CONTENTS[int(rng.integers(len(CONTENTS)))], profile=PROFILES[i % len(PROFILES)],
                        gap=int(rng.choice([0, 10, 30])), seed=2000 + i))
    return out


def cfg(c, prog=True):
    color = '420' if c['mode'] == '420' else (c['mode'] == '444')
    L = RC.config_lines(c['w'], c['h'], color, [jr.quality_table(c['q']), jr.quality_table(c['q'], True)])
    if prog:
        L = [ln if not (ln.startswith(f"W 0x{RC.REG['CTRL']:02X}") and 'soft_reset' not in ln)
             else f"W 0x{RC.REG['CTRL']:02X} 0x{int(ln.split()[2], 16) | CTRL_PROG:X}" for ln in L]
    return L


def pillow(img, mode, q, **kw):
    kw = dict(quality=q, **kw)
    if mode != 'gray':
        kw['subsampling'] = 0 if mode == '444' else 2
    b = io.BytesIO()
    Image.fromarray(img).save(b, 'JPEG', **kw)
    return b.getvalue()


def run_case(c, harness=None, coverage=None):
    d = os.path.join(WORK, c.get('dir', f"c{c['i']:04d}"))
    os.makedirs(d, exist_ok=True)
    img = c.get('img')
    if img is None:
        img = C.make_image(c['content'], c['w'], c['h'], c['mode'] != 'gray', seed=c['i'])
    pnm = os.path.join(d, 'img.pnm')
    RC.write_pnm(pnm, img)
    sp = os.path.join(d, 'script.txt')
    open(sp, 'w').write('\n'.join(cfg(c) + [f'FRAME {pnm}', 'WAIT_IDLE'] + RC.readback_lines()) + '\n')
    res, regs = RC.run_harness(sp, d, seed=c['seed'], profile=c['profile'], gap=c['gap'], timeout=3600,
                               max_cycles=400_000_000, harness=harness,
                               coverage=os.path.join(coverage, f"prog_{c['i']}.dat") if coverage else None)
    f = os.path.join(d, 'out_0.jpg')
    out = open(f, 'rb').read() if os.path.exists(f) else b''
    ref = pillow(img, c['mode'], c['q'], progressive=True)
    gold = P.encode(img, [jr.quality_table(c['q']), jr.quality_table(c['q'], True)], c['mode'])
    base_opt = pillow(img, c['mode'], c['q'], optimize=True)
    wr, rd = mem_traffic(c['mode'], c['w'], c['h'])
    row = {k: v for k, v in c.items() if k != 'img'}
    row.update(match=out == ref, golden_match=gold['jpeg'] == ref, rc=res.get('rc'), bytes=len(out), ref_bytes=len(ref),
               base_opt_bytes=len(base_opt), cycles=regs.get('CYCLES'), status=regs.get('STATUS'),
               blocks=blocks(c['mode'], c['w'], c['h']), coef_writes=wr, coef_reads=rd,
               early=gold['early'], forced=gold['forced'])
    return row


def directed(coverage=None):
    def cov(name):
        return os.path.join(coverage, f'prog_dir_{name}.dat') if coverage else None
    out = []
    # 1. frame larger than the buffer: refused (STATUS bit12), then a fitting frame is exact
    d = os.path.join(WORK, 'dir_too_big')
    os.makedirs(d, exist_ok=True)
    big = dict(mode='420', w=336, h=240, q=75)
    ok_c = dict(mode='420', w=320, h=240, q=75)
    img_b = C.make_image('coffee', 336, 240, True, seed=1)
    img_o = C.make_image('coffee', 320, 240, True, seed=2)
    pb, po = os.path.join(d, 'big.pnm'), os.path.join(d, 'ok.pnm')
    RC.write_pnm(pb, img_b)
    RC.write_pnm(po, img_o)
    L = cfg(big) + [f'FRAME {pb}', 'WAIT_IDLE'] + RC.readback_lines(['STATUS'], '_A') + \
        [f"W 0x{RC.REG['STATUS']:02X} 0x{0x1F00:X}"] + cfg(ok_c)[1:] + [f'FRAME {po}', 'WAIT_IDLE'] + RC.readback_lines(['STATUS', 'FRAMES'])
    sp = os.path.join(d, 'script.txt')
    open(sp, 'w').write('\n'.join(L) + '\n')
    res, regs = RC.run_harness(sp, d, seed=3, profile='bursty', gap=10, timeout=1200, coverage=cov('too_big'))
    files = sorted(x for x in os.listdir(d) if x.startswith('out_'))
    ok = (len(files) == 1 and (regs.get('STATUS_A', 0) >> 12) & 1 == 1
          and open(os.path.join(d, files[0]), 'rb').read() == pillow(img_o, '420', 75, progressive=True))
    out.append(dict(name='too_big_refused_then_exact', ok=bool(ok), status_a=regs.get('STATUS_A'), files=len(files)))
    # 2. progressive, then a baseline frame (PROGRESSIVE off) on the same core
    d = os.path.join(WORK, 'dir_prog_then_base')
    os.makedirs(d, exist_ok=True)
    c1 = dict(mode='444', w=40, h=24, q=80)
    i1 = C.make_image('chelsea', 40, 24, True, seed=4)
    p1 = os.path.join(d, 'a.pnm')
    RC.write_pnm(p1, i1)
    L = cfg(c1) + [f'FRAME {p1}', 'WAIT_IDLE'] + [f"W 0x{RC.REG['CTRL']:02X} 0x5"] + [f'FRAME {p1}', 'WAIT_IDLE'] + RC.readback_lines()
    sp = os.path.join(d, 'script.txt')
    open(sp, 'w').write('\n'.join(L) + '\n')
    res, regs = RC.run_harness(sp, d, seed=5, profile='50', gap=20, timeout=1200, coverage=cov('prog_then_base'))
    files = sorted(x for x in os.listdir(d) if x.startswith('out_'))
    ok = (len(files) == 2 and open(os.path.join(d, files[0]), 'rb').read() == pillow(i1, '444', 80, progressive=True)
          and open(os.path.join(d, files[1]), 'rb').read() == pillow(i1, '444', 80))
    out.append(dict(name='prog_then_baseline', ok=bool(ok), files=len(files)))
    return out


def stress():
    """Large-buffer simulation build: the two EOBRUN flush conditions in RTL."""
    yy, xx = np.mgrid[0:512, 0:512]
    ramp = np.round(20 + 200 * xx / 512 + 30 * yy / 512).astype(np.uint8)
    cs = [dict(i=9001, dir='stress_corr_bits', name='ramp 512x512 gray q98 (early EOBRUN)', mode='gray', w=512, h=512,
               q=98, content='-', img=ramp, profile='bursty', gap=10, seed=9001),
          dict(i=9002, dir='stress_eobrun', name='flat 77 2048x1024 gray q75 (EOBRUN 0x7FFF)', mode='gray', w=2048, h=1024,
               q=75, content='-', img=np.full((1024, 2048), 77, np.uint8), profile='90', gap=0, seed=9002)]
    return [run_case(c, harness=PBIG) for c in cs]


def coverage_main(dat):
    """Called by scripts/coverage.py: progressive frames (incl. a refinement-heavy ramp that sends
    EOBRUN early) and the directed scenarios on the coverage build."""
    cl = cases(12, 4701)
    yy, xx = np.mgrid[0:240, 0:320]
    ramp = np.round(20 + 200 * xx / 320 + 30 * yy / 240).astype(np.uint8)
    cl.append(dict(i=500, mode='gray', w=320, h=240, q=98, content='-', img=ramp, profile='bursty', gap=0, seed=500))
    rows = [run_case(c, coverage=dat) for c in cl]
    dr = directed(dat)
    ok = all(r['match'] for r in rows) and all(d['ok'] for d in dr)
    print(f"coverage progressive runs: {sum(r['match'] for r in rows)}/{len(rows)} exact, directed "
          f"{sum(d['ok'] for d in dr)}/{len(dr)}")
    return 0 if ok else 1


def main():
    if len(sys.argv) > 2 and sys.argv[1] == '--coverage':
        sys.exit(coverage_main(sys.argv[2]))
    n = int(os.environ.get('PROG_N', '120'))
    t0 = time.time()
    cl = cases(n, 4601)
    with Pool(os.cpu_count()) as p:
        rows = p.map(run_case, cl, chunksize=2)
        st = p.apply_async(stress)
        dr = directed()
        st = st.get()
    exact = sum(1 for r in rows if r['match'] and r['rc'] == 0)
    gold = sum(1 for r in rows if r['golden_match'])
    res = dict(cases=len(rows), exact=exact, golden_exact=gold, directed=dr, stress=st, rows=rows,
               capacity_blocks=CAPB, seconds=round(time.time() - t0, 1))
    res['pass_'] = (exact == len(rows) >= 100 and gold == len(rows) and all(d['ok'] for d in dr)
                    and all(s['match'] for s in st))
    json.dump(res, open(os.path.join(ROOT, 'reports', 'prog_sim.json'), 'w'), indent=1)
    big = sorted(rows, key=lambda r: -r['blocks'])[:6]
    md = ['# v4.1 P3 / P4: encoder RTL with PROGRESSIVE == Pillow progressive=True', '',
          f"* {len(rows)} frames (gray / 4:4:4 / 4:2:0, q 1..100, 1x1 .. 320x240, <= {CAPB} blocks), random TVALID gaps and "
          f"TREADY profiles: **{exact}/{len(rows)} byte-exact** (golden == Pillow on the same frames: {gold}/{len(rows)})",
          '* directed: ' + ', '.join(f"{d['name']} {'ok' if d['ok'] else 'FAIL'}" for d in dr),
          '* stress (large-buffer simulation build): ' + '; '.join(
              f"{s['name']}: {'exact' if s['match'] else 'DIFF'} (early {s['early']}, forced {s['forced']})" for s in st), '',
          '## P4: cycles, coefficient-buffer traffic, size', '',
          f"Buffer: {CAPB} blocks x 64 x 12 bit = {CAPB * 64 * 12 // 1024} kbit on chip (EBR).", '',
          '| frame | mode | q | blocks | cycles | cycles/px | buffer writes | buffer reads | progressive B | baseline opt B | vs baseline opt |',
          '|---|---|---|---|---|---|---|---|---|---|---|']
    for r in big + [s for s in st]:
        cyc = r['cycles'] or 0
        md.append(f"| {r['content']} {r['w']}x{r['h']} | {r['mode']} | {r['q']} | {r['blocks']} | {cyc} | "
                  f"{cyc / (r['w'] * r['h']):.1f} | {r['coef_writes']} | {r['coef_reads']} | {r['bytes']} | {r['base_opt_bytes']} | "
                  f"{100 * (r['bytes'] / r['base_opt_bytes'] - 1):+.1f} % |")
    tot_p = sum(r['bytes'] for r in rows)
    tot_b = sum(r['base_opt_bytes'] for r in rows)
    md += ['', f"All {len(rows)} frames: progressive {tot_p} B vs baseline optimized {tot_b} B ({100 * (tot_p / tot_b - 1):+.1f} %).",
           '', f"Overall: **{'PASS' if res['pass_'] else 'FAIL'}** ({res['seconds']} s)"]
    open(os.path.join(ROOT, 'reports', 'prog_sim.md'), 'w').write('\n'.join(md) + '\n')
    print('\n'.join(md))
    for r in rows:
        if not r['match']:
            print('BAD', {k: r[k] for k in ('i', 'mode', 'w', 'h', 'q', 'content', 'profile', 'rc', 'bytes', 'ref_bytes', 'status')})
    sys.exit(0 if res['pass_'] else 1)


if __name__ == '__main__':
    main()
