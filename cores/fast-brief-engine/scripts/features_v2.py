"""Feature-source abstraction for the v2 (multi-scale, oriented) engine.

get_features_v2(img, t=20, nms=True, levels=3, source='golden'|'rtl'|'auto') -> dict
get_features_v2_batch(imgs, ...)                                            -> list of dicts

Returned dict (one entry per keypoint, levels concatenated 0, 1, 2, each in raster order):
  x, y      (N,) int64   keypoint position in its own level's pixel grid
  level     (N,) int64   pyramid level l (0 = input frame)
  scale     (N,) float64 2**level
  x0, y0    (N,) float64 position in LEVEL-0 (input-frame) pixel coordinates:
                            x0 = x * 2**level,  y0 = y * 2**level
            This mapping is exact for cv2.pyrDown / pyr_golden.pyr_down: output sample (x, y) of
            level l+1 is the 5x5 binomial centred on input sample (2x, 2y) of level l (REFLECT_101
            border, no half-pixel shift, unlike cv2.resize). By induction, level-l sample (x, y)
            is a blurred estimate of the level-0 intensity at (x * 2**l, y * 2**l).
  score     (N,) int64   FAST score (as in the output beat)
  bin       (N,) int64   orientation bin 0..31 (0 when !valid)
  angle_deg (N,) float64 bin-centre angle (bin + 0.5) * 11.25, ORB convention (atan2(m01, m10),
                         image axes, y down); NaN when !valid
  valid     (N,) bool    descriptor/orientation valid (17 <= x <= W_l-18, 17 <= y <= H_l-18)
  desc      (N,32) uint8 steered BRIEF-256 in OpenCV byte layout (brief_golden.words_to_bytes)
  levels    list of per-level dicts {level, size (W,H), detected, emitted, drop_fifo, drop_maxkp,
                                     footer}
  source    'golden' | 'rtl' | 'golden (rtl unavailable: ...)'  -- the source actually used.

source='rtl' calls tb/rtl_runner_v2.run_frames_v2(jobs, levels=...) (written by the integration
agent; imported lazily). Accepted result shapes per job, in order of preference:
  1. r['beats']   : the raw 64-bit output beats of fbe_top_v2 (docs/spec_v2.md section 4); parsed
                    here by parse_beats_v2 (the format is fixed by the spec, so this is the
                    drop-in path);
  2. r['levels']  : list of per-level dicts with 'kps' (N,3 x,y,score) or 'x','y','score', plus
                    'bins', 'words' (N,4 uint64) or 'desc' (N,32 uint8), 'valid', optional 'footer'.
If the module/function is missing or fails, a clear note is printed and the golden model is used;
the 'source' field then says so.
"""
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (os.path.join(ROOT, "model"), os.path.join(ROOT, "tb")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from brief_golden import words_to_bytes  # noqa: E402
from fbe_golden_v2 import golden_frame_v2  # noqa: E402

BIG_MAX_KP = (1 << 21) - 1
BIG_LIMIT = 1 << 30          # golden: never drop on KP-FIFO occupancy
RTL_LIMIT = 1024             # RTL: KP FIFO limit per level (spec v1 5.2 / v2 3)
BIN_DEG = 11.25

_rtl = None
_rtl_err = None
RTL_DROPS = {"frames": 0, "drop_fifo": 0, "drop_maxkp": 0, "aborted": 0}


def _load_rtl():
    global _rtl, _rtl_err
    if _rtl is not None or _rtl_err is not None:
        return _rtl
    path = os.path.join(ROOT, "tb", "rtl_runner_v2.py")
    if not os.path.exists(path):
        _rtl_err = "tb/rtl_runner_v2.py not found"
        return None
    try:
        import rtl_runner_v2  # noqa: F401
        if not hasattr(rtl_runner_v2, "run_frames_v2"):
            raise ImportError("rtl_runner_v2 lacks run_frames_v2")
        _rtl = rtl_runner_v2
    except Exception as e:  # pragma: no cover - depends on other agents' work
        _rtl_err = f"{type(e).__name__}: {e}"
    return _rtl


def resolve_source_v2(source="auto", verbose=True):
    """Return the concrete source label actually used ('rtl', 'golden' or
    'golden (rtl unavailable: ...)'). Never raises for a missing RTL runner: falls back to golden
    with a printed note."""
    if source not in ("auto", "rtl", "golden"):
        raise ValueError(source)
    if source == "golden":
        src = "golden"
    elif _load_rtl() is not None:
        src = "rtl"
    else:
        src = f"golden (rtl unavailable: {_rtl_err})"
        if verbose:
            print(f"[features_v2] NOTE: source='{source}' requested but the v2 RTL runner is "
                  f"unavailable ({_rtl_err}); FALLING BACK TO THE GOLDEN MODEL.")
    if verbose:
        print(f"[features_v2] feature source = {src}")
    return src


# ----------------------------------------------------------------------------- beat parsing
def parse_beats_v2(beats):
    """Parse fbe_top_v2 output beats (spec_v2 section 4) into per-level records.

    header: [63:60]=2 [59] valid [58:57] level [56:52] bin [29:22] score [21:11] y [10:0] x,
            followed by 4 descriptor words; footer: [63:60]=F/E [59:58] level [57:40] drop_fifo
            [39:20] drop_maxkp [19:0] emitted."""
    lv = {}
    footers = {}
    i, n = 0, len(beats)
    while i < n:
        b = int(beats[i])
        tag = b >> 60
        if tag == 0x2:
            if i + 5 > n:
                raise ValueError("truncated record")
            L = (b >> 57) & 3
            d = lv.setdefault(L, {"kps": [], "bins": [], "valid": [], "words": []})
            d["kps"].append(((b & 0x7FF), (b >> 11) & 0x7FF, (b >> 22) & 0xFF))
            d["bins"].append((b >> 52) & 0x1F)
            d["valid"].append(bool((b >> 59) & 1))
            d["words"].append([int(w) for w in beats[i + 1:i + 5]])
            i += 5
        elif tag in (0xF, 0xE):
            footers[(b >> 58) & 3] = b
            i += 1
        else:
            raise ValueError(f"unexpected beat tag {tag:#x} at {i}")
    out = []
    for L in sorted(set(lv) | set(footers)):
        d = lv.get(L, {"kps": [], "bins": [], "valid": [], "words": []})
        out.append({"level": L,
                    "kps": np.asarray(d["kps"], np.int64).reshape(-1, 3),
                    "bins": np.asarray(d["bins"], np.int64).reshape(-1),
                    "valid": np.asarray(d["valid"], bool).reshape(-1),
                    "words": np.asarray(d["words"], np.uint64).reshape(-1, 4),
                    "footer": footers.get(L)})
    return out


def footer_fields_v2(f):
    return {"tag": f >> 60, "level": (f >> 58) & 3, "drop_fifo": (f >> 40) & 0x3FFFF,
            "drop_maxkp": (f >> 20) & 0xFFFFF, "emitted": f & 0xFFFFF}


# ----------------------------------------------------------------------------- assembly
def _assemble(per_level, src, sizes=None):
    """per_level: list of dicts {level, kps (N,3), bins, valid, words or desc, footer?, ...}."""
    cols = {k: [] for k in ("x", "y", "level", "score", "bin", "valid", "desc")}
    meta = []
    for d in sorted(per_level, key=lambda d: d["level"]):
        L = int(d["level"])
        k = np.asarray(d["kps"], np.int64).reshape(-1, 3)
        bins = np.asarray(d["bins"], np.int64).reshape(-1)
        valid = np.asarray(d["valid"], bool).reshape(-1)
        if "desc" in d and d["desc"] is not None:
            desc = np.asarray(d["desc"], np.uint8).reshape(-1, 32)
        else:
            desc = words_to_bytes(np.asarray(d["words"], np.uint64).reshape(-1, 4))
        # canonical order: raster order within the level (RTL interleaving between levels is free)
        o = np.lexsort((k[:, 0], k[:, 1])) if len(k) else np.zeros(0, np.int64)
        k, bins, valid, desc = k[o], bins[o], valid[o], desc[o]
        cols["x"].append(k[:, 0]); cols["y"].append(k[:, 1]); cols["score"].append(k[:, 2])
        cols["level"].append(np.full(len(k), L, np.int64))
        cols["bin"].append(bins); cols["valid"].append(valid); cols["desc"].append(desc)
        f = d.get("footer")
        m = {"level": L, "emitted": int(len(k)), "detected": d.get("detected"),
             "drop_fifo": d.get("drop_fifo"), "drop_maxkp": d.get("drop_maxkp"),
             "footer": None if f is None else int(f),
             "size": d.get("size") or (sizes[L] if sizes and L < len(sizes) else None)}
        if f is not None:
            ff = footer_fields_v2(int(f))
            m.update(drop_fifo=ff["drop_fifo"], drop_maxkp=ff["drop_maxkp"],
                     aborted=bool(ff["tag"] != 0xF))
        meta.append(m)
    out = {}
    for k, v in cols.items():
        if k == "desc":
            out[k] = np.concatenate(v, 0) if v else np.zeros((0, 32), np.uint8)
        elif k == "valid":
            out[k] = np.concatenate(v) if v else np.zeros(0, bool)
        else:
            out[k] = np.concatenate(v).astype(np.int64) if v else np.zeros(0, np.int64)
    out["scale"] = (2.0 ** out["level"]).astype(np.float64)
    out["x0"] = out["x"] * out["scale"]
    out["y0"] = out["y"] * out["scale"]
    out["angle_deg"] = np.where(out["valid"], (out["bin"] + 0.5) * BIN_DEG, np.nan)
    out["levels"] = meta
    out["source"] = src
    return out


def _golden(img, t, nms, levels, max_kp, limit, src="golden"):
    g = golden_frame_v2(img, t=t, nms=nms, levels=levels, max_kp=max_kp, limit=limit)
    per = [{"level": d["level"], "kps": d["kps"], "bins": d["bins"], "valid": d["valid"],
            "words": d["words"], "footer": d["footer"], "size": tuple(d["size"]),
            "detected": d["detected"]} for d in g]
    return _assemble(per, src)


def get_features_v2(img, t=20, nms=True, levels=3, source="golden", max_kp=BIG_MAX_KP,
                    limit=None):
    return get_features_v2_batch([img], t, nms, levels, source, max_kp, limit)[0]


def get_features_v2_batch(imgs, t=20, nms=True, levels=3, source="golden", max_kp=BIG_MAX_KP,
                          limit=None, verbose=False):
    """Batch form: with source='rtl' all frames go through one RTL simulation."""
    imgs = [np.ascontiguousarray(im, np.uint8) for im in imgs]
    src = resolve_source_v2(source, verbose=verbose) if source != "golden" else "golden"
    if src != "rtl":
        lim = BIG_LIMIT if limit is None else limit
        return [_golden(im, t, nms, levels, max_kp, lim, src) for im in imgs]
    rr = _rtl
    lim = RTL_LIMIT if limit is None else limit
    jobs = [{"img": im, "t": int(t), "nms": bool(nms), "levels": int(levels),
             "max_kp": int(max_kp), "limit": int(lim), "inject": None} for im in imgs]
    try:
        res = rr.run_frames_v2(jobs, levels=levels)
    except TypeError:                       # runner without a 'levels' keyword
        res = rr.run_frames_v2(jobs)
    out = []
    for r in res:
        if isinstance(r, dict) and "beats" in r:
            parse = getattr(rr, "parse_beats_v2", None) or parse_beats_v2
            per = parse(r["beats"])
            if isinstance(per, dict) and "levels" in per:
                per = per["levels"]
            elif isinstance(per, dict):          # rtl_runner_v2.parse_beats_v2: {level: dict}
                per = [per[k] for k in sorted(per)]
        elif isinstance(r, dict) and "levels" in r:
            per = r["levels"]
        else:
            per = r
        per = [_normalise_level(d) for d in per]
        RTL_DROPS["frames"] += 1
        for d in per:
            if d.get("footer") is not None:
                ff = footer_fields_v2(int(d["footer"]))
                RTL_DROPS["drop_fifo"] += ff["drop_fifo"]
                RTL_DROPS["drop_maxkp"] += ff["drop_maxkp"]
                RTL_DROPS["aborted"] += int(ff["tag"] != 0xF)
        out.append(_assemble(per, "rtl"))
    return out


def _normalise_level(d):
    d = dict(d)
    if "kps" not in d:
        d["kps"] = np.stack([np.asarray(d["x"]), np.asarray(d["y"]),
                             np.asarray(d.get("score", np.zeros(len(d["x"]))))], 1)
    if "bins" not in d and "bin" in d:
        d["bins"] = d["bin"]
    return d


if __name__ == "__main__":
    # self-test: golden beats -> parse_beats_v2 -> identical features (validates the RTL path)
    import skimage.data as sd
    img = sd.camera()
    a = get_features_v2(img, source="golden")
    g = golden_frame_v2(img, max_kp=BIG_MAX_KP, limit=BIG_LIMIT)
    beats = []
    for d in g:
        beats += d["beats"]
    beats += [d["footer"] for d in g]
    b = _assemble([_normalise_level(d) for d in parse_beats_v2(beats)], "golden-beats")
    ok = all(np.array_equal(a[k], b[k]) for k in ("x", "y", "level", "score", "bin", "valid",
                                                   "desc", "x0", "y0"))
    print("levels:", [(m["level"], m["size"], m["emitted"]) for m in a["levels"]],
          "N =", len(a["x"]), "valid =", int(a["valid"].sum()), "beat round-trip ok =", ok)
    print("source auto ->", resolve_source_v2("auto"))
    sys.exit(0 if ok else 1)
