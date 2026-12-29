#!/usr/bin/env python3
"""make docs (figures): every figure is regenerated from RTL simulation output.
  docs/img/quality_sweep.gif   one photo encoded by the RTL at q = 1..100 (size + PSNR overlay)
  docs/img/cycles_per_sample.png  cycles/sample by content type (TREADY 100%)
  docs/img/stall_scatter.png   input stall cycles/sample vs coded bits/sample, 8 b/sample knee
  docs/img/gallery.png         RTL-produced .jpg files decoded by Pillow
Also reports/quality_sweep.csv (q, bytes, PSNR, RTL==Pillow)."""
import csv
import hashlib
import io
import json
import os
import sys
from multiprocessing import Pool

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, 'golden'))
import numpy as np  # noqa: E402
import matplotlib  # noqa: E402
matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402
import jpeg_ref as jr  # noqa: E402
import cases as C  # noqa: E402
import pillow_ref as P  # noqa: E402
import run_cases as RC  # noqa: E402

IMG = os.path.join(ROOT, 'docs', 'img')
INK, MUTED, GRID = '#1f2328', '#57606a', '#d0d7de'
BLUE, ORANGE = '#2f6fdd', '#d9480f'
plt.rcParams.update({'font.size': 10, 'axes.edgecolor': MUTED, 'axes.labelcolor': INK,
                     'xtick.color': MUTED, 'ytick.color': MUTED, 'axes.spines.top': False,
                     'axes.spines.right': False, 'axes.grid': True, 'grid.color': GRID,
                     'grid.linewidth': 0.6})

SWEEP_W, SWEEP_H = 256, 192


def sweep_image():
    return C.make_image('astronaut', SWEEP_W, SWEEP_H, True)


def sweep_job(q):
    img = sweep_image()
    qt = [jr.quality_table(q), jr.quality_table(q, True)]
    d = os.path.join(ROOT, 'build', 'sweep', f'q{q}')
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, 'in.ppm')
    RC.write_pnm(p, img)
    L = RC.config_lines(SWEEP_W, SWEEP_H, True, qt) + [f'FRAME {p}', 'WAIT_IDLE']
    s = os.path.join(d, 'script.txt')
    open(s, 'w').write('\n'.join(L) + '\n')
    RC.run_harness(s, d, seed=q, profile='100', gap=0)
    rtl = open(os.path.join(d, 'out_0.jpg'), 'rb').read()
    pil = P.pillow_jpeg(img, dict(q=q))
    dec = np.asarray(Image.open(io.BytesIO(rtl)).convert('RGB'), dtype=np.float64)
    mse = np.mean((dec - img.astype(np.float64)) ** 2)
    psnr = 99.0 if mse == 0 else 10 * np.log10(255 ** 2 / mse)
    return q, len(rtl), psnr, rtl == pil, rtl


def quality_sweep():
    with Pool(4) as pool:
        res = pool.map(sweep_job, range(1, 101))
    frames = []
    for q, n, psnr, same, rtl in res:
        if q % 3 != 1 and q != 100:          # keep the GIF small: q = 1, 4, ..., 100
            continue
        im = Image.open(io.BytesIO(rtl)).convert('RGB')
        canvas = Image.new('RGB', (SWEEP_W, SWEEP_H + 28), (255, 255, 255))
        canvas.paste(im, (0, 28))
        ImageDraw.Draw(canvas).text(
            (4, 2), f'RTL q={q:3d}  {n:6d} B  {8 * n / (SWEEP_W * SWEEP_H):.2f} b/px\n'
                    f'PSNR {psnr:5.2f} dB  {"== Pillow" if same else "!= Pillow"}', fill=(0, 0, 0))
        frames.append(canvas.convert('P', palette=Image.ADAPTIVE))
    frames[0].save(os.path.join(IMG, 'quality_sweep.gif'), save_all=True, append_images=frames[1:],
                   duration=150, loop=0)
    with open(os.path.join(ROOT, 'reports', 'quality_sweep.csv'), 'w') as f:
        w = csv.writer(f)
        w.writerow(['q', 'bytes', 'psnr_db', 'rtl_equals_pillow', 'rtl_sha256'])
        for q, n, psnr, same, rtl in res:
            w.writerow([q, n, round(psnr, 3), same, hashlib.sha256(rtl).hexdigest()])
    # size / PSNR curve
    fig, ax = plt.subplots(1, 2, figsize=(9, 3.2))
    qs = [r[0] for r in res]
    ax[0].plot(qs, [8 * r[1] / (SWEEP_W * SWEEP_H) for r in res], color=BLUE, lw=2)
    ax[0].set_xlabel('quality'); ax[0].set_ylabel('bits / pixel (file)')
    ax[1].plot(qs, [r[2] for r in res], color=BLUE, lw=2)
    ax[1].set_xlabel('quality'); ax[1].set_ylabel('PSNR vs source (dB)')
    fig.suptitle(f'RTL quality sweep, astronaut {SWEEP_W}x{SWEEP_H} 4:4:4 '
                 f'({sum(r[3] for r in res)}/100 files byte-identical to Pillow)', fontsize=10)
    fig.tight_layout()
    fig.savefig(os.path.join(IMG, 'quality_curve.png'), dpi=140)
    plt.close(fig)
    return sum(r[3] for r in res)


def sha_rows(prefix=''):
    with open(os.path.join(ROOT, 'reports', prefix + 'sha_table.csv')) as f:
        return list(csv.DictReader(f))


def throughput_rows():
    """Dedicated throughput runs: TREADY 100%, no TVALID gaps, every case once."""
    import subprocess
    rc = subprocess.run([sys.executable, os.path.join(HERE, 'run_cases.py'), '--profiles', '100', '--seeds', '1',
                         '--tvalid-gap', '0', '--report-prefix', 'tp_'], cwd=ROOT,
                        stdout=subprocess.DEVNULL).returncode
    assert rc == 0, 'throughput runs failed'
    return sha_rows('tp_')


def content_of(name):
    return name.split('_')[1]


def cycles_and_stalls(rows):
    cases = {c['name']: c for c in C.case_list()}
    pts = []
    for r in rows:
        if r['profile'] != '100' or r['seed'] != '1' or r['match'] != 'True':
            continue
        c = cases[r['case']]
        ncomp = ((1.5 if c.get('sub') == '420' else 3) if c['color'] else 1)   # samples per pixel
        samples = int(c['w'] * c['h'] * ncomp)
        if samples < 4096 or c['group'] in ('basis', 'cbasis', 'craft'):
            continue
        hdr = 2 + 18 + 69 * (2 if c['color'] else 1) + (19 if c['color'] else 13) + \
            (33 + 183) * (2 if c['color'] else 1) + (14 if c['color'] else 10)
        scan = int(r['bytes']) - hdr - 2
        pts.append(dict(content=content_of(r['case']), color=c['color'], samples=samples,
                        cps=int(r['cycles']) / samples, bps=8 * scan / samples,
                        stall=int(r['stall_cycles']) / samples, name=r['case'], sub=c.get('sub')))
    # cycles/sample by content (gray only, so colour 3 clk/px stays comparable per sample)
    by = {}
    for p in pts:
        by.setdefault(p['content'] + ((' (420)' if p.get('sub') == '420' else ' (444)') if p['color'] else ''), []).append(p['cps'])
    keys = sorted(by, key=lambda k: np.median(by[k]))
    fig, ax = plt.subplots(figsize=(8, 0.32 * len(keys) + 1.2))
    ax.barh(keys, [np.median(by[k]) for k in keys], color=BLUE, height=0.6)
    for i, k in enumerate(keys):
        ax.text(np.median(by[k]) + 0.01, i, f'{np.median(by[k]):.2f} (n={len(by[k])})', va='center',
                fontsize=8, color=INK)
    ax.axvline(1.0, color=MUTED, lw=1, ls='--')
    ax.set_xlabel('cycles per sample (median over cases >= 4096 samples; TREADY 100%, no TVALID gaps)')
    ax.set_title('RTL throughput by content type (1.0 = 1 sample/clk design target)', fontsize=10)
    ax.grid(axis='y', visible=False)
    fig.tight_layout()
    fig.savefig(os.path.join(IMG, 'cycles_per_sample.png'), dpi=140)
    plt.close(fig)
    # stall scatter
    fig, ax = plt.subplots(figsize=(6.4, 4))
    g = [p for p in pts if not p['color']]
    ax.scatter([p['bps'] for p in g], [p['stall'] for p in g], s=22, color=BLUE, label='grayscale cases',
               edgecolor='white', linewidth=0.6)
    xs = np.linspace(0, max(p['bps'] for p in g) * 1.05, 100)
    ax.plot(xs, np.maximum(0, xs / 8 - 1), color=ORANGE, lw=1.5, label='bound: max(0, b/8 - 1)')
    ax.axvline(8, color=MUTED, lw=1, ls='--')
    ax.text(8.1, ax.get_ylim()[1] * 0.9, '8 b/sample knee\n(1 byte/clk out)', fontsize=8, color=INK)
    ax.set_xlabel('coded scan bits per sample')
    ax.set_ylabel('s_axis stall cycles per sample')
    ax.set_title('Input back-pressure vs coded rate (TREADY 100%, no TVALID gaps)', fontsize=10)
    ax.legend(frameon=False, fontsize=8, loc='upper left')
    fig.tight_layout()
    fig.savefig(os.path.join(IMG, 'stall_scatter.png'), dpi=140)
    plt.close(fig)
    json.dump(pts, open(os.path.join(ROOT, 'reports', 'throughput_points.json'), 'w'), indent=0)
    return pts


def gallery(rows):
    want = ['gray_camera_512x512_q10', 'c444_china_640x427_q85', 'gray_coins_384x303_q40',
            'c444_astronaut_512x512_q1', 'gray_text_448x172_q85', 'c444_coffee_640x480_q95',
            'rqt_noise_101x77_rq7u', 'gray_checker_64x48_q100']
    names = {r['case'] for r in rows}
    picks = [w for w in want if w in names][:8]
    tiles = []
    for n in picks:
        d = os.path.join(RC.RUN_DIR, n)
        sub = sorted(os.listdir(d))[0]
        im = Image.open(os.path.join(d, sub, 'out_0.jpg')).convert('RGB')
        im.thumbnail((240, 180))
        t = Image.new('RGB', (240, 200), (255, 255, 255))
        t.paste(im, ((240 - im.width) // 2, (180 - im.height) // 2))
        ImageDraw.Draw(t).text((4, 184), n[:38], fill=(0, 0, 0))
        tiles.append(t)
    cols = 4
    rows_n = (len(tiles) + cols - 1) // cols
    g = Image.new('RGB', (240 * cols, 200 * rows_n), (255, 255, 255))
    for i, t in enumerate(tiles):
        g.paste(t, ((i % cols) * 240, (i // cols) * 200))
    g.save(os.path.join(IMG, 'gallery.png'))
    return picks


if __name__ == '__main__':
    os.makedirs(IMG, exist_ok=True)
    rows = sha_rows()
    n_same = quality_sweep()
    pts = cycles_and_stalls(throughput_rows())
    picks = gallery(rows)
    print(f'quality sweep: {n_same}/100 RTL files == Pillow; throughput points {len(pts)}; gallery {len(picks)}')
    sys.exit(0 if n_same == 100 else 1)
