"""Feature-source abstraction for evaluation scripts.

get_features(img, t, nms, patch, source) -> (kps, desc, valid)
  kps   : (N,3) int64  x, y, score  (raster order)
  desc  : (N,32) uint8 OpenCV byte layout (little-endian bytes of the 4 words)
  valid : (N,) bool    descriptor valid (window fully inside the frame)

source:
  'golden' : model/fbe_golden.golden_frame (DESC_EN=1, MAX_KP/limit effectively unlimited)
  'rtl'    : tb/rtl_runner.run_frames (RTL simulation; imported lazily)
  'auto'   : 'rtl' if tb/rtl_runner.py exists and imports, else 'golden'
"""
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (os.path.join(ROOT, "model"), os.path.join(ROOT, "tb")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from brief_golden import words_to_bytes  # noqa: E402
from fbe_golden import golden_frame  # noqa: E402

BIG_MAX_KP = (1 << 21) - 1
BIG_LIMIT = 1 << 30          # golden only: never drop on FIFO occupancy
RTL_LIMIT = 1024             # RTL: KP_FIFO_DEPTH default (register is 11 bits)

_rtl = None
_rtl_err = None
# RTL footers: keypoints dropped by the hardware (KP FIFO limit 1024 / MAX_KP) across all calls.
RTL_DROPS = {"frames": 0, "drop_fifo": 0, "drop_maxkp": 0, "aborted": 0}


def _load_rtl():
    global _rtl, _rtl_err
    if _rtl is not None or _rtl_err is not None:
        return _rtl
    path = os.path.join(ROOT, "tb", "rtl_runner.py")
    if not os.path.exists(path):
        _rtl_err = "tb/rtl_runner.py not found"
        return None
    try:
        import rtl_runner  # noqa: F401
        if not (hasattr(rtl_runner, "run_frames") and hasattr(rtl_runner, "parse_beats")):
            raise ImportError("rtl_runner lacks run_frames/parse_beats")
        _rtl = rtl_runner
    except Exception as e:  # pragma: no cover - depends on other agents' work
        _rtl_err = f"{type(e).__name__}: {e}"
    return _rtl


def resolve_source(source="auto", verbose=True):
    """Return the concrete source ('rtl' or 'golden')."""
    if source == "auto":
        src = "rtl" if _load_rtl() is not None else "golden"
    elif source == "rtl":
        if _load_rtl() is None:
            raise RuntimeError(f"source='rtl' requested but RTL runner unavailable: {_rtl_err}")
        src = "rtl"
    elif source == "golden":
        src = "golden"
    else:
        raise ValueError(source)
    if verbose:
        why = "" if src == "rtl" or source == "golden" else f" (rtl unavailable: {_rtl_err})"
        print(f"[features] feature source = {src}{why}")
    return src


def _from_parsed(p):
    kps = np.asarray(p["kps"], np.int64).reshape(-1, 3)
    words = np.asarray(p["words"], np.uint64).reshape(-1, 4)
    valid = np.asarray(p["valid"], bool).reshape(-1)
    return kps, words_to_bytes(words), valid


def get_features(img, t=20, nms=True, patch=25, source="golden"):
    img = np.ascontiguousarray(img, np.uint8)
    if source == "auto":
        source = resolve_source("auto", verbose=False)
    if source == "golden":
        g = golden_frame(img, t=t, nms=nms, desc_en=True, max_kp=BIG_MAX_KP,
                         limit=BIG_LIMIT, patch=patch)
        kps = np.asarray(g["kps"], np.int64).reshape(-1, 3)
        return kps, words_to_bytes(g["words"]), np.asarray(g["valid"], bool)
    if source == "rtl":
        return get_features_batch([img], t, nms, patch, "rtl")[0]
    raise ValueError(source)


def get_features_batch(imgs, t=20, nms=True, patch=25, source="golden"):
    """Batch form (one RTL simulation for many frames)."""
    if source == "auto":
        source = resolve_source("auto", verbose=False)
    if source != "rtl":
        return [get_features(im, t, nms, patch, source) for im in imgs]
    rr = _load_rtl()
    if rr is None:
        raise RuntimeError(f"RTL runner unavailable: {_rtl_err}")
    jobs = [{"img": np.ascontiguousarray(im, np.uint8), "t": int(t), "nms": bool(nms),
             "desc_en": True, "max_kp": BIG_MAX_KP, "limit": RTL_LIMIT, "inject": None}
            for im in imgs]
    res = rr.run_frames(jobs, patch=patch)
    out = []
    for r in res:
        p = rr.parse_beats(r["beats"], True)
        f = int(p["footer"])
        RTL_DROPS["frames"] += 1
        RTL_DROPS["drop_fifo"] += (f >> 40) & 0xFFFFF
        RTL_DROPS["drop_maxkp"] += (f >> 20) & 0xFFFFF
        RTL_DROPS["aborted"] += int((f >> 60) != 0xF)
        out.append(_from_parsed(p))
    return out


if __name__ == "__main__":
    import skimage.data as sd
    src = resolve_source("auto")
    k, d, v = get_features(sd.camera(), 20, True, 25, src)
    print(src, k.shape, d.shape, int(v.sum()))
