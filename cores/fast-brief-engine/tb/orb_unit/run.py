#!/usr/bin/env python3
"""Unit test of rtl/fbe_orb_desc.sv (one pyramid level) against the v2 golden (Verilator).

DUT = tb_orb_top: fbe_fast_nms (LAT 7) + fbe_orb_desc on one padded-raster pin bus, with random
adv gaps, adv held low while stall_req = 1, random rec_ready back-pressure, frame_end / done,
aborted frames (clr mid-frame), back-to-back frames of different sizes, random initial state.

Expected per frame (golden):
    kps = fast_golden.fast_detect_with_score(img, t, nms)
    acc, dmax, dfifo = fbe_golden.admit(kps, W, H, max_kp, limit, True, 31)
    bins, words, valid = orb_golden.describe_v2(img, kps[acc][:, :2])
Every record (x, y, score, valid, bin, desc) and the counters (detected, emitted, drop_maxkp,
drop_fifo) must match; aborted frames: the records are a prefix of the golden list and their number
equals the emitted counter sampled before the clr.
Info only: agreement of the RTL bins with cv2.ORB angles (keypoints detected by cv2.ORB at the same
position, nlevels=1) and with cv2.fastAtan2 of the golden moments (ORB ICAngle formula).

usage: python3 tb/orb_unit/run.py [--no-build] [--quick] [--seeds 0 1 2]
Writes build/reports/orb_unit.json.
"""
import argparse
import json
import math
import os
import struct
import subprocess
import sys
import time

import numpy as np
import cv2

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "model"))
import fast_golden as fg   # noqa: E402
import fbe_golden as fb    # noqa: E402
import orb_golden as og    # noqa: E402
import datasets            # noqa: E402

BUILD = os.environ.get("ORB_BUILD", os.path.join(ROOT, "build", "orb_unit"))
RTLDIR = os.environ.get("ORB_RTL_DIR", os.path.join(ROOT, "rtl"))   # override for mutation checks
TB = os.path.join(ROOT, "tb", "orb_unit")
RTL = ["fbe_linebuf.sv", "fbe_fast_preg.sv", "fbe_fast_score_comb.sv", "fbe_fast_score.sv",
       "fbe_fast_nms.sv", "fbe_fifo.sv", "fbe_orb_lb.sv", "fbe_orb_colproc.sv", "fbe_orb_bin.sv",
       "fbe_orb_steer.sv", "fbe_orb_desc.sv"]
NOLIM = (1 << 21) - 1


def build(max_w, depth):
    mdir = os.path.join(BUILD, f"obj_w{max_w}_d{depth}")
    cmd = ["verilator", "--cc", "--exe", "--build", "-O2", "-j", "2", "-Wall", "-Wno-fatal",
           "--x-initial", "unique", "--x-assign", "unique",
           "-I" + RTLDIR, f"-GMAX_W={max_w}", f"-GKP_FIFO_DEPTH={depth}",
           "--top-module", "tb_orb_top", "--Mdir", mdir, "-CFLAGS", "-O2",
           os.path.join(TB, "tb_orb_top.sv"), *[os.path.join(RTLDIR, f) for f in RTL],
           os.path.join(TB, "harness.cpp")]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-6000:], r.stderr[-6000:])
        raise SystemExit("verilator build failed")
    return os.path.join(mdir, "Vtb_orb_top")


# ---------------------------------------------------------------------------- stimulus
_BASES = None


def bases():
    global _BASES
    if _BASES is None:
        _BASES = datasets.base_images()
    return _BASES


def natural(name, w, h, rng):
    src = bases()[name]
    H, W = src.shape
    sc = max(w / W, h / H) * rng.uniform(1.0, 1.4)
    im = cv2.resize(src, (max(w, int(round(W * sc))), max(h, int(round(H * sc)))),
                    interpolation=cv2.INTER_AREA if sc < 1 else cv2.INTER_LINEAR)
    y0 = int(rng.integers(0, im.shape[0] - h + 1))
    x0 = int(rng.integers(0, im.shape[1] - w + 1))
    return np.ascontiguousarray(im[y0:y0 + h, x0:x0 + w])


def rotated(img, ang):
    h, w = img.shape
    M = cv2.getRotationMatrix2D((w / 2, h / 2), ang, 1.0)
    return cv2.warpAffine(img, M, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)


def F(img, t=20, nms=1, max_kp=NOLIM, limit=1024, abort=-1, tag=""):
    return dict(img=np.ascontiguousarray(img, np.uint8), t=t, nms=nms, max_kp=max_kp, limit=limit,
                abort=abort, tag=tag)


def sim_plan(quick=False, pseed=0):
    rng = np.random.default_rng(2026 + 101 * pseed)
    names = sorted(bases())
    sims = []
    # A: natural images at several sizes, no gaps, always ready
    fr = []
    for (w, h), nm in zip([(640, 480), (320, 240), (160, 120), (97, 61), (200, 150), (480, 360)],
                          ["camera", "astronaut", "coffee", "chelsea", "brick", "china"]):
        fr.append(F(natural(nm, w, h, rng), t=20, tag=f"{nm}{w}x{h}"))
    sims.append(("A_natural", 11, 0, 1000, 640, 1024, fr))
    # B: rotated copies + noise / polygons, gaps and back-pressure, several thresholds / NMS
    fr = []
    base = natural("astronaut", 320, 240, rng)
    for ang in (0, 30, 90, 137, 200):
        fr.append(F(rotated(base, ang), t=20, tag=f"rot{ang}"))
    base2 = natural("camera", 256, 200, rng)
    for ang in (45, 180, 271):
        fr.append(F(rotated(base2, ang), t=12, nms=int(ang != 180), tag=f"cam_rot{ang}"))
    for kind, (w, h), t, nms in [("polygons", (200, 160), 20, 1), ("noise", (120, 90), 40, 1),
                                 ("polygons", (150, 120), 5, 0), ("blobs", (100, 100), 5, 1),
                                 ("sparse_noise", (130, 70), 20, 0), ("saturated", (64, 64), 80, 1),
                                 ("noise", (90, 80), 10, 0)]:
        fr.append(F(datasets.procedural(kind, h, w, rng), t=t, nms=nms, tag=f"{kind}{w}x{h}t{t}n{nms}"))
    sims.append(("B_rot_proc_gaps", 22, 300, 600, 640, 1024, fr))
    # C: tiny sizes 7..40, minimum-valid 35x35, back-to-back different sizes, gaps
    fr = []
    for (w, h) in [(7, 7), (35, 35), (8, 12), (36, 35), (35, 36), (40, 40), (16, 40), (40, 16),
                   (35, 35), (7, 40), (39, 37), (35, 35), (12, 7), (38, 40)]:
        kind = ["noise", "saturated", "polygons", "sparse_noise"][int(rng.integers(4))]
        fr.append(F(datasets.procedural(kind, h, w, rng), t=int(rng.choice([5, 10, 20])),
                    nms=int(rng.integers(2)), tag=f"tiny{w}x{h}{kind}"))
    for nm in ("coins", "text"):
        fr.append(F(natural(nm, 35, 35, rng), t=5, nms=0, tag=f"{nm}35"))
    sims.append(("C_tiny", 33, 500, 300, 640, 1024, fr))
    # D: drops: MAX_KP and small FIFO limits (incl. limit 1), dense keypoints
    fr = []
    for lim, mk, t, nms, nm, (w, h) in [(1, NOLIM, 10, 1, "camera", (200, 150)),
                                        (2, NOLIM, 5, 0, "brick", (160, 120)),
                                        (5, NOLIM, 10, 0, "grass", (300, 200)),
                                        (17, NOLIM, 5, 1, "gravel", (240, 180)),
                                        (1024, 50, 20, 1, "astronaut", (320, 240)),
                                        (3, 40, 10, 0, "coffee", (180, 140)),
                                        (1024, 0, 20, 1, "chelsea", (100, 80)),
                                        (64, 200, 5, 0, "rocket", (400, 300)),
                                        (1024, NOLIM, 5, 0, "gravel", (640, 480))]:
        fr.append(F(natural(nm, w, h, rng), t=t, nms=nms, max_kp=mk, limit=lim,
                    tag=f"{nm}{w}x{h}lim{lim}mk{mk}"))
    sims.append(("D_drops", 44, 150, 900, 640, 1024, fr))
    # E: aborted frames (clr mid-frame) interleaved with complete frames
    fr = []
    for i in range(6):
        w, h = int(rng.integers(60, 260)), int(rng.integers(50, 200))
        img = natural(names[int(rng.integers(len(names)))], w, h, rng)
        Wp, Hp = w + 16, h + 1
        fr.append(F(img, t=10, nms=int(i % 2), abort=int(rng.integers(Wp * 20, Wp * Hp)), tag=f"abort{w}x{h}"))
        fr.append(F(natural(names[int(rng.integers(len(names)))], h, w, rng), t=15, tag=f"after{h}x{w}"))
    fr.append(F(datasets.procedural("noise", 50, 50, rng), t=10, abort=5, tag="abort_early"))
    fr.append(F(datasets.procedural("noise", 50, 50, rng), t=10, tag="after_early"))
    sims.append(("E_abort", 55, 250, 500, 640, 1024, fr))
    # F: small FIFO depth build (KP_FIFO_DEPTH = 16), limit = depth, heavy back-pressure
    fr = []
    for nm, (w, h), t, nms in [("camera", (160, 120), 10, 1), ("text", (200, 100), 5, 0),
                               ("brick", (120, 120), 10, 0)]:
        fr.append(F(natural(nm, w, h, rng), t=t, nms=nms, limit=16, tag=f"d16_{nm}"))
    sims.append(("F_depth16", 66, 200, 150, 640, 16, fr))
    # G: MAX_W = 1280 build, full-width frames
    fr = [F(natural("astronaut", 1280, 60, rng), t=20, tag="w1280x60"),
          F(natural("china", 700, 100, rng), t=15, nms=0, tag="w700x100")]
    sims.append(("G_w1280", 77, 100, 800, 1280, 1024, fr))
    if quick:
        sims = [(n, s, g, r, mw, d, f[:2]) for n, s, g, r, mw, d, f in sims]
    if pseed:
        sims = [(f"s{pseed}_{n}", s + 1000 * pseed, g, r, mw, d, f) for n, s, g, r, mw, d, f in sims]
    return sims


# ---------------------------------------------------------------------------- io
def write_frames(path, frames):
    with open(path, "wb") as f:
        f.write(struct.pack("<i", len(frames)))
        for fr in frames:
            im = fr["img"]
            h, w = im.shape
            f.write(struct.pack("<7i", w, h, fr["t"], fr["nms"], fr["max_kp"], fr["limit"], fr["abort"]))
            f.write(im.tobytes())


def read_out(path):
    raw = np.fromfile(path, np.uint32).reshape(-1, 16).astype(np.int64)
    recs = raw[raw[:, 0] == 1]
    sums = raw[raw[:, 0] == 2]
    return recs, sums


def golden(fr):
    im = fr["img"]
    H, W = im.shape
    kps = fg.fast_detect_with_score(im, fr["t"], bool(fr["nms"]))
    acc, dmax, dfifo = fb.admit(kps, W, H, fr["max_kp"], fr["limit"], True, 31)
    k = kps[acc]
    bins, words, valid, m10, m01 = og.describe_v2(im, k[:, :2])
    return dict(kps=k, bins=bins, words=words, valid=valid, m10=m10, m01=m01,
                detected=len(kps), emitted=len(k), dmax=dmax, dfifo=dfifo)


def rec_words(recs):
    d = recs[:, 7:15].astype(np.uint64)
    return d[:, 0::2] | (d[:, 1::2] << np.uint64(32))


def cv2_orb_agreement(fr, rtl_xy, rtl_bins):
    """Bins of RTL records vs cv2.ORB angles at the same positions (nlevels=1)."""
    im = fr["img"]
    if min(im.shape) < 40:
        return 0, 0, 0
    orb = cv2.ORB_create(nfeatures=1000000, nlevels=1, edgeThreshold=31, fastThreshold=fr["t"],
                         patchSize=31)
    kp = orb.detect(im, None)
    m = {}
    for k in kp:
        x, y = int(round(k.pt[0])), int(round(k.pt[1]))
        m[(x, y)] = int(np.floor(k.angle / 11.25)) % 32
    n = ex = w1 = 0
    for (x, y), b in zip(rtl_xy, rtl_bins):
        c = m.get((int(x), int(y)))
        if c is None:
            continue
        d = min((b - c) % 32, (c - b) % 32)
        n += 1; ex += int(d == 0); w1 += int(d <= 1)
    return n, ex, w1


# ---------------------------------------------------------------------------- directed bin test
def bin_vectors():
    """Random moments + exact tan ties (r*2^16 == p*T_k, r == p) +-1, axes, all quadrants."""
    rng = np.random.default_rng(99)
    M = (1 << 21) - 1
    v = [(0, 0), (1, 0), (0, 1), (-1, 0), (0, -1), (1, 1), (-1, -1), (M, M), (-M, M), (M, 0), (0, -M)]
    v += [tuple(int(a) for a in rng.integers(-M, M + 1, 2)) for _ in range(20000)]
    v += [tuple(int(a) for a in rng.integers(-40, 41, 2)) for _ in range(3000)]
    base = []
    for T in og.TAN_Q16 + [65536]:
        g = math.gcd(T, 65536)
        sp, sr = 65536 // g, T // g          # p*T == r*65536 for p = m*sp, r = m*sr
        for m in list(range(1, 6)) + [int(x) for x in rng.integers(1, max(2, M // max(sp, sr)), 30)]:
            p, r = m * sp, m * sr
            if max(p, r) > M:
                continue
            for dp in (-1, 0, 1):
                for dr in (-1, 0, 1):
                    base.append((p + dp, r + dr))
                    base.append((r + dr, p + dp))     # r > p branch
    for p, r in base:
        if p <= 0 or r < 0:
            continue
        # quadrant q: (x, y) from (p, r) with the golden's start axes
        v += [(p, r), (-r, p), (-p, -r), (r, -p)]
    return v


def run_bin_test():
    mdir = os.path.join(BUILD, "obj_bin")
    cmd = ["verilator", "--cc", "--exe", "--build", "-O2", "-j", "2", "-Wall", "-Wno-fatal",
           "-I" + RTLDIR, "--top-module", "fbe_orb_bin", "--Mdir", mdir,
           os.path.join(RTLDIR, "fbe_orb_bin.sv"), os.path.join(TB, "tb_bin.cpp")]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-3000:], r.stderr[-3000:])
        raise SystemExit("verilator build failed (bin)")
    vec = bin_vectors()
    fin, fout = os.path.join(BUILD, "bin_in.bin"), os.path.join(BUILD, "bin_out.bin")
    with open(fin, "wb") as f:
        f.write(struct.pack("<i", len(vec)))
        f.write(np.array(vec, np.int32).tobytes())
    subprocess.run([os.path.join(mdir, "Vfbe_orb_bin"), fin, fout], check=True)
    got = np.fromfile(fout, np.int32)
    exp = np.array([og.angle_bin(x, y) for x, y in vec])
    bad = int((got != exp).sum())
    if bad:
        j = int(np.argmax(got != exp))
        print(f"  bin test: first mismatch m10={vec[j][0]} m01={vec[j][1]} rtl={got[j]} golden={exp[j]}")
    print(f"  fbe_orb_bin directed test: {len(vec)} vectors (random, exact tan / 45-degree ties +-1, "
          f"axes, all quadrants), mismatches={bad}", flush=True)
    return len(vec), bad


# ---------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-build", action="store_true")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--only", nargs="*", default=None)
    ap.add_argument("--seeds", type=int, nargs="+", default=[0, 1, 2],
                    help="plan seeds: each one re-runs every simulation with other crops / stall seeds")
    a = ap.parse_args()
    os.makedirs(BUILD, exist_ok=True)
    sims = [s for ps in a.seeds for s in sim_plan(a.quick, ps)]
    if a.only:
        sims = [s for s in sims if s[0] in a.only or s[0].split("_")[0] in a.only]
    exes = {}
    tot = dict(frames=0, aborted_frames=0, keypoints=0, valid_desc=0, mismatches=0, counter_mismatches=0,
               drop_maxkp=0, drop_fifo=0, cycles=0, advs=0, stall_cycles=0, n_busy=0, busy_sum=0,
               busy_max=0, timeouts=0, cv2_orb_n=0, cv2_orb_exact=0, cv2_orb_within1=0,
               fastatan2_n=0, fastatan2_exact=0, fastatan2_within1=0, frames_with_drops=0)
    sim_rows = []
    nbv, nbb = run_bin_test()
    tot["bin_test_vectors"] = nbv
    tot["bin_test_mismatches"] = nbb
    for name, seed, gap, ready, max_w, depth, frames in sims:
        key = (max_w, depth)
        if key not in exes:
            exes[key] = (os.path.join(BUILD, f"obj_w{max_w}_d{depth}", "Vtb_orb_top") if a.no_build
                         else build(max_w, depth))
        fin = os.path.join(BUILD, f"{name}_frames.bin")
        fout = os.path.join(BUILD, f"{name}_out.bin")
        write_frames(fin, frames)
        t0 = time.time()
        r = subprocess.run([exes[key], fin, fout, str(seed), str(gap), str(ready),
                            f"+verilator+seed+{seed}", "+verilator+rand+reset+2"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            print(r.stdout[-3000:], r.stderr[-3000:])
            raise SystemExit(f"harness failed ({name})")
        dt = time.time() - t0
        recs, sums = read_out(fout)
        smis = 0
        sk = sv = 0
        s_cyc = s_adv = s_stall = 0
        for i, fr in enumerate(frames):
            g = golden(fr)
            R = recs[recs[:, 1] == i]
            S = sums[sums[:, 1] == i]
            assert len(S) == 1, f"{name} frame {i}: no summary"
            S = S[0]
            H, W = fr["img"].shape
            aborted = bool(S[6])
            n = len(R)
            exp_n = g["emitted"]
            bad = 0
            msg = []
            if S[13]:
                bad += 1; msg.append(f"timeout/protocol code {S[13]}")
            if aborted:
                if n > exp_n or n != S[3]:
                    bad += 1; msg.append(f"aborted: {n} records, emitted counter {S[3]}, golden {exp_n}")
                m = min(n, exp_n)
            else:
                if n != exp_n:
                    bad += 1; msg.append(f"{n} records, golden {exp_n}")
                cnt = (S[2], S[3], S[4], S[5])
                gc = (g["detected"], g["emitted"], g["dmax"], g["dfifo"])
                if cnt != gc:
                    tot["counter_mismatches"] += 1
                    bad += 1; msg.append(f"counters {cnt} golden {gc}")
                m = min(n, exp_n)
            gk = g["kps"][:m]
            gw = g["words"][:m]
            rw = rec_words(R[:m])
            ok = ((R[:m, 2] == gk[:, 0]) & (R[:m, 3] == gk[:, 1]) & (R[:m, 4] == gk[:, 2])
                  & (R[:m, 5] == g["valid"][:m].astype(np.int64)) & (R[:m, 6] == g["bins"][:m])
                  & np.all(rw == gw, axis=1))
            nb = int((~ok).sum())
            if nb:
                j = int(np.argmax(~ok))
                msg.append(f"{nb} record mismatches, first #{j}: rtl {R[j, 2:7].tolist()} "
                           f"golden {gk[j].tolist()} v={int(g['valid'][j])} bin={int(g['bins'][j])}")
            bad += nb
            smis += bad
            sk += m
            nvalid = int(g["valid"][:m].sum())
            sv += nvalid
            # info: bins vs cv2
            sel = R[:m, 5] == 1
            if sel.any() and not aborted and bad == 0:
                c_n, c_ex, c_w1 = cv2_orb_agreement(fr, R[:m][sel, 2:4], R[:m][sel, 6])
                tot["cv2_orb_n"] += c_n; tot["cv2_orb_exact"] += c_ex; tot["cv2_orb_within1"] += c_w1
                vv = g["valid"][:m]
                ang = np.array([cv2.fastAtan2(float(y), float(x)) for x, y in
                                zip(g["m10"][:m][vv], g["m01"][:m][vv])])
                cb = np.floor(ang / 11.25).astype(np.int64) % 32
                rb = R[:m][sel, 6]
                d = np.minimum((rb - cb) % 32, (cb - rb) % 32)
                tot["fastatan2_n"] += len(d); tot["fastatan2_exact"] += int((d == 0).sum())
                tot["fastatan2_within1"] += int((d <= 1).sum())
            tot["frames"] += 1
            tot["aborted_frames"] += int(aborted)
            tot["keypoints"] += m
            tot["valid_desc"] += nvalid
            if not aborted:
                tot["drop_maxkp"] += g["dmax"]; tot["drop_fifo"] += g["dfifo"]
                tot["frames_with_drops"] += int(g["dmax"] + g["dfifo"] > 0)
            tot["cycles"] += int(S[7]); tot["advs"] += int(S[8]); tot["stall_cycles"] += int(S[9])
            s_cyc += int(S[7]); s_adv += int(S[8]); s_stall += int(S[9])
            tot["n_busy"] += int(S[10]); tot["busy_sum"] += int(S[12])
            tot["busy_max"] = max(tot["busy_max"], int(S[11]))
            tot["timeouts"] += int(S[13] != 0)
            if msg:
                print(f"  {name} frame {i} {fr['tag']} ({W}x{H} t={fr['t']} nms={fr['nms']}): " + "; ".join(msg))
        tot["mismatches"] += smis
        row = dict(sim=name, seed=seed, gap_permille=gap, ready_permille=ready, max_w=max_w,
                   kp_fifo_depth=depth, frames=len(frames), keypoints=sk, valid_desc=sv, mismatches=smis,
                   cycles=s_cyc, advs=s_adv, stall_cycles=s_stall,
                   stall_per_valid_kp=round(s_stall / max(sv, 1), 1), seconds=round(dt, 1))
        sim_rows.append(row)
        print(f"  {name:16s} MAX_W={max_w} depth={depth} seed={seed} gap={gap/10:.0f}% ready={ready/10:.0f}% "
              f"frames={len(frames)} records={sk} valid={sv} mismatches={smis} ({dt:.1f}s; {r.stderr.strip()})",
              flush=True)
    nv = max(tot["valid_desc"], 1)
    rep = dict(tot)
    rep["plan_seeds"] = a.seeds
    rep["sims"] = sim_rows
    rep["stall_cycles_per_valid_kp"] = round(tot["stall_cycles"] / nv, 2)
    rep["cycles_per_kp_mean"] = round(tot["busy_sum"] / max(tot["n_busy"], 1), 2)
    rep["cycles_per_kp_max"] = tot["busy_max"]
    rep["cycles_per_kp_note"] = ("cycles_per_kp_* = background engine occupancy per desc-valid keypoint "
                                 "(capture -> record written, incl. output back-pressure); the pin bus "
                                 "is stalled 36 cycles per valid keypoint plus waits when the next pop "
                                 "is due while the engine is busy (stall_cycles_per_valid_kp, includes "
                                 "output-buffer-full stalls under rec_ready back-pressure)")
    rep["cycles_over_advs"] = round(tot["cycles"] / max(tot["advs"], 1), 3)
    if tot["cv2_orb_n"]:
        rep["cv2_orb_bin_exact"] = round(tot["cv2_orb_exact"] / tot["cv2_orb_n"], 5)
        rep["cv2_orb_bin_within1"] = round(tot["cv2_orb_within1"] / tot["cv2_orb_n"], 5)
    if tot["fastatan2_n"]:
        rep["fastatan2_bin_exact"] = round(tot["fastatan2_exact"] / tot["fastatan2_n"], 5)
        rep["fastatan2_bin_within1"] = round(tot["fastatan2_within1"] / tot["fastatan2_n"], 5)
    rep["pass"] = bool(tot["mismatches"] == 0 and tot["bin_test_mismatches"] == 0 and tot["timeouts"] == 0 and tot["frames"] >= (1 if a.quick or a.only else 60))
    os.makedirs(os.path.join(ROOT, "build", "reports"), exist_ok=True)
    if not (a.quick or a.only or "ORB_RTL_DIR" in os.environ):
        json.dump(rep, open(os.path.join(ROOT, "build", "reports", "orb_unit.json"), "w"), indent=1)
    print(json.dumps({k: v for k, v in rep.items() if k != "sims"}))
    print("PASS" if rep["pass"] else "FAIL")
    return 0 if rep["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
