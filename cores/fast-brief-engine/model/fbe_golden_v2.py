"""v2 system golden: 3-level pyramid (cv2.pyrDown-exact) x FAST-9/16+NMS x orientation x steered BRIEF.

Output records per level (see docs/spec_v2.md):
  header : [63:60]=0x2, [59]=valid, [58:57]=level, [56:52]=angle bin, [29:22]=score,
           [21:11]=y, [10:0]=x   (coordinates in that level's pixel grid)
  4 descriptor words (steered BRIEF-256, zero if !valid)
  per-level footer: [63:60]=0xF, [59:58]=level, [57:40]=drop_fifo (18b sat),
                    [39:20]=drop_maxkp (20b sat), [19:0]=emitted (20b sat); TLAST on the last level's
Records of one level appear in raster order; interleaving between levels is implementation-defined,
so comparisons are done per level.  Admission per level = fbe_golden.admit(..., patch=31) on the
level size (push at lin+4*Wp+4, pop when the 31x31 window centre reaches the keypoint).
"""
import numpy as np
from fast_golden import fast_detect_with_score
from fbe_golden import admit
from pyr_golden import pyramid
from orb_golden import describe_v2

S18, S20 = (1 << 18) - 1, (1 << 20) - 1


def golden_frame_v2(img, t=20, nms=True, levels=3, max_kp=(1 << 21) - 1, limit=1024):
    pyr = pyramid(img, levels)
    out = []
    for lv, im in enumerate(pyr):
        H, W = im.shape
        kps = fast_detect_with_score(im, t, nms) if (H >= 7 and W >= 7) else np.zeros((0, 3), np.int64)
        acc, dmax, dfifo = admit(kps, W, H, max_kp, limit, True, 31)
        k = kps[acc]
        bins, words, valid, m10, m01 = describe_v2(im, k[:, :2])
        beats = []
        for i, (x, y, s) in enumerate(k):
            beats.append((0x2 << 60) | (int(valid[i]) << 59) | (lv << 57) | (int(bins[i]) << 52)
                         | (int(s) << 22) | (int(y) << 11) | int(x))
            beats.extend(int(w) for w in words[i])
        foot = ((0xF << 60) | (lv << 58) | (min(dfifo, S18) << 40) | (min(dmax, S20) << 20)
                | min(len(k), S20))
        out.append({"level": lv, "size": (W, H), "img": im, "kps": k, "bins": bins, "words": words,
                    "valid": valid, "m10": m10, "m01": m01, "beats": beats, "footer": foot,
                    "detected": len(kps), "emitted": len(k), "drop_maxkp": dmax, "drop_fifo": dfifo})
    return out
