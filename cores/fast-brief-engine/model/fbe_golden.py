"""System-level golden: expected AXI4-Stream output beats of fbe_top for one frame.

See docs/spec.md for the contract.  Summary:
  header beat : [63:60]=0x1, [59]=desc_valid, [29:22]=score, [21:11]=y, [10:0]=x
  desc beats  : 4 words (only when DESC_EN=1), word w = descriptor bits [64w+63:64w]
  footer beat : [63:60]=0xF, [59:40]=drop_fifo, [39:20]=drop_maxkp, [19:0]=emitted
                (20-bit saturating), TLAST=1

Keypoint admission (raster order, after FAST/NMS):
  1. if accepted_so_far >= MAX_KP           -> drop_maxkp
  2. elif DESC_EN and fifo_count >= LIMIT    -> drop_fifo
  3. else accepted
fifo_count for keypoint k is evaluated at its push time
    P_k = lin_k + 4*Wp + 4                  (lin = y*Wp + x, Wp = W + PADX)
and counts accepted keypoints i with P_i < P_k and pop_i >= P_k, where
    pop_i = lin_i + (R+2)*(Wp+1)
i.e. the FIFO holds a keypoint from detection (NMS centre lag 4) until the BRIEF
window centre (lag R+2) reaches it.  The RTL may add any pipeline latency L as
long as it is the same on the push and pop paths (then occupancy is identical).
"""
import numpy as np
from fast_golden import fast_detect_with_score
from brief_golden import describe, smooth

PADX = 16
PADY = 1
SAT20 = (1 << 20) - 1


def admit(kps, W, H, max_kp, limit, desc_en, patch):
    """Return (accepted_mask, drop_maxkp, drop_fifo)."""
    R = (patch - 1) // 2
    Wp = W + PADX
    n = len(kps)
    acc = np.zeros(n, bool)
    dmax = dfifo = 0
    lin = kps[:, 1] * Wp + kps[:, 0] if n else np.zeros(0, np.int64)
    push = lin + 4 * Wp + 4
    pop = lin + (R + 2) * (Wp + 1)
    live = []          # pop times of accepted keypoints still in FIFO (sorted, FIFO order)
    head = 0
    n_acc = 0
    for k in range(n):
        if n_acc >= max_kp:
            dmax += 1
            continue
        if desc_en:
            while head < len(live) and live[head] < push[k]:
                head += 1
            if len(live) - head >= limit:
                dfifo += 1
                continue
            live.append(int(pop[k]))
        acc[k] = True
        n_acc += 1
    return acc, dmax, dfifo


def golden_frame(img, t=20, nms=True, desc_en=True, max_kp=(1 << 21) - 1, limit=1024,
                 patch=25):
    """Return dict with 'beats' (list of int), 'kps' (accepted (x,y,score)),
    'words', 'valid', counters."""
    H, W = img.shape
    kps = fast_detect_with_score(img, t, nms)
    acc, dmax, dfifo = admit(kps, W, H, max_kp, limit, desc_en, patch)
    k = kps[acc]
    beats = []
    if desc_en:
        words, valid = describe(img, k[:, :2], patch)
    else:
        words = np.zeros((len(k), 4), np.uint64)
        valid = np.zeros(len(k), bool)
    for i, (x, y, s) in enumerate(k):
        hdr = (0x1 << 60) | (int(valid[i]) << 59) | (int(s) << 22) | (int(y) << 11) | int(x)
        beats.append(hdr)
        if desc_en:
            beats.extend(int(w) for w in words[i])
    n = len(k)
    foot = (0xF << 60) | (min(dfifo, SAT20) << 40) | (min(dmax, SAT20) << 20) | min(n, SAT20)
    beats.append(foot)
    return {"beats": beats, "kps": k, "words": words, "valid": valid,
            "detected": len(kps), "emitted": n, "drop_maxkp": dmax, "drop_fifo": dfifo}
