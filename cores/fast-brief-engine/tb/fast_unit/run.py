#!/usr/bin/env python3
"""Unit test of rtl/fbe_fast_nms.sv against model/fast_golden.py (Verilator).

Builds the C++ harness (tb_fast.cpp), generates a frame corpus, runs every frame
with several (threshold, NMS) settings back-to-back in one simulation with random
adv gaps / clr placements, and checks

  (a) the keypoint list of every frame == fast_golden.fast_detect_with_score
      (x, y, score and raster order), and
  (b) every keypoint is presented at pin  y*Wp + x + 4*Wp + 4 + LAT,
  (c) outputs never change on cycles with adv = 0.

Stimulus also covers aborted frames (feeding stops mid-frame, clr pulse, next frame
starts; keypoints presented before the abort must match, none after), rst_n pulses
between frames, clr coinciding with pin 0, frames without clr, random initial state
of all registers / RAMs (Verilator --x-initial unique, seeded per run).

Exit code 0 only if there are 0 mismatches.

usage: tb/fast_unit/run.py [--seeds 1 2] [--nframes 40] [--quick]
"""
import argparse
import json
import os
import re
import struct
import subprocess
import sys
import time

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "model"))
import fast_golden as fg  # noqa: E402
import datasets  # noqa: E402

RTL = ["rtl/fbe_linebuf.sv", "rtl/fbe_fast_preg.sv", "rtl/fbe_fast_score_comb.sv",
       "rtl/fbe_fast_score.sv",
       "rtl/fbe_fast_nms.sv"]
BUILD = os.path.join(ROOT, "build", "fast_unit")
THRESHOLDS = [0, 1, 5, 10, 20, 40, 80, 255]


def rtl_lat():
    src = open(os.path.join(ROOT, "rtl/fbe_fast_nms.sv")).read()
    m = re.search(r"localparam\s+(?:integer\s+)?LAT\s*=\s*(\d+)\s*;", src)
    assert m, "LAT localparam not found"
    return int(m.group(1))


def build():
    obj = os.path.join(BUILD, "obj")
    # --x-initial/--x-assign unique + runtime +verilator+rand+reset+2: every register
    # and line-buffer word starts random (seeded), so nothing relies on reset values.
    cmd = ["verilator", "--cc", "--exe", "--build", "-O3", "-j", "0", "-Wall",
           "--x-initial", "unique", "--x-assign", "unique",
           "--top-module", "fbe_fast_nms", "-Mdir", obj,
           "-CFLAGS", "-O2", *[os.path.join(ROOT, f) for f in RTL],
           os.path.join(ROOT, "tb/fast_unit/tb_fast.cpp")]
    subprocess.run(cmd, cwd=ROOT, check=True, stdout=subprocess.DEVNULL)
    return os.path.join(obj, "Vfbe_fast_nms")


def special_frames(rng):
    out = []
    # tiny frames 7x7 .. 16x16 (noise and saturated)
    for h, w in [(7, 7), (7, 8), (8, 7), (7, 16), (16, 7), (9, 11), (12, 10),
                 (13, 16), (16, 13), (16, 16)]:
        out.append((f"tinynoise_{h}x{w}", rng.integers(0, 256, (h, w), dtype=np.uint8)))
    for h, w in [(7, 7), (10, 14), (16, 16)]:
        out.append((f"tinysat_{h}x{w}",
                    (rng.random((h, w)) < 0.5).astype(np.uint8) * 255))
    out.append(("sat_40x56", (rng.random((40, 56)) < 0.5).astype(np.uint8) * 255))
    out.append(("noise_48x64", rng.integers(0, 256, (48, 64), dtype=np.uint8)))
    out.append(("zeros_20x30", np.zeros((20, 30), np.uint8)))
    out.append(("ones255_20x30", np.full((20, 30), 255, np.uint8)))
    # isolated extreme points on 0 / 255 backgrounds (score 254 corners)
    a = np.zeros((24, 24), np.uint8); a[5::6, 5::6] = 255
    out.append(("dots255_24x24", a))
    b = np.full((24, 24), 255, np.uint8); b[4::5, 4::5] = 0
    out.append(("dots0_24x24", b))
    c = ((np.indices((32, 32)).sum(0) // 2) % 2 * 255).astype(np.uint8)
    out.append(("checker2_32x32", c))
    # full-width frame: exercises the whole line-buffer depth (MAX_W = 1280)
    out.append(("wide_9x1280", rng.integers(0, 256, (9, 1280), dtype=np.uint8)))
    out.append(("tall_100x7", rng.integers(0, 256, (100, 7), dtype=np.uint8)))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3, 4])
    ap.add_argument("--nframes", type=int, default=60)
    ap.add_argument("--quick", action="store_true", help="fewer settings per frame")
    args = ap.parse_args()

    os.makedirs(BUILD, exist_ok=True)
    lat = rtl_lat()
    t0 = time.time()
    exe = build()
    print(f"built harness in {time.time() - t0:.1f}s, LAT={lat}")

    rng = np.random.default_rng(20261204)
    base = datasets.frames(args.nframes, seed=7, max_h=64, max_w=96, tiny_frac=0.25)
    base += special_frames(rng)
    fi_noise = len(base)
    base.append(("repro_noise_20x40",
                 np.random.default_rng(0).integers(0, 256, (20, 40), np.uint8)))
    fi_flat = len(base)
    base.append(("repro_flat_37x44", np.full((37, 44), 128, np.uint8)))
    settings = [(t, n) for t in THRESHOLDS for n in (0, 1)]
    if args.quick:
        settings = [(t, n) for t in (0, 10, 255) for n in (0, 1)]

    total = dict(runs=0, kps=0, mismatch=0, pin_err=0, hold=0, frames=len(base),
                 settings=len(settings), cycles=0, pins=0)
    for seed in args.seeds:
        r = np.random.default_rng(seed)
        jobs = [(fi, t, n) for fi in range(len(base)) for (t, n) in settings]
        order = r.permutation(len(jobs))
        jobs = [jobs[i] for i in order]
        # per job: (frame, t, nms, clr_mode, gap, abort_pins)
        jobs = [(fi, t, n, int(r.integers(0, 4)), int(r.choice([0, 0, 5, 30, 75])),
                 0 if r.random() < 0.85 else
                 int(r.integers(1, (base[fi][1].shape[0] + 1) * (base[fi][1].shape[1] + 16))))
                for fi, t, n in jobs]
        # Regression: aborted noise frame followed by a flat frame
        for ab in (5 * 56 + 20, 12 * 56 + 3, 19 * 56 + 30, 20 * 56 + 10):
            jobs = [(fi_noise, 5, 0, 0, 0, ab), (fi_flat, 20, 1, 0, 0, 0),
                    (fi_noise, 5, 0, 1, 10, ab), (fi_flat, 20, 1, 0, 10, 0)] + jobs
        binp = os.path.join(BUILD, f"frames_s{seed}.bin")
        outp = os.path.join(BUILD, f"kps_s{seed}.txt")
        with open(binp, "wb") as f:
            f.write(b"FBF1" + struct.pack("<I", len(jobs)))
            for fi, t, n, clr_mode, gap, ab in jobs:
                img = base[fi][1]
                h, w = img.shape
                gseed = int(r.integers(1, 2**32))
                f.write(struct.pack("<HHBBBBII", w, h, t, n, clr_mode, gap, gseed, ab))
                f.write(np.ascontiguousarray(img, np.uint8).tobytes())
        ts = time.time()
        subprocess.run([exe, binp, outp, "+verilator+rand+reset+2",
                        f"+verilator+seed+{seed}"], check=True)
        tsim = time.time() - ts

        got = {i: [] for i in range(len(jobs))}
        hold = None
        for line in open(outp):
            p = line.split()
            if p[0] == "K":
                fr, pin, x, y, s = map(int, p[1:])
                got[fr].append((x, y, s, pin))
            elif p[0] == "F":
                total["pins"] += int(p[2])
                total["cycles"] += int(p[3])
            elif p[0] == "E":
                hold = int(p[1])
        assert hold is not None, "harness did not finish"
        total["hold"] += hold

        mism = pin_err = nk = 0
        for k, (fi, t, n, _cm, _gap, ab) in enumerate(jobs):
            name, img = base[fi]
            h, w = img.shape
            wp = w + 16
            exp = [tuple(int(v) for v in row) for row in fg.fast_detect_with_score(img, t, bool(n))]
            if ab:   # aborted frame: only keypoints presented before the abort
                exp = [e for e in exp if e[1] * wp + e[0] + 4 * wp + 4 + lat < ab]
            g = got[k]
            nk += len(exp)
            if [e for e in exp] != [(x, y, s) for x, y, s, _ in g]:
                mism += 1
                if mism <= 5:
                    es, gs = set(exp), set((x, y, s) for x, y, s, _ in g)
                    print(f"MISMATCH seed={seed} job={k} {name} {w}x{h} t={t} nms={n}: "
                          f"exp {len(exp)} got {len(g)}; missing {sorted(es - gs)[:5]} "
                          f"extra {sorted(gs - es)[:5]}")
            for x, y, s, pin in g:
                if pin != y * wp + x + 4 * wp + 4 + lat:
                    pin_err += 1
                    if pin_err <= 5:
                        print(f"PIN ERROR job={k} {name} kp=({x},{y}) pin={pin} "
                              f"expected {y * wp + x + 4 * wp + 4 + lat}")
        print(f"seed {seed}: {len(jobs)} frame-runs, {nk} keypoints, frame mismatches {mism}, "
              f"pin errors {pin_err}, hold violations {hold}, aborted frames "
              f"{sum(1 for j in jobs if j[5])}, sim {tsim:.1f}s")
        total["runs"] += len(jobs)
        total["kps"] += nk
        total["mismatch"] += mism
        total["pin_err"] += pin_err

    total["lat"] = lat
    print(json.dumps(total))
    with open(os.path.join(BUILD, "report.json"), "w") as f:
        json.dump(total, f, indent=1)
    ok = total["mismatch"] == 0 and total["pin_err"] == 0 and total["hold"] == 0
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
