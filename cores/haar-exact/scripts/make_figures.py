#!/usr/bin/env python3
"""README hero figure: original -> pyramid scales -> RTL raw windows -> grouped boxes,
with OpenCV's boxes overlaid (they coincide).  Uses a real RTL (Verilator) run.
Writes docs/img/pipeline.png and build/reports/figure_check.json."""
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
sys.path.insert(0, os.path.join(ROOT, 'driver'))
sys.path.insert(0, os.path.join(ROOT, 'sim'))
import run_rtl  # noqa: E402
import haar_driver as HD  # noqa: E402
from haarexact import dataset as DS, resize as R, cascade as C  # noqa: E402


def pick_frame():
    ds = DS.get_dataset(320, 240)
    # first synthetic scene with >= 2 final OpenCV detections
    import cv2
    cv2.setNumThreads(1)
    cc = cv2.CascadeClassifier(C.default_path())
    for name, img in ds:
        if name.startswith('scene'):
            r = cc.detectMultiScale(img)
            if len(r) >= 2:
                return name, img
    return ds[0]


def main():
    import cv2
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle
    cv2.setNumThreads(1)
    name, img = pick_frame()
    binp = os.path.join(ROOT, 'build', 'vl_e4c2', 'Vhaar_top')
    out = run_rtl.run_frames(binp, [dict(name=name, img=img)], os.path.join(ROOT, 'build', 'simrun', 'figure'), 7, 70, 60)
    r = out['results'][0]
    cfg = r['cfg']
    raw = HD.raw_rects(r['rtl_raw'], cfg)
    final = HD.detections(r['rtl_raw'], cfg)
    cc = cv2.CascadeClassifier(C.default_path())
    ocv = cc.detectMultiScale(img)
    ocv = [tuple(int(v) for v in b) for b in ocv] if len(ocv) else []
    check = dict(frame=name, rtl_raw=len(raw), final=len(final), equal_to_opencv=(final == ocv),
                 golden_match=bool(r['match']), cycles=r['stats']['frame_cycles'])
    fig = plt.figure(figsize=(16, 4.6))
    gs = fig.add_gridspec(2, 7, width_ratios=[4, 1, 1, 1, 1, 4, 4])
    ax0 = fig.add_subplot(gs[:, 0])
    ax0.imshow(img, cmap='gray', vmin=0, vmax=255)
    ax0.set_title('input 320x240 (AXI4-Stream)')
    n = len(cfg.table)
    scales = sorted(set(int(round(v)) for v in np.linspace(0, n - 1, 8)))
    for k, si in enumerate(scales[:8]):
        ax = fig.add_subplot(gs[k % 2, 1 + k // 2])
        s = cfg.table[si]
        ax.imshow(R.resize(img, s.sw, s.sh), cmap='gray', vmin=0, vmax=255)
        ax.set_title('s%d %dx%d' % (si, s.sw, s.sh), fontsize=7)
        ax.axis('off')
    ax1 = fig.add_subplot(gs[:, 5])
    ax1.imshow(img, cmap='gray', vmin=0, vmax=255)
    for (x, y, w, h) in raw:
        ax1.add_patch(Rectangle((x, y), w, h, fill=False, ec='#1f77b4', lw=0.6, alpha=0.6))
    ax1.set_title('RTL raw windows: %d (minNeighbors=0)' % len(raw))
    ax2 = fig.add_subplot(gs[:, 6])
    ax2.imshow(img, cmap='gray', vmin=0, vmax=255)
    for (x, y, w, h) in ocv:
        ax2.add_patch(Rectangle((x, y), w, h, fill=False, ec='#ff7f0e', lw=4, alpha=0.8))
    for (x, y, w, h) in final:
        ax2.add_patch(Rectangle((x, y), w, h, fill=False, ec='#2ca02c', lw=1.5, ls='--'))
    ax2.set_title('grouped: RTL+driver (green dashed)\nvs OpenCV (orange): identical=%s' % (final == ocv))
    for a in (ax0, ax1, ax2):
        a.axis('off')
    fig.suptitle('haar-exact: RTL pyramid -> cascade -> raw windows -> groupRectangles, equal to cv2.CascadeClassifier', fontsize=11)
    fig.tight_layout()
    os.makedirs(os.path.join(ROOT, 'docs', 'img'), exist_ok=True)
    fig.savefig(os.path.join(ROOT, 'docs', 'img', 'pipeline.png'), dpi=110)
    json.dump(check, open(os.path.join(ROOT, 'build', 'reports', 'figure_check.json'), 'w'), indent=1)
    print(check)


if __name__ == '__main__':
    main()
