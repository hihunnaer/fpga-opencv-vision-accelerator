#!/usr/bin/env python3
"""G1 addendum: the debug 'max_stages = N' mode of the golden model (and RTL CSR) vs OpenCV
running a truncated cascade XML with the first N stages.  Raw windows incl. order.
Writes build/reports/g1_maxstages.json."""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'golden'))
from haarexact import cascade as C, dataset as DS, detect as D, group as G  # noqa: E402


def main():
    import cv2
    cv2.setNumThreads(1)
    casc = C.load(C.default_path())
    ds = DS.get_dataset(320, 240)
    imgs = [ds[i] for i in (0, 3, 7, 24, 41, 60, 100, 160)]
    out_dir = os.path.join(ROOT, 'build', 'g1_maxstages')
    os.makedirs(out_dir, exist_ok=True)
    cases = bad = windows = 0
    for n in (1, 2, 3, 5, 9, 15, 24):
        stages, feats = C.truncated(casc, n)
        xp = os.path.join(out_dir, 'cascade_%d.xml' % n)
        C.write_xml(xp, casc.win_w, casc.win_h, stages, feats)
        cc = cv2.CascadeClassifier(xp)
        assert not cc.empty()
        for name, img in imgs:
            raw, tab = D.detect_raw(img, casc, max_stages=n)
            mine = G.clip_rects(D.raw_to_rects(raw, tab), img.shape[1], img.shape[0])
            o = cc.detectMultiScale(img, 1.1, 0)
            o = [tuple(int(v) for v in r) for r in o] if len(o) else []
            cases += 1
            windows += len(o)
            bad += (mine != o)
    res = dict(cases=cases, windows=windows, mismatches=bad, stage_limits=[1, 2, 3, 5, 9, 15, 24], images=len(imgs))
    os.makedirs(os.path.join(ROOT, 'build', 'reports'), exist_ok=True)
    json.dump(res, open(os.path.join(ROOT, 'build', 'reports', 'g1_maxstages.json'), 'w'), indent=1)
    print(res)
    sys.exit(0 if bad == 0 else 1)


if __name__ == '__main__':
    main()
