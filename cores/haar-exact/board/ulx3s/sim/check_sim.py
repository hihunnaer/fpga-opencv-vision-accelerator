#!/usr/bin/env python3
"""Check a haar_demo simulation run (tb_demo.cpp outputs) against the generator's expectations.
  1. the CSR writes replayed by the sequencer == driver Config(W,H).csr_writes(bank=0), in order
  2. every detector frame's record stream == golden bit-exact raw detections + trailer
  3. the decoded DVI frame == the expected screen: image 2x upscaled in gray, display-only
     rectangles (exp_*.json display_rects, outline, clipped) in green, black outside the image
usage: check_sim.py <simdir> <gendir> <W> <H> [png copy]   -> prints a summary, writes <simdir>/check.json,
       <simdir>/frame.png; exit 1 on any mismatch."""
import json
import os
import sys

import numpy as np


def main():
    simdir, gendir, W, H = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
    tag = '%dx%d' % (W, H)
    exp = json.load(open(os.path.join(gendir, 'exp_%s.json' % tag)))
    ok = True
    res = dict(image=tag)

    ref = [l.split() for l in open(os.path.join(gendir, 'cfg_%s_ref.txt' % tag)) if l.strip()]
    got = [l.split() for l in open(os.path.join(simdir, 'writes.txt')) if l.strip()]
    res['csr_writes'] = len(got)
    res['csr_writes_match'] = (ref == got)
    res['last_write'] = ' '.join(got[-1]) if got else None
    ok &= res['csr_writes_match']

    recs = [l.strip() for l in open(os.path.join(simdir, 'records.txt')) if l.strip()]
    frames, cur = [], []
    for r in recs:
        cur.append(r)
        if int(r, 16) >> 31:
            frames.append(cur)
            cur = []
    res['detector_frames'] = len(frames)
    res['records_per_frame'] = [len(f) - 1 for f in frames]
    res['records_match_golden'] = [f == exp['records'] for f in frames]
    ok &= len(frames) >= 1 and all(res['records_match_golden'])

    ppm = os.path.join(simdir, 'frame.ppm')
    if os.path.exists(ppm):
        raw = open(ppm, 'rb').read()
        hdr = b'P6\n640 480\n255\n'
        assert raw.startswith(hdr)
        frame = np.frombuffer(raw[len(hdr):], np.uint8).reshape(480, 640, 3)
        img = np.array([int(v, 16) for v in open(os.path.join(gendir, 'img_%s.hex' % tag)).read().split()],
                       np.uint8).reshape(H, W)
        ov = np.zeros((H, W), bool)
        for (x0, y0, w, h) in exp['display_rects']:
            for i in range(w):
                for (px, py) in ((x0 + i, y0), (x0 + i, y0 + h - 1), (x0, y0 + i), (x0 + w - 1, y0 + i)):
                    if px < W and py < H:
                        ov[py, px] = True
        scr = np.zeros((480, 640, 3), np.uint8)
        up = np.repeat(np.repeat(img, 2, 0), 2, 1)
        upo = np.repeat(np.repeat(ov, 2, 0), 2, 1)
        scr[:2 * H, :2 * W, :] = up[:, :, None]
        g = scr[:2 * H, :2 * W]
        g[upo] = (0, 255, 0)
        diff = np.any(frame != scr, axis=2)
        res['frame_pixels_mismatch'] = int(diff.sum())
        res['overlay_pixels'] = int(upo.sum())
        ok &= res['frame_pixels_mismatch'] == 0
        try:
            from PIL import Image
            Image.fromarray(frame).save(os.path.join(simdir, 'frame.png'))
            if len(sys.argv) > 5:          # optional copy for the documentation
                Image.fromarray(frame).save(sys.argv[5])
        except ImportError:
            pass
    else:
        res['frame_pixels_mismatch'] = None
        ok = False
    log = open(os.path.join(simdir, 'sim_log.txt')).read()
    res['sim_log'] = log.strip().splitlines()
    ok &= 'ERROR' not in log
    res['pass'] = bool(ok)
    json.dump(res, open(os.path.join(simdir, 'check.json'), 'w'), indent=1)
    print(json.dumps({k: v for k, v in res.items() if k != 'sim_log'}, indent=1))
    print(log)
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
