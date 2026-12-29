"""Scale table and scan-grid rules of cv::CascadeClassifier::detectMultiScale (OpenCV 4.14).

Only the factor accumulation and its stop condition use double; the value stored
per scale (and used everywhere afterwards) is float32.
"""
from dataclasses import dataclass

import numpy as np


def cvround(x):
    """cvRound: round half to even (np.rint) on a float."""
    return int(np.rint(x))


@dataclass
class Scale:
    sc: np.float32      # float32 scale factor
    win_w: int          # window size in the original image
    win_h: int
    sw: int             # scaled image width  W'
    sh: int             # scaled image height H'
    step: int           # x/y step (1 or 2)
    ylimit: int         # rows y >= ylimit are not scanned (stripe rule)


def scale_list(W, H, scaleFactor=1.1, minSize=(0, 0), maxSize=(0, 0), win=(24, 24)):
    """Return the list of float32 scale factors that detectMultiScale uses."""
    ww, wh = win
    if maxSize[0] == 0 or maxSize[1] == 0:
        maxSize = (W, H)
    allf = []
    factor = 1.0
    while True:
        if cvround(ww * factor) > W or cvround(wh * factor) > H:
            break
        allf.append(np.float32(factor))
        factor *= scaleFactor
    out = []
    for sc in allf:
        winw = cvround(np.float32(ww) * sc)
        winh = cvround(np.float32(wh) * sc)
        if winw > maxSize[0] or winh > maxSize[1]:
            break
        if winw < minSize[0] or winh < minSize[1]:
            continue
        out.append(sc)
    if not out and allf:
        best, bd = None, None
        for sc in allf:
            winw = cvround(np.float32(ww) * sc)
            winh = cvround(np.float32(wh) * sc)
            d = (winw - minSize[0]) ** 2 + (winh - minSize[1]) ** 2
            if bd is None or d < bd:
                best, bd = sc, d
        out = [best]
    return out


def scale_table(W, H, scaleFactor=1.1, minSize=(0, 0), maxSize=(0, 0), win=(24, 24)):
    scs = scale_list(W, H, scaleFactor, minSize, maxSize, win)
    ww, wh = win
    tab = []
    nstripes = None
    for sc in scs:
        sw = cvround(np.float32(W) / sc)
        sh = cvround(np.float32(H) / sc)
        step = 1 if sc >= np.float32(2.0) else 2
        if nstripes is None:
            szw0 = sw - ww + 1
            nstripes = max(-(-szw0 // 32), 1)
        szh = sh - wh + 1
        if szh <= 0 or sw - ww + 1 <= 0:
            ylimit = 0
        else:
            stripe = max((szh // step + nstripes - 1) // nstripes, 1) * step
            ylimit = min(nstripes * stripe, szh)
        tab.append(Scale(sc, cvround(np.float32(ww) * sc), cvround(np.float32(wh) * sc),
                         sw, sh, step, ylimit))
    return tab


def to_rect(s, x, y):
    """Map a window at (x, y) of scaled image s back to the original image."""
    return (cvround(np.float32(x) * s.sc), cvround(np.float32(y) * s.sc), s.win_w, s.win_h)
