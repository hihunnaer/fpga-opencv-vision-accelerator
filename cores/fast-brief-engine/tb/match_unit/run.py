#!/usr/bin/env python3
"""Unit test for rtl/fbe_match.sv (hardware Hamming 2-NN matcher).

Golden: scripts/knn_golden.py (knn2), plus a direct comparison of the RTL results with
cv2.BFMatcher(NORM_HAMMING).knnMatch(k=2) (distances must be equal; indices equal where untied;
integer ratio test == OpenCV float test best < 0.8*second).

Suites (every suite runs under several seeds with random tvalid gaps / tready back-pressure):
  random   : uniform + noisy-copy descriptors, desc-valid counts per frame
             0,1,2,7,8,9,511,512,600,... (overflow > 512), 10% desc-invalid keypoints
             (with garbage descriptor words, which must be ignored)
  ties     : low-entropy descriptors (massive distance ties), duplicated references,
             frames of identical descriptors, queries identical to references
  protocol : empty frames, aborted (4'hE) footers, stray non-header beats, tlast inside a
             keypoint record (truncated record -> footer 4'hE, fmt_err)
  real     : the engine RTL (tb/rtl_runner.run_frames, fbe_top PATCH=25) on synthetic homography
             sequences (cv2.warpPerspective of bundled images); its output stream is fed to the
             matcher unchanged
Output: build/reports/match_unit.json

Optional --icarus: the protocol + quick random suites are also simulated with Icarus 12
(tb/match_unit/tb_match_iv.sv) and checked the same way.

usage: python3 tb/match_unit/run.py [--rtl-dir DIR] [--quick] [--no-real] [--icarus]
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import zlib

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "model"))
sys.path.insert(0, os.path.join(ROOT, "tb"))
from knn_golden import knn2, compare_cv2, hamming_matrix, SENT, NOIDX, MAX_REF  # noqa: E402
import brief_golden as bg   # noqa: E402

TB = os.path.join(ROOT, "tb", "match_unit")
BUILD = os.path.join(ROOT, "build", "match_unit")
REPORT = os.path.join(ROOT, "build", "reports", "match_unit.json")
RTL_FILES = ("fbe_match.sv", "fbe_match_ram.sv", "fbe_match_popcnt.sv")
STALLS = [(1, 0.0, 0.0), (2, 0.3, 0.3), (3, 0.7, 0.1), (4, 0.1, 0.85), (5, 0.5, 0.5)]


# ----------------------------------------------------------------------------- build / run
def build(rtl_dir):
    rtl_dir = os.path.abspath(rtl_dir)
    tag = "" if rtl_dir == os.path.join(ROOT, "rtl") else "_%08x" % zlib.crc32(rtl_dir.encode())
    mdir = os.path.join(BUILD, "obj" + tag)
    exe = os.path.join(mdir, "Vmatch")
    srcs = [os.path.join(rtl_dir, f) for f in RTL_FILES]
    deps = srcs + [os.path.join(TB, "harness.cpp")]
    if os.path.exists(exe) and os.path.getmtime(exe) > max(os.path.getmtime(f) for f in deps):
        return exe
    cmd = ["verilator", "--cc", "--exe", "--build", "-O3", "-j", "2", "-Wall", "-Wno-DECLFILENAME",
           "--assert", "--x-assign", "unique", "--x-initial", "unique",
           "--top-module", "fbe_match", "--Mdir", mdir, "-o", "Vmatch",
           "-CFLAGS", "-O2", *srcs, os.path.join(TB, "harness.cpp")]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-4000:], r.stderr[-4000:])
        raise SystemExit("verilator build failed")
    return exe


def run_sim(exe, beats, tlast, seed, in_stall, out_stall, tag):
    wd = os.path.join(BUILD, "runs", tag)
    os.makedirs(wd, exist_ok=True)
    beats = np.asarray(beats, np.uint64)
    with open(os.path.join(wd, "in.bin"), "wb") as f:
        f.write(np.uint64(len(beats)).tobytes())
        f.write(beats.astype("<u8").tobytes())
        f.write(np.asarray(tlast, np.uint8).tobytes())
    cmd = [exe, os.path.join(wd, "in.bin"), wd, "--seed", str(seed), "--in-stall", str(in_stall),
           "--out-stall", str(out_stall), f"+verilator+seed+{seed}", "+verilator+rand+reset+2"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"sim {tag} failed rc={r.returncode}:\n{r.stdout[-2000:]}{r.stderr[-2000:]}")
    out = np.fromfile(os.path.join(wd, "out.u64"), "<u8")
    ol = np.fromfile(os.path.join(wd, "out_tlast.u8"), np.uint8)
    oc = np.fromfile(os.path.join(wd, "out_cyc.u64"), "<u8")
    stats = dict((a, int(b)) for a, b in (ln.split() for ln in open(os.path.join(wd, "stats.txt"))))
    shutil.rmtree(wd)
    return out, ol, oc, stats


# ----------------------------------------------------------------------------- stream encoding
def frame(desc, valid, tag=0xF, inject=None):
    """desc (N,32) uint8, valid (N,) bool.  inject: list of (kp_index, kind) with kind in
    'stray' (non-header beat before that keypoint) or 'trunc' (frame ends after `words`
    beats of that keypoint: tuple (k, 'trunc', nbeats))."""
    return {"desc": np.asarray(desc, np.uint8).reshape(-1, 32), "valid": np.asarray(valid, bool),
            "tag": tag, "inject": inject or []}


def encode(frames, rng):
    beats, tl = [], []
    for fr in frames:
        D, V = fr["desc"], fr["valid"]
        words = np.frombuffer(np.ascontiguousarray(D).tobytes(), "<u8").reshape(-1, 4) \
            if len(D) else np.zeros((0, 4), np.uint64)
        stray = {k for k, kind, *_ in fr["inject"] if kind == "stray"}
        trunc = [(k, x[0]) for k, kind, *x in fr["inject"] if kind == "trunc"]
        cut_k, cut_n = trunc[0] if trunc else (len(D), 0)
        for i in range(cut_k + (1 if trunc else 0)):
            if i in stray:
                b = int(rng.integers(0, 1 << 60)) | (int(rng.choice([0, 2, 3, 7, 0xF])) << 60)  # tag != 1
                beats.append(b)
                tl.append(0)
            x, y, s = (int(v) for v in rng.integers(0, [1280, 1024, 256]))
            hdr = (1 << 60) | (int(V[i]) << 59) | (s << 22) | (y << 11) | x
            if V[i]:
                w = [int(v) for v in words[i]]
            else:   # engine sends zeros; random garbage here must be ignored as well
                w = [int(v) for v in rng.integers(0, 1 << 63, 4)] if rng.random() < 0.5 else [0] * 4
            rec = [hdr] + w
            if i == cut_k:
                rec = rec[:cut_n]
            beats += rec
            tl += [0] * len(rec)
        ftr = (fr["tag"] << 60) | int(rng.integers(0, 1 << 60))
        beats.append(ftr)
        tl.append(1)
    return np.array(beats, np.uint64), np.array(tl, np.uint8)


def expected(frames):
    """Per frame: (queries, refs, golden knn2 result, expected footer fields)."""
    out = []
    prev = np.zeros((0, 32), np.uint8)
    for fr in frames:
        D, V = fr["desc"], fr["valid"].copy()
        trunc = [k for k, kind, *_ in fr["inject"] if kind == "trunc"]
        if trunc:
            V[trunc[0]:] = False                     # truncated keypoint and beyond: absent
        q = D[V]
        res = knn2(q, prev)
        nv = len(q)
        ftr = {"tag": 0xE if trunc else fr["tag"], "ovf": max(0, nv - MAX_REF),
               "n_ref": len(prev), "err": int(bool(trunc) or any(k == "stray" for _, k, *_ in fr["inject"])),
               "n_query": nv & 0xFFFFF}
        out.append((q, prev, res, ftr))
        prev = q[:MAX_REF]
    return out


def decode(out, ol):
    frames = []
    cur = []
    for b, t in zip(out, ol):
        b = int(b)
        if t:
            frames.append((cur, b))
            cur = []
        else:
            cur.append(b)
    if cur:
        raise ValueError("trailing beats without footer")
    return frames


def rec_fields(b):
    return {"tag": b >> 60, "accept": (b >> 59) & 1, "z": (b >> 58) & 1, "idx2": (b >> 48) & 0x3FF,
            "idx1": (b >> 38) & 0x3FF, "second": (b >> 29) & 0x1FF, "best": (b >> 20) & 0x1FF,
            "qidx": b & 0xFFFFF}


def ftr_fields(b):
    return {"tag": b >> 60, "ovf": (b >> 40) & 0xFFFFF, "n_ref": (b >> 30) & 0x3FF,
            "err": (b >> 29) & 1, "z": (b >> 20) & 0x1FF, "n_query": b & 0xFFFFF}


# ----------------------------------------------------------------------------- checking
CV_KEYS = ("dist_mismatch", "idx_mismatch_untied", "accept_mismatch", "tied_best", "tied_second",
           "idx_diff_on_ties", "accept_cv2_float", "queries")


def check(frames, out, ol, oc, tot, name, verbose=True):
    exp = expected(frames)
    got = decode(out, ol)
    mism = 0
    if len(got) != len(exp):
        print(f"  [{name}] frame count {len(got)} != {len(exp)}")
        return 10 ** 6
    beat_i = 0
    for f, ((recs, fb), (q, ref, res, ef)) in enumerate(zip(got, exp)):
        n = len(q)
        if len(recs) != n:
            mism += abs(len(recs) - n) + 1
            print(f"  [{name}] frame {f}: {len(recs)} records, expected {n}")
            beat_i += len(recs) + 1
            continue
        R = {k: np.zeros(n, np.int64) for k in ("best", "idx1", "second", "idx2", "accept")}
        for i, b in enumerate(recs):
            r = rec_fields(b)
            R["best"][i], R["idx1"][i], R["second"][i] = r["best"], r["idx1"], r["second"]
            R["idx2"][i], R["accept"][i] = r["idx2"], r["accept"]
            e = (2, int(res["accept"][i]), 0, int(res["idx2"][i]), int(res["idx1"][i]),
                 int(res["second"][i]), int(res["best"][i]), i & 0xFFFFF)
            g = (r["tag"], r["accept"], r["z"], r["idx2"], r["idx1"], r["second"], r["best"], r["qidx"])
            if g != e:
                mism += 1
                if verbose and mism < 10:
                    print(f"  [{name}] frame {f} q{i} n_ref={len(ref)}: got {g} exp {e}")
        ff = ftr_fields(fb)
        eg = (ef["tag"], ef["ovf"], ef["n_ref"], ef["err"], 0, ef["n_query"])
        gg = (ff["tag"], ff["ovf"], ff["n_ref"], ff["err"], ff["z"], ff["n_query"])
        if eg != gg:
            mism += 1
            print(f"  [{name}] frame {f} footer: got {gg} exp {eg}")
        # direct comparison of the RTL results with OpenCV
        if n and len(ref):
            R["D"] = hamming_matrix(q, ref)
            R["accept"] = R["accept"].astype(bool)
            st = compare_cv2(q, ref, R)
            for k in CV_KEYS:
                tot["cv2"][k] = tot["cv2"].get(k, 0) + int(st[k])
        tot["queries"] += n
        tot["frames"] += 1
        tot["max_refs_seen"] = max(tot["max_refs_seen"], len(ref))
        tot["accepted"] += int(res["accept"].sum())
        tot["ref_counts"].add(len(ref))
        beat_i += n + 1
    tot["mismatches"] += mism
    return mism


def throughput(frames, oc, ol):
    """Steady-state clocks between consecutive records, per n_ref (no-stall run)."""
    exp = expected(frames)
    tp = {}
    i = 0
    for (q, ref, _, _) in exp:
        n = len(q)
        cyc = oc[i:i + n]
        if n >= 20:
            d = np.diff(cyc[5:].astype(np.int64))
            tp.setdefault(len(ref), []).append(float(np.median(d)))
        i += n + 1
    return {k: float(np.median(v)) for k, v in sorted(tp.items())}


# ----------------------------------------------------------------------------- suites
def rand_desc(rng, n):
    return rng.integers(0, 256, (n, 32), dtype=np.uint8)


def noisy(rng, src, n, p):
    if len(src) == 0:
        return rand_desc(rng, n)
    s = src[rng.integers(0, len(src), n)]
    return s ^ np.packbits(rng.random((n, 256)) < p, axis=1)


def with_invalid(rng, desc, frac):
    """Interleave desc-invalid keypoints: returns (all_desc, valid)."""
    n = len(desc)
    m = int(rng.binomial(max(n, 4), frac)) if frac else 0
    tot = n + m
    valid = np.zeros(tot, bool)
    valid[np.sort(rng.choice(tot, n, replace=False))] = True
    D = rand_desc(rng, tot)
    D[valid] = desc
    return D, valid


def suite_random(rng, quick):
    counts = [0, 1, 2, 7, 8, 9, 511, 512, 600, 1, 0, 3, 64, 65, 513, 40, 41, 16, 100]
    if quick:
        counts = [0, 1, 2, 7, 8, 9, 512, 600, 3, 41]
    frames = []
    prev = np.zeros((0, 32), np.uint8)
    for c in counts:
        k = int(c * rng.uniform(0.3, 0.8))
        d = np.concatenate([noisy(rng, prev[:MAX_REF], k, rng.uniform(0.02, 0.25)),
                            rand_desc(rng, c - k)])[rng.permutation(c)] if c else np.zeros((0, 32), np.uint8)
        D, V = with_invalid(rng, d, 0.1)
        frames.append(frame(D, V))
        prev = d
    return frames


def suite_ties(rng, quick):
    frames = []
    for it in range(3 if quick else 6):
        m = int(rng.choice([2, 8, 9, 37, 200, 512]))
        lo = ((rng.random((m, 32)) < 0.03) * rng.integers(0, 4, (m, 32))).astype(np.uint8)
        lo[rng.integers(0, m, m // 3)] = lo[0]                    # duplicate references
        frames.append(frame(lo, np.ones(m, bool)))
        n = int(rng.integers(1, 150))
        q = ((rng.random((n, 32)) < 0.03) * rng.integers(0, 4, (n, 32))).astype(np.uint8)
        q[: n // 4] = lo[rng.integers(0, m, n // 4)]              # exact copies (distance 0)
        frames.append(frame(q, np.ones(n, bool)))
    # identical descriptors everywhere (all distances equal)
    for m in (1, 2, 9, 512):
        same = np.tile(rand_desc(rng, 1), (m, 1))
        frames.append(frame(same, np.ones(m, bool)))
        frames.append(frame(np.tile(same[:1], (20, 1)), np.ones(20, bool)))
        frames.append(frame(np.tile(~same[:1], (5, 1)), np.ones(5, bool)))   # distance 256
    # equal-distance construction: references at exactly distance d from q, different bits
    q0 = rand_desc(rng, 1)[0]
    refs = []
    for j in range(64):
        bits = np.zeros(256, np.uint8)
        bits[rng.choice(256, 10 + (j % 3), replace=False)] = 1
        refs.append(q0 ^ np.packbits(bits))
    frames.append(frame(np.array(refs), np.ones(64, bool)))
    frames.append(frame(np.tile(q0, (8, 1)), np.ones(8, bool)))
    return frames


def suite_protocol(rng, quick):
    frames = []
    frames.append(frame(np.zeros((0, 32)), []))                       # empty frame
    frames.append(frame(rand_desc(rng, 30), np.ones(30, bool)))
    frames.append(frame(np.zeros((0, 32)), [], tag=0xE))              # empty aborted frame
    a = rand_desc(rng, 50)
    frames.append(frame(a, np.ones(50, bool), tag=0xE))               # aborted frame: refs kept
    frames.append(frame(noisy(rng, a, 40, 0.1), np.ones(40, bool)))
    b = rand_desc(rng, 20)
    frames.append(frame(b, np.ones(20, bool), inject=[(3, "stray"), (11, "stray")]))
    for nb in (1, 2, 3, 4):                                           # tlast inside record k
        c = noisy(rng, b, 25, 0.1)
        frames.append(frame(c, np.ones(25, bool), inject=[(int(rng.integers(0, 25)), "trunc", nb)]))
        b = c
    D, V = with_invalid(rng, rand_desc(rng, 10), 0.9)
    frames.append(frame(D, V, inject=[(0, "stray")]))
    frames.append(frame(np.zeros((0, 32)), []))
    frames.append(frame(rand_desc(rng, 5), np.zeros(5, bool)))          # only invalid keypoints
    frames.append(frame(rand_desc(rng, 5), np.ones(5, bool)))
    return frames


def homography_seq(img, n, rng, out_hw=(240, 320)):
    H, W = out_hw
    h0, w0 = img.shape
    cx, cy = w0 / 2, h0 / 2
    seq = []
    for k in range(n):
        t = k / max(1, n - 1)
        ang = np.deg2rad(6 * t)
        s = 1.0 + 0.08 * t
        A = np.array([[s * np.cos(ang), -s * np.sin(ang), 0], [s * np.sin(ang), s * np.cos(ang), 0],
                      [0.00004 * t, 0.00003 * t, 1.0]])
        T1 = np.array([[1, 0, -cx], [0, 1, -cy], [0, 0, 1]])
        T2 = np.array([[1, 0, W / 2 + 12 * t], [0, 1, H / 2 - 7 * t], [0, 0, 1]])
        M = T2 @ A @ T1
        import cv2
        seq.append(cv2.warpPerspective(img, M, (W, H), flags=cv2.INTER_LINEAR,
                                       borderMode=cv2.BORDER_REFLECT))
    return seq


def suite_real(rng, cache_ok=True):
    """Engine RTL output streams (list of (name, beats, tlast, frames-for-golden))."""
    import skimage.data as sd
    import datasets
    import rtl_runner
    out = []
    plans = [("camera_t20", datasets._to_gray(sd.camera()), 20, 8),
             ("astronaut_t35", datasets._to_gray(sd.astronaut()), 35, 7)]
    for name, img, t, n in plans:
        cp = os.path.join(BUILD, f"real_{name}.npz")
        if cache_ok and os.path.exists(cp):
            z = np.load(cp)
            beats, tl = z["beats"], z["tlast"]
        else:
            seq = homography_seq(img, n, rng)
            res = rtl_runner.run_frames([{"img": im, "t": t} for im in seq], patch=25, seed=3)
            bl, tll = [], []
            for r in res:
                bl += r["beats"]
                tll += [0] * (len(r["beats"]) - 1) + [1]
            beats, tl = np.array(bl, np.uint64), np.array(tll, np.uint8)
            np.savez(cp, beats=beats, tlast=tl)
        frames = []
        s = 0
        for e in np.nonzero(tl)[0]:
            p = rtl_runner.parse_beats(beats[s:e + 1], True)
            frames.append(frame(bg.words_to_bytes(p["words"]), p["valid"], tag=int(beats[e]) >> 60))
            s = e + 1
        out.append((name, beats, tl, frames))
    return out


def run_icarus(rtl_dir, tot):
    wd = os.path.join(BUILD, "iv")
    os.makedirs(wd, exist_ok=True)
    sim = os.path.join(wd, "sim")
    r = subprocess.run(["iverilog", "-g2012", "-o", sim, os.path.join(TB, "tb_match_iv.sv")]
                       + [os.path.join(rtl_dir, f) for f in RTL_FILES], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit("iverilog failed:\n" + r.stdout + r.stderr)
    res = {}
    for sname, fn, seed in (("protocol", suite_protocol, 11), ("random", suite_random, 12)):
        rng = np.random.default_rng(seed)
        frames = fn(rng, True)
        beats, tl = encode(frames, rng)
        with open(os.path.join(wd, "in.hex"), "w") as f:
            for b, t in zip(beats, tl):
                f.write("%017x\n" % ((int(t) << 64) | int(b)))
        r = subprocess.run(["vvp", "-n", sim, f"+N={len(beats)}", f"+F={int(tl.sum())}",
                            f"+SEED={seed}"], cwd=wd, capture_output=True, text=True)
        if r.returncode or "done" not in r.stdout:
            raise RuntimeError("vvp failed:\n" + r.stdout[-2000:] + r.stderr[-2000:])
        lines = [ln.split() for ln in open(os.path.join(wd, "out.hex"))]
        out = np.array([int(x[1], 16) for x in lines], np.uint64)
        ol = np.array([int(x[0]) for x in lines], np.uint8)
        m = check(frames, out, ol, None, tot, f"icarus/{sname}")
        res[sname] = {"frames": len(frames), "mismatches": m}
        print(f"[icarus {sname}] frames={len(frames)} mismatches={m}")
    return res


# ----------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rtl-dir", default=os.path.join(ROOT, "rtl"))
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--no-real", action="store_true")
    ap.add_argument("--recompute-real", action="store_true")
    ap.add_argument("--icarus", action="store_true")
    a = ap.parse_args()
    os.makedirs(BUILD, exist_ok=True)
    t0 = time.time()
    exe = build(a.rtl_dir)
    tot = {"frames": 0, "queries": 0, "mismatches": 0, "accepted": 0, "max_refs_seen": 0,
           "ref_counts": set(), "cv2": {}, "sims": 0}
    per = {}
    tp = None
    stalls = STALLS[:2] if a.quick else STALLS
    suites = [("random", suite_random), ("ties", suite_ties), ("protocol", suite_protocol)]
    for sname, fn in suites:
        for seed, ins, outs in stalls:
            rng = np.random.default_rng(1000 * seed + len(sname))
            frames = fn(rng, a.quick)
            beats, tl = encode(frames, rng)
            out, ol, oc, st = run_sim(exe, beats, tl, seed, ins, outs, f"{sname}_s{seed}")
            m = check(frames, out, ol, oc, tot, f"{sname}/s{seed}")
            tot["sims"] += 1
            per.setdefault(sname, {"sims": 0, "frames": 0, "mismatches": 0, "cycles": 0})
            per[sname]["sims"] += 1
            per[sname]["frames"] += len(frames)
            per[sname]["mismatches"] += m
            per[sname]["cycles"] += st["cycles"]
            if sname == "random" and ins == 0 and outs == 0:
                tp = throughput(frames, oc, ol)
            print(f"[{sname} seed={seed} in_stall={ins} out_stall={outs}] frames={len(frames)} "
                  f"cycles={st['cycles']} mismatches={m}")
    if not a.no_real:
        for name, beats, tl, frames in suite_real(np.random.default_rng(42), not a.recompute_real):
            for seed, ins, outs in stalls[:3]:
                out, ol, oc, st = run_sim(exe, beats, tl, seed, ins, outs, f"real_{name}_s{seed}")
                m = check(frames, out, ol, oc, tot, f"real/{name}/s{seed}")
                tot["sims"] += 1
                key = f"real_{name}"
                nv = [int(f["valid"].sum()) for f in frames]
                per.setdefault(key, {"sims": 0, "frames": 0, "mismatches": 0, "cycles": 0,
                                     "valid_per_frame": nv,
                                     "kp_per_frame": [len(f["valid"]) for f in frames]})
                per[key]["sims"] += 1
                per[key]["frames"] += len(frames)
                per[key]["mismatches"] += m
                per[key]["cycles"] += st["cycles"]
                if seed == 1:
                    exp = expected(frames)
                    per[key]["accept_per_frame"] = [int(e[2]["accept"].sum()) for e in exp]
                print(f"[real {name} seed={seed} in_stall={ins} out_stall={outs}] "
                      f"frames={len(frames)} valid/frame={nv} mismatches={m}")
    if a.icarus:
        per["icarus"] = run_icarus(a.rtl_dir, tot)
    cv = tot["cv2"]
    rep = {
        "dut": "rtl/fbe_match.sv (MAX_REF=512, LANES=8, OFIFO_DEPTH=16)",
        "golden": "scripts/knn_golden.py knn2 (+ cv2.BFMatcher NORM_HAMMING knnMatch k=2)",
        "frames": tot["frames"], "queries": tot["queries"], "sims": tot["sims"],
        "mismatches": tot["mismatches"],
        "cv2_dist_mismatch": cv.get("dist_mismatch", 0),
        "cv2_idx_mismatch_untied": cv.get("idx_mismatch_untied", 0),
        "cv2_accept_mismatch": cv.get("accept_mismatch", 0),
        "cv2_queries_compared": cv.get("queries", 0),
        "cv2_tied_best": cv.get("tied_best", 0), "cv2_tied_second": cv.get("tied_second", 0),
        "cv2_idx_diff_on_ties": cv.get("idx_diff_on_ties", 0),
        "accepted": tot["accepted"],
        "ref_counts_covered": sorted(tot["ref_counts"]),
        "stall_configs": [{"seed": s, "in_stall": i, "out_stall": o} for s, i, o in stalls],
        "throughput_clk_per_query_by_nref": tp,
        "suites": per,
        "pass": tot["mismatches"] == 0 and cv.get("dist_mismatch", 0) == 0
                and cv.get("idx_mismatch_untied", 0) == 0 and cv.get("accept_mismatch", 0) == 0,
        "seconds": round(time.time() - t0, 1),
    }
    os.makedirs(os.path.dirname(REPORT), exist_ok=True)
    json.dump(rep, open(REPORT, "w"), indent=1)
    print(json.dumps({k: v for k, v in rep.items() if k != "suites"}, indent=1))
    sys.exit(0 if rep["pass"] else 1)


if __name__ == "__main__":
    main()
