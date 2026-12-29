"""'Why exact matters': typical FPGA Viola-Jones approximations vs cv2.CascadeClassifier.

For every variant of golden/haarexact/approx.py and every image of the 320x240 and 640x480
datasets (300 each) this compares
  raw   : variant raw windows (minNeighbors=0, mapped with float32, clipped)
          vs cc.detectMultiScale(img, 1.1, 0)          (ordered list equality + multiset diff)
  final : variant + groupRectangles(3, 0.2) + clip  vs cc.detectMultiScale(img)
Writes build/reports/fixedpoint.json, fixedpoint.md and fixedpoint_example.png.

Usage: python tests/fixedpoint_baseline.py [--jobs 4] [--limit N] [--variants a,b,...]
"""
import argparse
import collections
import json
import multiprocessing as mp
import os
import sys
import time

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, os.path.join(REPO, 'golden'))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from haarexact import approx as A  # noqa: E402
from haarexact import cascade as C  # noqa: E402
from haarexact import dataset as DS  # noqa: E402
from haarexact import group as G  # noqa: E402
from haarexact import scales as S  # noqa: E402

REPORTS = os.path.join(REPO, 'build', 'reports')
SIZES = [(320, 240), (640, 480)]
FIG_VARIANT = 'q16_val'
# 640x480 subset: everything except pyr_casc (CPU budget on a shared machine; the variants in
# approx.SHARED are evaluated jointly and cost little extra, each other variant is a full run)
V640 = ['exact', 'q12_isqrt', 'q16_val', 'q12_lut', 'q8_leaves', 'gate_nfpos', 'norm576', 'no_norm',
        'pyr_nn', 'val_double', 'le', 'thr_sqrt']
_W = {}


def _init():
    cv2.setNumThreads(1)


def _state():
    if not _W:
        cv2.setNumThreads(1)
        c = C.load(C.default_path())
        _W['prep'] = A.Prep(c)
        _W['cc'] = cv2.CascadeClassifier(C.default_path())
        _W['ds'] = {}
    return _W


def rects_list(r):
    if r is None or len(r) == 0:
        return []
    return [tuple(int(v) for v in row) for row in np.asarray(r).reshape(-1, 4)]


def msdiff(a, b):
    """(added, removed) of list a relative to reference b, as multisets."""
    ca, cb = collections.Counter(a), collections.Counter(b)
    return sum((ca - cb).values()), sum((cb - ca).values())


def work(task):
    wh, i, variants = task
    st = _state()
    if wh not in st['ds']:
        st['ds'][wh] = DS.get_dataset(*wh)
    name, img = st['ds'][wh][i]
    H, W = img.shape
    ocv_raw = rects_list(st['cc'].detectMultiScale(img, 1.1, 0))
    ocv_fin = rects_list(st['cc'].detectMultiScale(img))
    out = dict(wh=list(wh), i=i, name=name, n_ocv_raw=len(ocv_raw), n_ocv_fin=len(ocv_fin), v={})
    t = time.time()
    raws, tab = A.detect_raw_multi(img, st['prep'], variants)
    t_all = round(time.time() - t, 3)
    for m in variants:
        raw = raws[m]
        rects = [S.to_rect(tab[si], x, y) for (si, x, y) in raw]
        rr = G.clip_rects(rects, W, H)
        fin = G.postprocess(rects, W, H, 3, 0.2)
        ra, rd = msdiff(rr, ocv_raw)
        fa, fd = msdiff(fin, ocv_fin)
        d = dict(raw_diff=rr != ocv_raw, raw_add=ra, raw_rem=rd, fin_diff=fin != ocv_fin,
                 fin_add=fa, fin_rem=fd, n_raw=len(rr), n_fin=len(fin))
        out['v'][m] = d
    out['t_variants'] = t_all
    return out


def aggregate(results, variants):
    """Per variant: per-size sums, plus 'total' only when the variant ran on every image."""
    agg = {}
    for m in variants:
        agg[m] = {}
        for key, sel in (('320x240', (320, 240)), ('640x480', (640, 480)), ('total', None)):
            rs = [r for r in results if sel is None or tuple(r['wh']) == sel]
            if not rs or any(m not in r['v'] for r in rs):
                continue
            vs = [r['v'][m] for r in rs]
            agg[m][key] = dict(
                images=len(rs),
                raw_images_differing=sum(v['raw_diff'] for v in vs),
                raw_added=sum(v['raw_add'] for v in vs), raw_removed=sum(v['raw_rem'] for v in vs),
                final_images_differing=sum(v['fin_diff'] for v in vs),
                final_added=sum(v['fin_add'] for v in vs), final_removed=sum(v['fin_rem'] for v in vs),
                ocv_raw_windows=sum(r['n_ocv_raw'] for r in rs), ocv_final_boxes=sum(r['n_ocv_fin'] for r in rs))
    return agg


def pick_from_json(rep):
    """Illustrative example: a synthetic face scene (or the astronaut photo) where the
    FIG_VARIANT final boxes differ from OpenCV by 1..3 boxes and OpenCV finds 1..4 faces."""
    cands = []
    for r in rep['per_image_diffs_raw_add_rem_fin_add_rem']:
        d = r['diff'].get(FIG_VARIANT)
        if not d or d[2] + d[3] == 0:
            continue
        if not (r['name'].startswith('scene_') or r['name'].startswith('photo_astronaut')):
            continue
        if not 1 <= d[2] + d[3] <= 3:
            continue
        cands.append((0 if r['name'].startswith('photo') else 1, d[2] + d[3], tuple(r['wh']), r['name']))
    cands.sort()
    st = _state()
    for _, _, wh, name in cands:
        img = dict(DS.get_dataset(*wh))[name]
        if 1 <= len(rects_list(st['cc'].detectMultiScale(img))) <= 4:
            return name, wh
    return None


def example_boxes(name, wh):
    st = _state()
    img = dict(DS.get_dataset(*wh))[name]
    H, W = img.shape
    ocv = rects_list(st['cc'].detectMultiScale(img))
    raws, tab = A.detect_raw_multi(img, st['prep'], [FIG_VARIANT])
    fin = G.postprocess([S.to_rect(tab[si], x, y) for (si, x, y) in raws[FIG_VARIANT]], W, H, 3, 0.2)
    return img, ocv, fin


def figure(name, wh, path):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D
    img, ocv, fin = example_boxes(name, wh)
    only_o = set(ocv) - set(fin)
    only_v = set(fin) - set(ocv)
    fig, axs = plt.subplots(1, 2, figsize=(11, 4.9), dpi=110)
    sets = [('OpenCV 4.14 detectMultiScale (= haar-exact)', ocv, only_o, '#1f6fd1', '-'),
            ('16-bit fixed-point feature value (variant a2)', fin, only_v, '#d1561f', '--')]
    for ax, (title, boxes, only, col, ls) in zip(axs, sets):
        ax.imshow(img, cmap='gray', vmin=0, vmax=255)
        for b in boxes:
            x, y, w, h = b
            ax.add_patch(plt.Rectangle((x - 0.5, y - 0.5), w, h, fill=False, ec=col,
                                       lw=3.2 if b in only else 1.6, ls=ls))
            if b in only:
                ax.text(x, y - 4, '%d,%d %dx%d' % b, color='white', fontsize=7.5,
                        bbox=dict(fc=col, ec='none', pad=1.2))
        ax.set_title('%s\n%d box%s, %d not in the other panel (thick)' % (
            title, len(boxes), '' if len(boxes) == 1 else 'es', len(only)), fontsize=10)
        ax.set_axis_off()
    fig.suptitle('%s @ %dx%d, default parameters (scaleFactor 1.1, minNeighbors 3)' % (name, wh[0], wh[1]),
                 fontsize=10)
    fig.legend(handles=[Line2D([], [], color='#1f6fd1', lw=2, ls='-', label='OpenCV / bit-exact'),
                        Line2D([], [], color='#d1561f', lw=2, ls='--', label='fixed-point variant')],
               loc='lower center', ncol=2, frameon=False, fontsize=9)
    fig.tight_layout(rect=(0, 0.06, 1, 0.93))
    tmp = path + '.part.png'
    fig.savefig(tmp)
    plt.close(fig)
    os.replace(tmp, path)


def fmt_md(agg, variants, meta, example):
    L = ['# Why exact matters: typical FPGA approximations vs OpenCV', '',
         '- OpenCV %s (cv2.setNumThreads(1)), haarcascade_frontalface_default.xml, scaleFactor 1.1' % cv2.__version__,
         '- dataset: haarexact.dataset, %s images (320x240 + 640x480); all variants at 320x240, '
         'variants %s at 640x480' % (meta['images'], ', '.join('`%s`' % v for v in meta['variants640'])),
         '- each variant changes exactly one thing in the bit-exact model (golden/haarexact/approx.py); '
         'raw = minNeighbors 0 (clipped) vs `detectMultiScale(img,1.1,0)`, final = default parameters vs '
         '`detectMultiScale(img)`; +added / -removed are multiset counts relative to OpenCV',
         '- reference totals: %d raw windows, %d final boxes (320x240: %d / %d, 640x480: %d / %d)' % (
             agg[variants[0]]['total']['ocv_raw_windows'], agg[variants[0]]['total']['ocv_final_boxes'],
             agg[variants[0]]['320x240']['ocv_raw_windows'], agg[variants[0]]['320x240']['ocv_final_boxes'],
             agg[variants[0]]['640x480']['ocv_raw_windows'], agg[variants[0]]['640x480']['ocv_final_boxes']),
         '- runtime %.0f s on %d workers' % (meta['runtime_s'], meta['jobs']), '',
         '| variant | what changes | raw: images differing 320 / 640 / all | raw windows +add / -rem (all) '
         '| final: images differing 320 / 640 / all | final boxes +add / -rem (all) |',
         '|---|---|---:|---:|---:|---:|']
    def g(a, k, f, bold=False):
        if k not in a:
            return 'n/a'
        return ('**%d**' if bold else '%d') % a[k][f]

    def ar(a, pre):
        k = 'total' if 'total' in a else '320x240'
        s = '+%d / -%d' % (a[k][pre + '_added'], a[k][pre + '_removed'])
        return s if k == 'total' else s + ' (320 only)'

    for m in variants:
        a = agg[m]
        L.append('| `%s` | %s | %s / %s / %s | %s | %s / %s / %s | %s |' % (
            m, A.DESCR[m], g(a, '320x240', 'raw_images_differing'), g(a, '640x480', 'raw_images_differing'),
            g(a, 'total', 'raw_images_differing', True), ar(a, 'raw'),
            g(a, '320x240', 'final_images_differing'), g(a, '640x480', 'final_images_differing'),
            g(a, 'total', 'final_images_differing', True), ar(a, 'final')))
    L += ['', 'Image counts are out of 300 per size (600 total). n/a = variant not run at 640x480 '
          '(CPU budget on a shared 4-core machine); per-size added/removed counts are in fixedpoint.json.', '']
    if example:
        L.append('Example figure: `fixedpoint_example.png` (%s @ %dx%d, variant `%s`).' % (
            example['name'], example['wh'][0], example['wh'][1], FIG_VARIANT))
        L.append('')
    L += ['## Interpretation', '', '%INTERPRETATION%', '']
    return '\n'.join(L)


def write_md(agg, variants, meta, ex, out):
    md = fmt_md(agg, variants, meta, ex)
    interp_p = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixedpoint_interpretation.md')
    interp = open(interp_p).read().strip() if os.path.exists(interp_p) else '(not written yet)'
    md = md.replace('%INTERPRETATION%', interp)
    p = os.path.join(REPORTS, out + '.md')
    with open(p + '.part', 'w') as f:
        f.write(md)
    os.replace(p + '.part', p)


def make_example(rep, out):
    """Pick the example image, draw the figure, store it in rep, write .json and .md."""
    ex = pick_from_json(rep)
    if ex:
        name, wh = ex
        figure(name, wh, os.path.join(REPORTS, out + '_example.png'))
        _, ocv, fin = example_boxes(name, wh)
        rep['example'] = dict(name=name, wh=list(wh), variant=FIG_VARIANT, ocv_final=ocv, variant_final=fin)
    p = os.path.join(REPORTS, out + '.json')
    with open(p + '.part', 'w') as f:
        json.dump(rep, f, indent=1)
    os.replace(p + '.part', p)
    write_md(rep['summary'], list(rep['summary']), rep['meta'], rep['example'], out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--jobs', type=int, default=4)
    ap.add_argument('--limit', type=int, default=0, help='images per size (0 = all)')
    ap.add_argument('--variants', default=','.join(A.VARIANTS))
    ap.add_argument('--variants640', default=','.join(V640),
                    help='variants also run at 640x480 (default: subset, CPU budget)')
    ap.add_argument('--out', default='fixedpoint')
    ap.add_argument('--from-json', action='store_true', help='only rebuild the .md from the existing .json')
    ap.add_argument('--figure-only', action='store_true',
                    help='only re-pick/redraw the example figure (and rewrite .json/.md) from the existing .json')
    a = ap.parse_args()
    if a.from_json or a.figure_only:
        rep = json.load(open(os.path.join(REPORTS, a.out + '.json')))
        if a.figure_only:
            make_example(rep, a.out)
        else:
            write_md(rep['summary'], list(rep['summary']), rep['meta'], rep['example'], a.out)
        return
    variants = a.variants.split(',')
    v640 = [v for v in a.variants640.split(',') if v in variants]
    t0 = time.time()
    tasks = []
    for wh in reversed(SIZES):                     # big images first (load balance)
        n = len(DS.get_dataset(*wh))
        for i in range(n if a.limit <= 0 else min(n, a.limit)):
            tasks.append((wh, i, v640 if wh == (640, 480) else variants))
    results = []
    ctx = mp.get_context('spawn')
    with ctx.Pool(a.jobs, initializer=_init) as pool:
        for k, r in enumerate(pool.imap_unordered(work, tasks, chunksize=1)):
            results.append(r)
            if (k + 1) % 50 == 0:
                print('%d/%d done (%.0f s)' % (k + 1, len(tasks), time.time() - t0))
                sys.stdout.flush()
    results.sort(key=lambda r: (r['wh'], r['i']))
    agg = aggregate(results, variants)
    meta = dict(images=len(results), jobs=a.jobs, runtime_s=round(time.time() - t0, 1),
                variants320=variants, variants640=v640,
                opencv=cv2.__version__, sigma_ref_no_norm=A.SIGMA_REF)
    os.makedirs(REPORTS, exist_ok=True)
    per_image = [dict(wh=r['wh'], name=r['name'],
                      diff={m: [int(v['raw_add']), int(v['raw_rem']), int(v['fin_add']), int(v['fin_rem'])]
                            for m, v in r['v'].items() if v['raw_diff'] or v['fin_diff']})
                 for r in results]
    rep = dict(meta=meta, descriptions={m: A.DESCR[m] for m in variants}, summary=agg, example=None,
               per_image_diffs_raw_add_rem_fin_add_rem=per_image)
    make_example(rep, a.out)
    for m in variants:
        t = agg[m].get('total', agg[m]['320x240'])
        print('%-11s raw img %4d (+%d/-%d)  final img %4d (+%d/-%d)' % (
            m, t['raw_images_differing'], t['raw_added'], t['raw_removed'], t['final_images_differing'],
            t['final_added'], t['final_removed']))
    print('runtime %.1f s' % meta['runtime_s'])
    ex_t = agg['exact'].get('total', agg['exact'].get('320x240')) if 'exact' in variants else None
    if ex_t and ex_t['raw_images_differing'] + ex_t['final_images_differing']:
        print('ERROR: exact reference differs from OpenCV')
        sys.exit(1)


if __name__ == '__main__':
    main()
