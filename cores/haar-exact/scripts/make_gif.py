#!/usr/bin/env python3
"""Stretch 1: demo GIF. A programmatic scene sequence (faces moving, scaling, brightness
ramp) runs through the RTL (Verilator, one run, back-to-back frames); RTL+driver boxes are
drawn and each frame is checked against OpenCV.  Writes docs/img/demo.gif and
build/reports/demo_gif.json."""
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
from haarexact import dataset as DS, cascade as C  # noqa: E402

N = int(os.environ.get('GIF_FRAMES', '24'))


def scene(t, face, bg):
    import cv2
    img = bg.copy().astype(np.float32)
    # face 1: moves left -> right and grows
    s1 = int(40 + 50 * t)
    f1 = cv2.resize(face, (s1, int(s1 * face.shape[0] / face.shape[1])), interpolation=cv2.INTER_AREA)
    x1 = int(10 + 200 * t)
    y1 = 60
    # face 2: shrinks, moves up
    s2 = int(90 - 40 * t)
    f2 = cv2.resize(face[:, ::-1], (s2, int(s2 * face.shape[0] / face.shape[1])), interpolation=cv2.INTER_AREA)
    x2 = 200 - int(60 * t)
    y2 = int(120 - 80 * t)
    for f, x, y in ((f1, x1, y1), (f2, x2, y2)):
        h, w = f.shape
        x0, y0 = max(x, 0), max(y, 0)
        x1_, y1_ = min(x + w, 320), min(y + h, 240)
        if x1_ > x0 and y1_ > y0:
            img[y0:y1_, x0:x1_] = f[y0 - y:y1_ - y, x0 - x:x1_ - x]
    gain = 0.6 + 0.6 * abs(np.sin(np.pi * t))          # brightness ramp
    img = np.clip(img * gain + 10, 0, 255)
    return img.astype(np.uint8)


def main():
    import cv2
    import imageio.v2 as imageio
    cv2.setNumThreads(1)
    face = DS.astronaut_face()
    bg = DS.get_dataset(320, 240)[2][1]          # a photo background
    frames = [dict(name='gif_%02d' % i, img=scene(i / max(1, N - 1), face, bg)) for i in range(N)]
    out = run_rtl.run_frames(os.path.join(ROOT, 'build', 'vl_e4c2', 'Vhaar_top'), frames,
                             os.path.join(ROOT, 'build', 'simrun', 'gif'), 9, 80, 60)
    cc = cv2.CascadeClassifier(C.default_path())
    imgs = []
    ok = 0
    for fr, r in zip(frames, out['results']):
        boxes = HD.detections(r['rtl_raw'], r['cfg'])
        o = cc.detectMultiScale(fr['img'])
        o = [tuple(int(v) for v in b) for b in o] if len(o) else []
        ok += (boxes == o and r['match'])
        rgb = cv2.cvtColor(fr['img'], cv2.COLOR_GRAY2RGB)
        for (x, y, w, h) in boxes:
            cv2.rectangle(rgb, (x, y), (x + w - 1, y + h - 1), (40, 220, 60), 2)
        cv2.putText(rgb, '%s  RTL=OpenCV:%s  %.2fM cyc' % (fr['name'], boxes == o, r['stats']['frame_cycles'] / 1e6),
                    (4, 234), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (255, 255, 0), 1)
        imgs.append(rgb)
    os.makedirs(os.path.join(ROOT, 'docs', 'img'), exist_ok=True)
    imageio.mimsave(os.path.join(ROOT, 'docs', 'img', 'demo.gif'), imgs, duration=0.25, loop=0)
    res = dict(frames=N, equal_to_opencv=ok, golden_match=sum(bool(r['match']) for r in out['results']))
    json.dump(res, open(os.path.join(ROOT, 'build', 'reports', 'demo_gif.json'), 'w'), indent=1)
    print(res)


if __name__ == '__main__':
    main()
