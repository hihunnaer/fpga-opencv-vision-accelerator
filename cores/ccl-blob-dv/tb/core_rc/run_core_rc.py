"""Unit regression of cca_core_rc alone vs golden/ccl_model_rc.py (one persistent model, frames back to back):
exact record order, blob_count (16-bit marker field and 32-bit status), peak live labels, allocations, overflow,
abort flag, frame_id, STALL_CYCLES; random valid gaps and record back-pressure; aborted frames included.
Usage: run_core_rc.py [nframes] [seed] [max_labels] [max_w] [cap|-]   (cap '-' = MAX_LABELS-1)"""
import os, subprocess, sys
import numpy as np
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from golden import ccl_model_rc as R, stimgen as G  # noqa: E402


def build(max_labels, max_w, cap, extra=()):
    md = f"{ROOT}/build/core_rc_{max_labels}_{max_w}_{cap}"
    if not os.path.exists(f"{md}/Vcca_core_rc"):
        subprocess.check_call(["verilator", "--cc", "--exe", "--build", "-O3", "--x-assign", "fast", "-Wno-fatal",
            "-Wno-lint", "--Mdir", md, "--top-module", "cca_core_rc", f"-GMAX_LABELS={max_labels}",
            f"-GMAX_W={max_w}", f"-GLABEL_CAP={cap}", *extra,
            f"{ROOT}/rtl/sdp_ram.sv", f"{ROOT}/rtl/cca_core_rc.sv",
            f"{ROOT}/tb/core_rc/core_rc_tb.cpp", "-o", "Vcca_core_rc"], stdout=subprocess.DEVNULL)
    return f"{md}/Vcca_core_rc"


def make_frames(n, seed, max_w):
    rng = np.random.default_rng(seed)
    names = list(G.SHAPES)
    frames = []
    for i in range(n):
        h, w = int(rng.integers(1, min(64, max_w) + 1)), int(rng.integers(1, min(64, max_w) + 1))
        if i % 7 == 0:
            h, w = int(rng.integers(1, min(5, max_w) + 1)), int(rng.integers(1, min(5, max_w) + 1))
        m = G.shape(names[i % len(names)], h, w, seed * 100000 + i)
        ma = int(rng.integers(0, 6)) if i % 3 == 0 else 0
        ab = int(rng.integers(0, h * w)) if i % 23 == 11 else -1
        frames.append((m, ma, ab))
    return frames


def run(n=300, seed=1, ml=256, mw=64, cap=None, gap=0.2, bp=0.3, frames=None, quiet=False, exe=None, workdir=None,
        timeout=None):
    cap = ml - 1 if cap is None else cap
    exe = exe or build(ml, mw, cap)
    frames = frames if frames is not None else make_frames(n, seed, mw)
    wd = workdir or f"{ROOT}/build"
    inp = f"{wd}/core_rc_in_{seed}.txt"; out = f"{wd}/core_rc_out_{seed}.txt"
    with open(inp, "w") as f:
        for m, ma, ab in frames:
            h, w = m.shape
            f.write(f"{w} {h} {ma} {ab}\n" + "".join(map(str, m.ravel().tolist())) + "\n")
    subprocess.check_call([exe, inp, out, str(seed), str(gap), str(bp)], timeout=timeout, stderr=subprocess.DEVNULL)
    res = []; cur = None
    for line in open(out):
        p = line.split()
        if p[0] == "F":
            cur = dict(fid=int(p[1]), bc=int(p[2]), peak=int(p[3]), ovf=int(p[4]), ab=int(p[5]), stall=int(p[6]),
                       nb=int(p[7]), allocs=int(p[8]), bc32=int(p[9]), blobs=[])
            res.append(cur)
        elif p[0] == "E":
            cur["early"] = int(p[1])
        else:
            cur["blobs"].append(tuple(int(v) for v in p[1:]))
    core = R.RCCore(ml, cap)
    bad = stall_bad = early_frames = 0
    for i, ((m, ma, ab), r) in enumerate(zip(frames, res)):
        e = core.frame(m, min_area=ma, abort_after=(ab if ab >= 0 else None))
        nexp = len(e["blobs"])
        ok = (r["blobs"] == [tuple(b) for b in e["blobs"]] and r["bc32"] == nexp and r["bc"] == min(nexp, 0xFFFF)
              and r["peak"] == e["peak_live"] and r["allocs"] == e["allocs"] and r["ovf"] == int(e["overflow"])
              and r["ab"] == int(e["aborted"]) and r["fid"] == i % 256 and r["nb"] == 5 * nexp + 2)
        early_frames += int(r.get("early", 0) > 0)
        if not ok:
            bad += 1
            if bad < 4:
                print("MISMATCH frame", i, m.shape, "abort", ab, {k: v for k, v in r.items() if k != "blobs"},
                      {k: e[k] for k in ("peak_live", "allocs", "overflow", "aborted", "blob_count")},
                      r["blobs"][:4], e["blobs"][:4])
        if r["stall"] != e["stall_cycles"]:
            stall_bad += 1
            if stall_bad < 4:
                print("STALL MISMATCH frame", i, m.shape, r["stall"], e["stall_cycles"])
    if not quiet:
        print(f"core_rc unit (ML={ml} W<={mw} CAP={cap} seed={seed}): frames={len(res)} mismatches={bad} "
              f"stall_mismatches={stall_bad} frames_with_midframe_records={early_frames}")
    return 1 if (bad or stall_bad or len(res) != len(frames)) else 0


if __name__ == "__main__":
    a = sys.argv[1:]
    n = int(a[0]) if len(a) > 0 else 300
    seed = int(a[1]) if len(a) > 1 else 1
    ml = int(a[2]) if len(a) > 2 else 256
    mw = int(a[3]) if len(a) > 3 else 64
    cap = None if len(a) < 5 or a[4] == "-" else int(a[4])
    sys.exit(run(n, seed, ml, mw, cap))
