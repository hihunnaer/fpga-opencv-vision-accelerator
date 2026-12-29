#!/usr/bin/env python3
"""Unit test of rtl/fbe_pyrdown.sv + rtl/fbe_lvl_raster.sv (2-level pyramid chain, Verilator).

Chain (tb/pyr_unit/tb_pyr_chain.sv):
  level-0 pin bus (C++ generator, random adv gaps, padded raster W+16 x H+1)
  -> fbe_pyrdown -> fbe_lvl_raster (level-1 bus) -> fbe_pyrdown -> fbe_lvl_raster (level-2 bus)
with random bursty back-end stalls (stall_dn) on both levels.

Checked:
  * level-1 / level-2 real pixels taken from the pin buses (px < W', py < H') ==
    cv2.pyrDown applied once / twice (pyr_golden is also checked against cv2 per frame);
  * padded-raster structure of both level buses, virtual pixels 0, clr before first adv,
    frame_done timing, no adv while stalled, next-level cfg (in the C++ harness);
  * raster order / no missing or extra pyrdown outputs, FIFO never overflows
    (RTL immediate assertions, Verilator --assert);
  * aborted frames (clr mid-frame): pixels presented before the abort are a prefix of the
    golden, and the next frame is exact.
Two builds: default (FIFO_DEPTH 32, AF_MARGIN 4, producers react immediately) and stress
(FIFO_DEPTH 5, AF_MARGIN 4, both producers react 3 cycles late = the margin limit).
--negative additionally runs AF_MARGIN 1 with LAG 4 (margin too small) and expects the
overflow assertion to fire (shows the check is live).

usage: tb/pyr_unit/run.py [--quick] [--negative]
Writes build/reports/pyr_unit.json; exit 0 only with 0 mismatches / 0 errors.
"""
import argparse
import json
import os
import struct
import subprocess
import sys
import time

import cv2
import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "model"))
import pyr_golden as pg  # noqa: E402
import datasets  # noqa: E402

RTL = ["rtl/fbe_brief_linebuf.sv", "rtl/fbe_fifo.sv", "rtl/fbe_pyrdown.sv",
       "rtl/fbe_lvl_raster.sv", "tb/pyr_unit/tb_pyr_chain.sv"]
BUILD = os.path.join(ROOT, "build", "pyr_unit")

VARIANTS = {
    "default": dict(FIFO_DEPTH=32, AF_MARGIN=4, LAG=0),
    "stress": dict(FIFO_DEPTH=5, AF_MARGIN=4, LAG=3),
    # fbe_pyrdown pushes at most every 2nd producer adv, so with it as the producer an
    # overflow needs R >= 2M+1 (M=4 tolerates R <= 8); the negative test uses M=1, R=4
    "negative": dict(FIFO_DEPTH=3, AF_MARGIN=1, LAG=4),
}


def build(name, prm):
    obj = os.path.join(BUILD, "obj_" + name)
    cmd = ["verilator", "--cc", "--exe", "--build", "-O3", "-j", "2", "-Wall", "--assert",
           "--x-initial", "unique", "--x-assign", "unique",
           "--top-module", "tb_pyr_chain", "-Mdir", obj, "-CFLAGS", "-O2",
           *[f"-G{k}={v}" for k, v in prm.items()],
           # v1 fbe_fifo compares its small count with a 32-bit constant: Verilator warns
           # only for -G-overridden tiny depths (stress builds); not a functional issue
           *(["-Wno-WIDTHEXPAND"] if prm["FIFO_DEPTH"] != 32 else []),
           *[os.path.join(ROOT, f) for f in RTL],
           os.path.join(ROOT, "tb/pyr_unit/tb_pyr.cpp")]
    subprocess.run(cmd, cwd=ROOT, check=True, stdout=subprocess.DEVNULL)
    return os.path.join(obj, "Vtb_pyr_chain")


def content(kind, h, w, rng):
    if kind == "noise":
        return rng.integers(0, 256, (h, w), dtype=np.uint8)
    if kind == "sat":
        return (rng.random((h, w)) < 0.5).astype(np.uint8) * 255
    if kind == "grad":
        yy, xx = np.mgrid[0:h, 0:w]
        return ((xx * 37 + yy * 101 + rng.integers(0, 256)) % 256).astype(np.uint8)
    raise ValueError(kind)


def natural(name, h, w):
    b = datasets.base_images()[name]
    return cv2.resize(b, (w, h), interpolation=cv2.INTER_AREA)


def make_frames(rng, quick):
    fr = []
    lo, hi = (3, 21) if not quick else (3, 12)
    for h in range(lo, hi):                       # every size 3..20 x 3..20
        for w in range(lo, hi):
            k = ["noise", "sat", "grad"][(h * 7 + w) % 3]
            fr.append((f"{k}_{w}x{h}", content(k, h, w, rng)))
    fr.append(("noise_1280x16", content("noise", 16, 1280, rng)))
    fr.append(("noise_16x1024", content("noise", 1024, 16, rng)))
    fr.append(("noise_1279x15", content("noise", 15, 1279, rng)))
    fr.append(("sat_15x1023", content("sat", 1023, 15, rng)))
    fr.append(("china_640x480", natural("china", 480, 640)))
    fr.append(("flower_640x480", natural("flower", 480, 640)))
    if not quick:
        fr.append(("camera_639x479", natural("camera", 479, 639)))
        fr.append(("astronaut_1280x64", natural("astronaut", 64, 1280)))
    for nm, img in datasets.frames(12 if quick else 40, seed=11, max_h=240, max_w=320,
                                   tiny_frac=0.2):
        fr.append((nm, img))
    return fr


def make_jobs(frames, rng):
    """(frame index, gap, s1on, s1len, s2on, s2len, flags, abort_pins, abort_idle)"""
    jobs = []

    def rnd_job(fi, abort=0, idle=0):
        h, w = frames[fi][1].shape
        big = h * w > 100000
        gap = int(rng.choice([0, 0, 10, 50] if not big else [0, 10]))
        s1on = int(rng.choice([0, 2, 20, 200]))
        s2on = int(rng.choice([0, 2, 20, 200]))
        s1len = int(rng.choice([1, 4, 40, 200]))
        s2len = int(rng.choice([1, 4, 40, 200]))
        flags = 1 if rng.random() < 0.03 else 0
        return (fi, gap, s1on, s1len, s2on, s2len, flags, abort, idle)

    order = list(rng.permutation(len(frames)))
    for fi in order:
        h, w = frames[fi][1].shape
        if rng.random() < 0.08:          # aborted copy before the real one
            npins = (w + 16) * (h + 1)
            jobs.append(rnd_job(fi, int(rng.integers(1, npins)), int(rng.integers(0, 300))))
        jobs.append(rnd_job(fi))
    # explicit aborts: noise 40x30 aborted at chosen points, then a different full frame
    fa = [i for i, (n, _) in enumerate(frames) if n.startswith("noise_")][0]
    fb = [i for i, (n, _) in enumerate(frames) if n == "china_640x480"][0]
    fc = [i for i, (n, _) in enumerate(frames) if n.startswith("grad_")][3]
    h, w = frames[fa][1].shape
    wp, n = w + 16, (w + 16) * (h + 1)
    for ab in (1, w // 2, wp + 3, 2 * wp + w + 2, (h // 2) * wp + 5, h * wp - 1, h * wp + 2,
               n - 1):
        if 0 < ab < n:
            jobs.append(rnd_job(fa, ab, int(rng.integers(0, 50))))
            jobs.append(rnd_job(fc))
    # abort of a large frame mid-way, then a small one, then the large one again
    jobs += [rnd_job(fb, 200 * 656 + 100, 20), rnd_job(fc), rnd_job(fb)]
    return jobs


def run_variant(exe, frames, jobs, lag0, tag):
    binp = os.path.join(BUILD, f"jobs_{tag}.bin")
    outp = os.path.join(BUILD, f"out_{tag}.bin")
    seeds = np.random.default_rng(sum(map(ord, tag))).integers(1, 2**32, len(jobs))
    with open(binp, "wb") as f:
        f.write(b"PYR1" + struct.pack("<I", len(jobs)))
        for (fi, gap, s1on, s1len, s2on, s2len, flags, ab, idle), sd in zip(jobs, seeds):
            img = frames[fi][1]
            h, w = img.shape
            f.write(struct.pack("<HHBBBBBBIIH", w, h, gap, s1on, s1len, s2on, s2len, flags,
                                int(sd), ab, idle))
            f.write(np.ascontiguousarray(img, np.uint8).tobytes())
    ts = time.time()
    p = subprocess.run([exe, binp, outp, str(lag0), "+verilator+rand+reset+2",
                        "+verilator+seed+7"], capture_output=True, text=True)
    tsim = time.time() - ts
    return p, outp, tsim


def check(frames, jobs, outp, stats):
    data = open(outp, "rb").read()
    off = 0
    res = dict(frames=0, full_frames=0, aborted_frames=0, level1_pixels=0, level2_pixels=0,
               mismatches=0, mismatch_frames=0, golden_vs_cv2_mismatches=0)
    cache = {}
    for k, (fi, *_r, ab, _idle) in enumerate(jobs):
        got = []
        for _lev in (1, 2):
            n = struct.unpack_from("<I", data, off)[0]
            off += 4
            got.append(np.frombuffer(data, np.uint8, n, off))
            off += n
        name, img = frames[fi]
        if fi not in cache:
            e1 = cv2.pyrDown(img)
            e2 = cv2.pyrDown(e1)
            g1 = pg.pyr_down(img)
            g2 = pg.pyr_down(g1)
            if e1.shape != g1.shape or (e1 != g1).any() or e2.shape != g2.shape or (e2 != g2).any():
                res["golden_vs_cv2_mismatches"] += 1
            cache[fi] = (e1.ravel(), e2.ravel())
        exp = cache[fi]
        res["frames"] += 1
        res["aborted_frames" if ab else "full_frames"] += 1
        bad = False
        for lev in (0, 1):
            g, e = got[lev], exp[lev]
            if ab:
                if len(g) > len(e):
                    bad = True
                    res["mismatches"] += len(g) - len(e)
                    g = g[:len(e)]
                e = e[:len(g)]
            elif len(g) != len(e):
                bad = True
                res["mismatches"] += abs(len(e) - len(g))
                m = min(len(g), len(e))
                g, e = g[:m], e[:m]
            nm = int((g != e).sum())
            res["mismatches"] += nm
            bad |= nm > 0
            res["level1_pixels" if lev == 0 else "level2_pixels"] += len(g)
        if bad:
            res["mismatch_frames"] += 1
            if res["mismatch_frames"] <= 5:
                h, w = img.shape
                print(f"MISMATCH job {k} {name} {w}x{h} abort={ab}: got {len(got[0])}/{len(got[1])}"
                      f" pixels, exp {len(exp[0])}/{len(exp[1])}")
    assert off == len(data)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--negative", action="store_true",
                    help="also run AF_MARGIN=1, LAG=4 and expect an overflow assertion")
    args = ap.parse_args()
    os.makedirs(BUILD, exist_ok=True)
    os.makedirs(os.path.join(ROOT, "build", "reports"), exist_ok=True)

    rng = np.random.default_rng(20261204)
    frames = make_frames(rng, args.quick)
    jobs = make_jobs(frames, rng)
    # the last job must be a full frame (the harness checks the buses stay quiet after it)
    assert jobs[-1][7] == 0

    report = dict(variants={}, frames=0, level1_pixels=0, level2_pixels=0, mismatches=0,
                  struct_errors=0, distinct_sizes=len({f[1].shape for f in frames}))
    ok = True
    names = ["default", "stress"] + (["negative"] if args.negative else [])
    for name in names:
        prm = VARIANTS[name]
        t0 = time.time()
        exe = build(name, prm)
        print(f"[{name}] built in {time.time() - t0:.1f}s  {prm}")
        p, outp, tsim = run_variant(exe, frames, jobs, prm["LAG"], name)
        if name == "negative":
            fired = p.returncode != 0 and any(m in (p.stdout + p.stderr)
                                                    for m in ("FIFO overflow", "push while full"))
            print(f"[negative] AF_MARGIN 1, LAG 4: overflow assertion fired = {fired}")
            report["negative_overflow_detected"] = fired
            ok &= fired
            continue
        if p.returncode != 0:
            print(p.stdout[-3000:], p.stderr[-3000:])
        s = [ln for ln in p.stdout.splitlines() if ln.startswith("S ")]
        if not s:
            print(f"[{name}] harness failed (rc={p.returncode})")
            ok = False
            continue
        cyc, errs, p0, p1, p2, su1, su2 = map(int, s[-1].split()[1:])
        res = check(frames, jobs, outp, None)
        res.update(cycles=cyc, struct_errors=errs, pins_l0=p0, pins_l1=p1, pins_l2=p2,
                   stall_up1_cycles=su1, stall_up2_cycles=su2, sim_s=round(tsim, 1), **prm)
        print(f"[{name}] {json.dumps(res)}")
        report["variants"][name] = res
        report["frames"] += res["frames"]
        report["level1_pixels"] += res["level1_pixels"]
        report["level2_pixels"] += res["level2_pixels"]
        report["mismatches"] += res["mismatches"]
        report["struct_errors"] += errs
        ok &= (p.returncode == 0 and errs == 0 and res["mismatches"] == 0
               and res["golden_vs_cv2_mismatches"] == 0)
    report["pass"] = bool(ok)
    with open(os.path.join(ROOT, "build", "reports", "pyr_unit.json"), "w") as f:
        json.dump(report, f, indent=1)
    print(json.dumps({k: v for k, v in report.items() if k != "variants"}))
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
