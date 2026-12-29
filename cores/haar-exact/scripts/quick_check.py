import sys
import time
sys.path.insert(0, __file__.rsplit('/', 2)[0] + '/golden')
import cv2
import numpy as np
import skimage.data as D
from haarexact import cascade as C, detect as Dt, group as G

cv2.setNumThreads(1)
casc = C.load(C.default_path())
cc = cv2.CascadeClassifier(C.default_path())
for name in ['astronaut', 'camera', 'coffee', 'chelsea']:
    im = getattr(D, name)()
    if im.ndim == 3:
        im = cv2.cvtColor(im, cv2.COLOR_RGB2GRAY)
    for (w, h) in [(320, 240), (640, 480)]:
        img = cv2.resize(im, (w, h), interpolation=cv2.INTER_AREA)
        t = time.time()
        st = Dt.Stats()
        raw, tab = Dt.detect_raw(img, casc, stats=st)
        rects = Dt.raw_to_rects(raw, tab)
        dt = time.time() - t
        ocv = cc.detectMultiScale(img, 1.1, 0)
        ocv = [tuple(map(int, r)) for r in ocv] if len(ocv) else []
        mine = G.clip_rects(rects, w, h)
        ocv3 = cc.detectMultiScale(img)
        ocv3 = [tuple(map(int, r)) for r in ocv3] if len(ocv3) else []
        g = G.postprocess(rects, w, h)
        print(name, w, h, len(ocv), mine == ocv, len(ocv3), g == ocv3, '%.2fs' % dt, st.evaluated, st.stumps)
