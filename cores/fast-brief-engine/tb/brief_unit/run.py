#!/usr/bin/env python3
"""Unit test for rtl/fbe_brief.sv against model/brief_golden.py.

For PATCH in {25, 31}: build a Verilator model (tb_brief_top + harness.cpp),
run several simulations (each with back-to-back frames of different sizes and
its own adv-gap seed / density), and check that for EVERY desc-valid centre of
every frame the RTL descriptor equals the golden one.  Then a Hamming check:
500 random valid centres of an image and of a warped copy, BFMatcher and full
distance matrices from RTL descriptors == from golden descriptors.

usage: python3 tb/brief_unit/run.py [--patch 25 31] [--no-build]
Build outputs go to build/brief_unit/.
"""
import argparse
import os
import struct
import subprocess
import sys
import time

import numpy as np
import cv2

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "model"))
import brief_golden as bg   # noqa: E402
import datasets             # noqa: E402

BUILD = os.path.join(ROOT, "build", "brief_unit")
RTL = [os.path.join(ROOT, "rtl", f) for f in ("fbe_brief.sv", "fbe_brief_linebuf.sv")]
TB = os.path.join(ROOT, "tb", "brief_unit")
MAX_W = 1280


# ----------------------------------------------------------------------------
def build(patch):
    mdir = os.path.join(BUILD, f"obj_p{patch}")
    cmd = ["verilator", "--cc", "--exe", "--build", "-O2", "-j", "4", "-Wall",
           "-I" + os.path.join(ROOT, "rtl"), f"-GPATCH={patch}", f"-GMAX_W={MAX_W}",
           "--top-module", "tb_brief_top", "--Mdir", mdir,
           os.path.join(TB, "tb_brief_top.sv"), *RTL, os.path.join(TB, "harness.cpp")]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-4000:], r.stderr[-4000:])
        raise SystemExit(f"verilator build failed for PATCH={patch}")
    return os.path.join(mdir, "Vtb_brief_top")


# ----------------------------------------------------------------------------
_CORPUS = None


def corpus():
    global _CORPUS
    if _CORPUS is None:
        _CORPUS = [im for _, im in datasets.frames(40, seed=7, max_h=480, max_w=640, tiny_frac=0.0)
                   if min(im.shape) >= 32]
    return _CORPUS


def make_frame(kind, w, h, rng):
    if kind == "img":
        src = corpus()[int(rng.integers(len(corpus())))]
        return cv2.resize(src, (w, h), interpolation=cv2.INTER_AREA)
    return datasets.procedural(kind, h, w, rng)


def warp(img, ang=7.0, sc=1.05):
    h, w = img.shape
    M = cv2.getRotationMatrix2D((w / 2, h / 2), ang, sc)
    return cv2.warpAffine(img, M, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)


def sim_plan(patch):
    """List of simulations: (name, seed, gap_permille, [frames])."""
    R = (patch - 1) // 2
    m = 2 * R + 5                       # smallest frame with exactly one valid centre
    rng = np.random.default_rng(1000 + patch)
    sims = []
    sims.append(("A_nogap", 11, 0, [
        make_frame("noise", m, m, rng),
        make_frame("img", 160, 120, rng),
        make_frame("saturated", m + 1, m + 3, rng),
        make_frame("img", 97, 61, rng),
        make_frame("img", m, m, rng),
    ]))
    sims.append(("B_gap300", 22, 300, [
        make_frame("img", 160, 120, rng),
        make_frame("noise", m, m, rng),
        make_frame("img", 120, 160, rng),
        make_frame("img", MAX_W, m + 2, rng),          # full-width rows
        make_frame("polygons", 64, 48, rng),
        make_frame("blobs", m, m, rng),
    ]))
    base = make_frame("img", 160, 120, rng)
    sims.append(("C_gap700", 33, 700, [
        base,
        warp(base),                                    # Hamming pair (frames 0, 1)
        make_frame("img", 200, m, rng),
        make_frame("sparse_noise", m, 90, rng),
    ]))
    return sims


# ----------------------------------------------------------------------------
def write_frames(path, frames):
    with open(path, "wb") as f:
        f.write(struct.pack("<i", len(frames)))
        for im in frames:
            im = np.ascontiguousarray(im, np.uint8)
            h, w = im.shape
            f.write(struct.pack("<ii", w, h))
            f.write(im.tobytes())


def read_dump(path):
    raw = np.fromfile(path, np.uint32)
    lat, patch = int(raw[0]), int(raw[1])
    rec = raw[2:].reshape(-1, 11)
    fr, x, y = rec[:, 0].astype(np.int64), rec[:, 1].astype(np.int64), rec[:, 2].astype(np.int64)
    w32 = rec[:, 3:].astype(np.uint64)
    words = w32[:, 0::2] | (w32[:, 1::2] << np.uint64(32))      # (N, 4) uint64
    return lat, patch, fr, x, y, words


def valid_centres(w, h, patch):
    R = (patch - 1) // 2
    xs = np.arange(R + 2, w - 2 - R)
    ys = np.arange(R + 2, h - 2 - R)
    yy, xx = np.meshgrid(ys, xs, indexing="ij")
    return np.stack([xx.ravel(), yy.ravel()], 1)


def hamming_full(a, b, chunk=50):
    return np.concatenate([bg.hamming(a[i:i + chunk], b) for i in range(0, len(a), chunk)], 0)


def cv_norm_full(a, b):
    return np.array([[cv2.norm(a[i], b[j], cv2.NORM_HAMMING) for j in range(len(b))]
                     for i in range(len(a))], np.int64)


# ----------------------------------------------------------------------------
def run_patch(patch, exe, results):
    sims = sim_plan(patch)
    tot_frames = tot_desc = tot_mis = 0
    hamming_pair = None
    for name, seed, gap, frames in sims:
        tag = f"p{patch}_{name}"
        fin = os.path.join(BUILD, f"{tag}_frames.bin")
        fout = os.path.join(BUILD, f"{tag}_dump.bin")
        write_frames(fin, frames)
        t0 = time.time()
        r = subprocess.run([exe, fin, fout, str(seed), str(gap)], capture_output=True, text=True)
        if r.returncode != 0:
            print(r.stdout, r.stderr)
            raise SystemExit(f"harness failed ({tag})")
        lat, p_rtl, fr, x, y, words = read_dump(fout)
        assert p_rtl == patch
        sim_desc = sim_mis = 0
        for i, im in enumerate(frames):
            h, w = im.shape
            sel = fr == i
            cen = valid_centres(w, h, patch)
            got = np.stack([x[sel], y[sel]], 1)
            # every valid centre exactly once, in raster order
            if got.shape != cen.shape or not np.array_equal(got, cen):
                print(f"  {tag} frame {i}: centre set mismatch ({len(got)} vs {len(cen)})")
                sim_mis += max(len(cen), 1)
                continue
            gold, gv = bg.describe(im, cen, patch)
            assert gv.all()
            bad = np.any(words[sel] != gold, axis=1)
            nb = int(bad.sum())
            if nb:
                j = int(np.argmax(bad))
                print(f"  {tag} frame {i} ({w}x{h}): {nb} mismatches, first at {tuple(cen[j])}")
            sim_desc += len(cen)
            sim_mis += nb
            if name.startswith("C") and i in (0, 1):
                if hamming_pair is None:
                    hamming_pair = {}
                hamming_pair[i] = (cen, words[sel], gold)
        print(f"  PATCH={patch} {name:9s} seed={seed} gap={gap/10:.0f}% frames={len(frames)} "
              f"sizes={[f'{f.shape[1]}x{f.shape[0]}' for f in frames]} LAT={lat} "
              f"desc={sim_desc} mismatches={sim_mis}  ({time.time()-t0:.1f}s, {r.stderr.strip()})")
        tot_frames += len(frames)
        tot_desc += sim_desc
        tot_mis += sim_mis

    # ---- Hamming / BFMatcher check -------------------------------------------
    rng = np.random.default_rng(500 + patch)
    sets = {}
    for i in (0, 1):
        cen, rtl_w, gold_w = hamming_pair[i]
        idx = rng.choice(len(cen), 500, replace=False)
        sets[i] = (bg.words_to_bytes(rtl_w[idx]), bg.words_to_bytes(gold_w[idx]))
    (ra, ga), (rb, gb) = sets[0], sets[1]
    bf = cv2.BFMatcher(cv2.NORM_HAMMING)
    mr = bf.match(ra, rb)
    mg = bf.match(ga, gb)
    m_r = [(m.queryIdx, m.trainIdx, int(m.distance)) for m in mr]
    m_g = [(m.queryIdx, m.trainIdx, int(m.distance)) for m in mg]
    d_r = hamming_full(ra, rb)
    d_g = hamming_full(ga, gb)
    cv_r = cv_norm_full(ra, rb)
    cv_g = cv_norm_full(ga, gb)
    # spot-check cv2.norm on the matched pairs
    cn_r = [int(cv2.norm(ra[q], rb[t], cv2.NORM_HAMMING)) for q, t, _ in m_r]
    cn_g = [int(cv2.norm(ga[q], gb[t], cv2.NORM_HAMMING)) for q, t, _ in m_g]
    ham_ok = (m_r == m_g and np.array_equal(d_r, d_g) and np.array_equal(cv_r, cv_g)
              and np.array_equal(d_r, cv_r) and cn_r == cn_g
              and cn_r == [d for _, _, d in m_r])
    ham_mis = int((d_r != d_g).sum())
    mean_d = float(np.mean([d for _, _, d in m_r]))
    print(f"  PATCH={patch} Hamming: 500x500 (image vs warped copy) BFMatcher matches equal={m_r == m_g}, "
          f"distance-matrix mismatches={ham_mis}, cv2.norm matrix==numpy: {np.array_equal(d_r, cv_r)}, "
          f"cv2.norm on matches equal: {cn_r == cn_g}, mean match dist={mean_d:.1f} -> {'OK' if ham_ok else 'FAIL'}")
    results[patch] = dict(frames=tot_frames, desc=tot_desc, mismatches=tot_mis, hamming_ok=ham_ok,
                          hamming_mismatches=ham_mis)
    return tot_mis == 0 and ham_ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--patch", type=int, nargs="+", default=[25, 31])
    ap.add_argument("--no-build", action="store_true")
    a = ap.parse_args()
    os.makedirs(BUILD, exist_ok=True)
    ok = True
    results = {}
    for patch in a.patch:
        exe = (os.path.join(BUILD, f"obj_p{patch}", "Vtb_brief_top") if a.no_build else build(patch))
        ok &= run_patch(patch, exe, results)
    print("SUMMARY")
    for p, r in results.items():
        print(f"  PATCH={p}: frames={r['frames']} descriptors compared={r['desc']} "
              f"mismatches={r['mismatches']} hamming={'OK' if r['hamming_ok'] else 'FAIL'}")
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
