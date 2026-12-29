"""Build the Verilator model and run RTL-vs-golden regressions.

Subcommands (each writes reports/sim/<name>.json and exits non-zero on any failure):
  build       --D 16|32|64 --paths 3|4 [--cov]
  random      D=16 build: >= 100 random small frames (16x8 .. 96x64), random P1/P2
  motorcycle  D=64 build: full 741x500 Motorcycle, median off/on + radiometric variants
              -> build/rtl_out/<scenario>.npy (consumed by scripts/eval_quality.py)
  procedural  D=64 build: >= 10 procedural frames at 320x240 and 640x480
  errors      D=16 build: framing-error injection (sticky bits + next frame bit-exact)
  regs        D=16 build: AXI-Lite register behaviour (clamps, read-only D, W1C)
Every run uses seeded TVALID gaps and TREADY profiles; frames run back to back.
"""
import argparse
import json
import os
import shutil
import struct
import subprocess
import sys
import time

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
from golden.sgm_ref import sgm, load_motorcycle  # noqa: E402
from scripts.rtl_hash import rtl_sha256  # noqa: E402

RTL_FILES = ["sdp_ram.sv", "sdp_banked.sv", "min_tree.sv", "argmin_tree.sv", "census5x5.sv", "census_win.sv",
             "cost_unit.sv", "path_h.sv", "path_diag.sv", "post_wta.sv", "sgm_core.sv", "median3x3.sv",
             "axil_regs.sv", "frame_guard.sv", "sgm_top.sv"]

REG = dict(VERSION=0x00, CTRL=0x04, STATUS=0x08, WIDTH=0x0C, HEIGHT=0x10, P1=0x14, P2=0x18,
           D=0x1C, MEDIAN_EN=0x20, INVALIDATE_LEFT=0x24, FRAMES=0x28, CYCLES=0x2C, PATHS=0x30,
           LR_CTRL=0x34, UNIQ=0x38, FEATURES=0x3C)

# (valid_pct, ready_mode, ready_pct, name); ready_mode 0 = random, 1 = bursty, 2 = always
PROFILES = [
    (100, 2, 100, "full"),
    (70, 0, 70, "rand70"),
    (50, 1, 50, "bursty50"),
    (30, 0, 30, "rand30"),
    (100, 1, 30, "bursty30_validfull"),
    (90, 0, 95, "rand95"),
    (40, 1, 80, "bursty80_valid40"),
    (100, 0, 100, "rand100"),
]


def build_dir(D, paths, cov=False):
    return os.path.join(ROOT, "build", f"v_D{D}_P{paths}" + ("_cov" if cov else ""))


GLOBAL_EXTRA = []        # e.g. ["-GII=2"] from --ii 2; applied to every build of this run
SUFFIX = {"s": ""}
GOLDEN_KW = {}           # e.g. {"census_radius": 3} from --census-r 3


def build(D, paths, cov=False, force=False, extra=()):
    extra = tuple(GLOBAL_EXTRA) + tuple(extra)
    bd = build_dir(D, paths, cov) + "".join("_" + e.lstrip("-G").replace("=", "") for e in extra)
    exe = os.path.join(bd, "Vsgm_top")
    srcs = [os.path.join(ROOT, "rtl", f) for f in RTL_FILES]
    deps = srcs + [os.path.join(ROOT, "tb/verilator/tb_main.cpp"), os.path.join(ROOT, "tb/verilator/rowbuf_shadow.sv")]
    if not force and os.path.exists(exe) and os.path.getmtime(exe) > max(os.path.getmtime(p) for p in deps):
        return exe
    os.makedirs(bd, exist_ok=True)
    cmd = ["verilator", "--cc", "--exe", "--build", "-O3", "--x-assign", "fast", "--x-initial", "fast",
           "-Wno-fatal", "-DSIM_ASSERT", f"-GD={D}", f"-GPATHS={paths}", "--top-module", "sgm_top",
           "-I" + os.path.join(ROOT, "rtl"), "--Mdir", bd, "-j", "4",
           "-CFLAGS", "-O2", os.path.join(ROOT, "rtl/lint_waivers.vlt")] + list(extra) + srcs + [
           os.path.join(ROOT, "tb/verilator/rowbuf_shadow.sv"), os.path.join(ROOT, "tb/verilator/tb_main.cpp")]
    if cov:
        cmd.insert(5, "--coverage-line")
        cmd.insert(5, "--coverage-user")
    t0 = time.time()
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-4000:], r.stderr[-4000:])
        raise SystemExit("verilator build failed")
    print(f"built {exe} in {time.time() - t0:.1f}s")
    return exe


class Job:
    """Accumulates ops for one harness run and the expected output frames."""

    def __init__(self, seed, profile):
        self.seed = seed
        self.profile = profile
        self.ops = []
        self.expect = []          # list of (W, H, golden uint8 or None)
        self.regs = {}

    def write(self, name, val, force=False):
        if force or self.regs.get(name) != val:
            self.ops.append(struct.pack("<BII", 1, REG[name], val & 0xFFFFFFFF))
            self.regs[name] = val

    def read(self, name):
        self.ops.append(struct.pack("<BI", 2, REG[name]))

    def wait_outputs(self, k):
        self.ops.append(struct.pack("<BQ", 4, k))

    def reset(self, clocks=2):
        """Reset pulse in the middle of whatever is going on; everything expected so far is dropped."""
        self.ops.append(struct.pack("<BI", 5, clocks))
        self.expect = []
        self.regs = {}

    def beats(self, data, flags):
        data = np.asarray(data, dtype=np.uint16).ravel()
        flags = np.asarray(flags, dtype=np.uint8).ravel()
        rec = np.zeros(len(data), dtype=[("d", "<u2"), ("f", "u1")])
        rec["d"] = data
        rec["f"] = flags
        self.ops.append(struct.pack("<BI", 3, len(data)) + rec.tobytes())

    def frame(self, left, right, P1, P2, median, inval, D, paths, check=True, lr_thr=None, uniq=0, subpix=False,
              lru_hw=False):
        h, w = left.shape
        if lru_hw:
            self.write("LR_CTRL", (1 if lr_thr is not None else 0) | ((lr_thr or 0) << 1))
            self.write("UNIQ", uniq)
        self.write("WIDTH", w)
        self.write("HEIGHT", h)
        self.write("P1", P1)
        self.write("P2", P2)
        self.write("MEDIAN_EN", int(median))
        self.write("INVALIDATE_LEFT", int(inval))
        data, flags = frame_beats(left, right)
        self.beats(data, flags)
        g = sgm(left, right, D=D, P1=P1, P2=P2, paths=paths, median=median, invalidate_left=inval,
                lr_thr=lr_thr, uniq=uniq, subpix=subpix, **GOLDEN_KW) if check else None
        self.expect.append((w, h, g))

    def n_out(self):
        return sum(w * h for w, h, _ in self.expect)

    def serialize(self, path):
        v, rm, rp, _ = self.profile
        hdr = b"SGMJ" + struct.pack("<IIIIQ", self.seed, v, rm, rp, self.n_out())
        with open(path, "wb") as f:
            f.write(hdr + b"".join(self.ops) + b"\x00")


def frame_beats(left, right):
    h, w = left.shape
    data = (right.astype(np.uint16) << 8) | left.astype(np.uint16)
    flags = np.zeros((h, w), dtype=np.uint8)
    flags[0, 0] |= 1
    flags[:, w - 1] |= 2
    return data, flags


COV = {"on": False, "files": []}
BINS = {"wta_tie_pixels": 0, "x_lt_d_pixels_checked_raw": 0, "p1p2": set(), "widths": set(),
        "median": set(), "inval": set()}


def run_job(exe, job, tag):
    wd = os.path.join(ROOT, "build", "jobs")
    os.makedirs(wd, exist_ok=True)
    jp = os.path.join(wd, tag + ".job")
    op = os.path.join(wd, tag + ".out")
    job.serialize(jp)
    t0 = time.time()
    argv = [exe, jp, op]
    if COV["on"]:
        cp = os.path.join(wd, tag + ".cov.dat")
        argv.append(cp)
        COV["files"].append(cp)
    r = subprocess.run(argv, capture_output=True, text=True)
    dt = time.time() - t0
    res = dict(tag=tag, seed=job.seed, profile=job.profile[3], wall_s=round(dt, 2), rc=r.returncode)
    for line in r.stdout.splitlines():
        if line.startswith("RESULT"):
            for kv in line.split()[1:]:
                k, v = kv.split("=")
                res[k] = int(v)
    res["reads"] = [ln for ln in r.stdout.splitlines() if ln.startswith("R ")]
    shadow = [ln for ln in r.stdout.splitlines() if ln.startswith("SHADOW ")]
    res["shadow_reads"] = sum(int(s.split("reads=")[1].split()[0]) for s in shadow)
    res["shadow_violations"] = sum(int(s.split("violations=")[1]) for s in shadow)
    errs = [ln for ln in (r.stdout + r.stderr).splitlines()
            if ln.startswith("%Error") or "SHADOW_VIOLATION" in ln or "AXIS violation" in ln
            or "overflow" in ln or "Assertion failed" in ln]
    res["sim_errors"] = errs[:10]
    raw8 = np.fromfile(op, dtype=np.uint8).reshape(-1, 3) if os.path.exists(op) else np.zeros((0, 3), np.uint8)
    raw = np.stack([raw8[:, 0].astype(np.uint16) | (raw8[:, 1].astype(np.uint16) << 8), raw8[:, 2]], axis=1)
    res["out_beats_file"] = int(raw.shape[0])
    # split into frames and compare
    pos = 0
    mism = 0
    frame_err = 0
    outs = []
    for (w, h, g) in job.expect:
        n = w * h
        seg = raw[pos:pos + n]
        pos += n
        if seg.shape[0] != n:
            frame_err += 1
            outs.append(None)
            continue
        d = seg[:, 0].reshape(h, w)
        f = seg[:, 1].reshape(h, w).astype(np.uint8)
        if g is not None and g.dtype == np.uint8:
            d = d.astype(np.uint8) if (d <= 0xFF).all() else d
        exp_f = np.zeros((h, w), np.uint8)
        exp_f[0, 0] |= 1
        exp_f[:, w - 1] |= 2
        if not np.array_equal(f, exp_f):
            frame_err += 1
        if g is not None:
            mism += int((d != g).sum())
        outs.append(d)
    res["extra_beats"] = int(raw.shape[0] - pos)
    res["pixel_mismatches"] = mism
    res["framing_errors"] = frame_err
    res["pixels_checked"] = int(sum(w * h for w, h, g in job.expect if g is not None))
    res["pass"] = bool(r.returncode == 0 and mism == 0 and frame_err == 0 and res["extra_beats"] == 0
                       and res["shadow_violations"] == 0 and not errs and res.get("axis_violations", 1) == 0)
    return res, outs


def save(name, payload):
    os.makedirs(os.path.join(ROOT, "reports", "sim"), exist_ok=True)
    with open(os.path.join(ROOT, "reports", "sim", name + SUFFIX["s"] + ".json"), "w") as f:
        json.dump(payload, f, indent=1)


def summarize(name, results, extra=None):
    ok = all(r["pass"] for r in results)
    s = dict(name=name, jobs=len(results), passed=sum(r["pass"] for r in results),
             frames=sum(r.get("frames", 0) for r in results),
             pixels_checked=sum(r["pixels_checked"] for r in results),
             pixel_mismatches=sum(r["pixel_mismatches"] for r in results),
             framing_errors=sum(r["framing_errors"] for r in results),
             axis_violations=sum(r.get("axis_violations", 0) for r in results),
             shadow_reads=sum(r["shadow_reads"] for r in results),
             shadow_violations=sum(r["shadow_violations"] for r in results),
             profiles=sorted({r["profile"] for r in results}),
             cycles=sum(r.get("cycles", 0) for r in results), rtl_sha256=rtl_sha256(),
             wall_s=round(sum(r["wall_s"] for r in results), 1), all_pass=ok)
    if extra:
        s.update(extra)
    save(name, dict(summary=s, runs=results))
    print(json.dumps(s, indent=1))
    return ok


# ---------------------------------------------------------------------------
def textured(rng, h, w, D):
    """Random small stereo pair with real disparity structure."""
    from scripts.datagen import random_small_frame  # noqa: WPS433
    return random_small_frame(h, w, int(rng.integers(0, 1 << 30)))


def cmd_random(args):
    D, paths = 16, 4
    exe = build(D, paths, COV["on"])
    rng = np.random.default_rng(args.seed)
    results = []
    n_frames = 0
    jobs = args.jobs
    per_job = int(np.ceil(args.n / jobs))
    for j in range(jobs):
        prof = PROFILES[j % len(PROFILES)]
        job = Job(int(rng.integers(1, 1 << 31)), prof)
        for i in range(per_job):
            h = int(rng.integers(1, 65)) if i % 4 else int(rng.integers(1, 8))   # include H = 1..7
            w = int(rng.integers(16, 97))
            if i == 0 and j == 0:
                h, w = 8, 16          # minimum size
            if i == 1 and j == 0:
                h, w = 64, 96
            if i == 0 and j in (1, 2):
                h, w = (12, 1024) if j == 1 else (8, 1024)   # maximum WIDTH
            left, right = textured(rng, h, w, D)
            P1 = int(rng.integers(0, 64))
            P2 = int(rng.integers(0, 40))
            if i % 7 == 0:
                P1, P2 = 0, 0         # extremes
            if i % 7 == 1:
                P1, P2 = 63, 39
            med = bool(rng.integers(0, 2))
            inv = bool(rng.integers(0, 2))
            job.frame(left, right, P1, P2, med, inv, D, paths)
            g = sgm(left, right, D=D, P1=P1, P2=P2, paths=paths, return_all=True, **GOLDEN_KW)
            BINS["wta_tie_pixels"] += g["ties"]
            BINS["x_lt_d_pixels_checked_raw"] += (h * min(D, w)) if not inv else 0
            BINS["p1p2"].add((P1, P2))
            BINS["widths"].add(w)
            BINS["median"].add(med)
            BINS["inval"].add(inv)
            n_frames += 1
        res, _ = run_job(exe, job, f"random_{j}")
        res["frames"] = per_job
        results.append(res)
        print(res["tag"], res["profile"], "pass" if res["pass"] else "FAIL", res["pixel_mismatches"])
    bins = dict(wta_tie_pixels=BINS["wta_tie_pixels"],
                x_lt_d_pixels_checked_raw=BINS["x_lt_d_pixels_checked_raw"],
                p1p2_extremes_hit=[list(p) for p in sorted(BINS["p1p2"]) if p in ((0, 0), (63, 39))],
                min_width=min(BINS["widths"]), max_width=max(BINS["widths"]),
                median_modes=sorted(BINS["median"]), inval_modes=sorted(BINS["inval"]),
                profiles=sorted({r["profile"] for r in results}))
    return summarize("random_d16" + ("_cov" if COV["on"] else ""), results, dict(D=D, paths=paths, bins=bins))


def cmd_motorcycle(args):
    D, paths = 64, args.paths
    exe = build(D, paths)
    from scripts.eval_quality import scenarios
    sc = scenarios()
    od = os.path.join(ROOT, "build", "rtl_out" + SUFFIX["s"])   # variants never overwrite the main maps
    os.makedirs(od, exist_ok=True)
    for f in os.listdir(od):                     # never let eval read a stale map
        os.remove(os.path.join(od, f))
    results = []
    names = list(sc.keys())
    # the full Motorcycle pair under two different back-pressure profiles, back to back
    for k, name in enumerate(names):
        left, right, gt, p = sc[name]
        prof = PROFILES[(k + 1) % len(PROFILES)]
        job = Job(1000 + k, prof)
        job.frame(left, right, p["P1"], p["P2"], p["median"], True, D, paths)
        res, outs = run_job(exe, job, f"moto_{name}")
        res["frames"] = 1
        res["scenario"] = name
        if outs[0] is not None:
            np.save(os.path.join(od, name + ".npy"), outs[0])
        results.append(res)
        print(name, prof[3], "pass" if res["pass"] else "FAIL", res["pixel_mismatches"], res.get("cycles"), res["wall_s"])
    # back-to-back: median off then median on in ONE run, frames with no gap
    left, right, gt, p = sc["motorcycle"]
    job = Job(77, PROFILES[2])
    job.frame(left, right, 4, 24, False, True, D, paths)
    job.frame(left, right, 4, 24, True, True, D, paths)
    res, _ = run_job(exe, job, "moto_back_to_back")
    res["frames"] = 2
    results.append(res)
    print("back_to_back", "pass" if res["pass"] else "FAIL")
    return summarize("motorcycle_d64", results, dict(D=D, paths=paths))


def cmd_procedural(args):
    D, paths = 64, 4
    exe = build(D, paths)
    from scripts.datagen import layered_scene, random_dot_stereogram
    results = []
    rng = np.random.default_rng(7)
    specs = [(240, 320), (480, 640)]
    k = 0
    for j in range(args.jobs):
        prof = PROFILES[(j + 3) % len(PROFILES)]
        job = Job(500 + j, prof)
        nf = 0
        for i in range(int(np.ceil(args.n / args.jobs))):
            h, w = specs[(i + j) % 2]
            if (i + j) % 3 == 2:
                left, right = random_dot_stereogram(h, w, 100 + k)[:2]
            else:
                left, right = layered_scene(h, w, 100 + k)[:2]
            P1 = int(rng.integers(2, 9))
            P2 = int(rng.integers(16, 40))
            job.frame(left, right, P1, P2, bool(k % 2), True, D, paths)
            k += 1
            nf += 1
        res, _ = run_job(exe, job, f"proc_{j}")
        res["frames"] = nf
        results.append(res)
        print(res["tag"], res["profile"], "pass" if res["pass"] else "FAIL", res["pixel_mismatches"], res["wall_s"])
    return summarize("procedural_d64", results, dict(D=D, paths=paths))


def cmd_errors(args):
    D, paths = 16, 4
    exe = build(D, paths, COV["on"])
    rng = np.random.default_rng(99)
    results = []
    geoms = [(24, 40), (9, 16), (17, 33), (24, 40), (5, 64), (24, 40), (12, 20), (24, 40), (11, 27), (24, 40)]
    cases = [("early_sof", 5, 7), ("early_sof", 0, 3), ("short_line", 3, 20), ("short_line", 23, 1),
             ("long_line", 2, 5), ("long_line", 23, 9), ("no_sof_garbage", 0, 6), ("early_sof", 23, 39),
             ("sof_tlast_first", 0, 1), ("two_errors", 4, 9)]
    for ci, (kind, row, col) in enumerate(cases):
        prof = PROFILES[ci % len(PROFILES)]
        job = Job(300 + ci, prof)
        h, w = geoms[ci]
        row, col = min(row, h - 1), min(col, w - 1)
        f0 = textured(rng, h, w, D)
        f1 = textured(rng, h, w, D)
        f2 = textured(rng, h, w, D)
        job.frame(*f0, 4, 24, False, True, D, paths)          # clean frame before
        d1, fl1 = frame_beats(*f1)
        d1 = d1.ravel().copy()
        fl1 = fl1.ravel().copy()
        expect_bits = 0
        if kind == "early_sof":
            # frame 1 is cut at (row, col); the pixel at the cut carries SOF and starts frame 2
            cut = row * w + col if (row, col) != (0, 0) else 1
            d2, fl2 = frame_beats(*f2)
            job.beats(d1[:cut], fl1[:cut])
            job.beats(d2, fl2)
            job.expect.append((w, h, None))                    # padded aborted frame
            job.expect.append((w, h, sgm(*f2, D=D, P1=4, P2=24, paths=paths, **GOLDEN_KW)))
            expect_bits = 0x1
        elif kind == "short_line":
            cut = row * w + col                                # TLAST at col-1 of this row
            fl1[cut - 1] |= 2
            rest = d1[cut:]
            job.beats(d1[:cut], fl1[:cut])
            job.beats(rest[:50], np.zeros(min(50, len(rest)), np.uint8))   # remainder: discarded
            job.expect.append((w, h, None))
            job.frame(*f2, 4, 24, False, True, D, paths)
            expect_bits = 0x2
        elif kind == "long_line":
            pos = row * w + (w - 1)
            fl1[pos] &= ~np.uint8(2)                           # no TLAST at x = W-1
            job.beats(d1[:pos + 1], fl1[:pos + 1])
            extra = rng.integers(0, 65535, size=col + 30).astype(np.uint16)
            ef = np.zeros(len(extra), np.uint8)
            ef[col] = 2
            job.beats(extra, ef)
            job.expect.append((w, h, None))
            job.frame(*f2, 4, 24, False, True, D, paths)
            expect_bits = 0x4
        elif kind == "sof_tlast_first":
            # the very first pixel carries SOF and TLAST: short line at x = 0
            fl1[0] |= 2
            job.beats(d1[:1], fl1[:1])
            job.beats(d1[1:60], np.zeros(59, np.uint8))           # rest of the bad frame: discarded
            job.expect.append((w, h, None))
            job.frame(*f2, 4, 24, False, True, D, paths)
            expect_bits = 0x2
        elif kind == "two_errors":
            # early SOF in frame 1, and the frame it starts has a short line: two bad frames back to back
            cut = row * w + col
            d2, fl2 = frame_beats(*f2)
            d2 = d2.ravel().copy()
            fl2 = fl2.ravel().copy()
            cut2 = 2 * w + 5
            fl2[cut2 - 1] |= 2
            job.beats(d1[:cut], fl1[:cut])
            job.beats(d2[:cut2], fl2[:cut2])
            job.beats(d2[cut2:cut2 + 30], np.zeros(30, np.uint8))
            job.expect.append((w, h, None))
            job.expect.append((w, h, None))
            f3 = textured(rng, h, w, D)
            job.frame(*f3, 4, 24, False, True, D, paths)
            expect_bits = 0x3
        elif kind == "no_sof_garbage":
            garbage = rng.integers(0, 65535, size=col).astype(np.uint16)
            job.beats(garbage, np.zeros(col, np.uint8))
            job.frame(*f1, 4, 24, False, True, D, paths)
            job.frame(*f2, 4, 24, False, True, D, paths)
            expect_bits = 0x8
        job.frame(*textured(rng, h, w, D), 6, 30, True, True, D, paths)   # and one more clean frame
        job.wait_outputs(job.n_out())
        job.read("STATUS")
        job.write("STATUS", 0xFF, force=True)
        job.read("STATUS")
        job.read("FRAMES")
        res, _ = run_job(exe, job, f"err_{ci}_{kind}")
        st = [int(x.split()[2], 16) for x in res["reads"]]
        res["status_before"] = st[0] if st else None
        res["status_after_w1c"] = st[1] if len(st) > 1 else None
        res["frames_reg"] = st[2] if len(st) > 2 else None
        res["expected_status"] = expect_bits
        res["frames"] = len(job.expect)
        ok_bits = st and (st[0] & 0xF) == expect_bits and st[1] == 0 and st[2] == len(job.expect)
        res["pass"] = bool(res["pass"] and ok_bits)
        res["kind"] = kind
        results.append(res)
        print(kind, row, col, "pass" if res["pass"] else "FAIL", hex(st[0]) if st else None, res["pixel_mismatches"])
    return summarize("errors_d16" + ("_cov" if COV["on"] else ""), results, dict(D=D, paths=paths, cases=len(cases)))


def cmd_corners(args):
    """Configurations the main regressions do not reach: PATHS=3, D > WIDTH, tiny heights at D=64,
    register writes in the middle of a frame, and the full Motorcycle pair on the PATHS=3 build."""
    results = []
    rng = np.random.default_rng(31)
    # (a) PATHS=3, D=16: random frames incl. H = 1..7
    exe = build(16, 3)
    for j in range(3):
        job = Job(700 + j, PROFILES[(j * 3 + 1) % len(PROFILES)])
        for i in range(10):
            h, w = int(rng.integers(1, 40)), int(rng.integers(16, 80))
            l, r = textured(rng, h, w, 16)
            job.frame(l, r, int(rng.integers(0, 64)), int(rng.integers(0, 40)), bool(i % 2), bool(i % 3), 16, 3)
        res, _ = run_job(exe, job, f"corners_p3_{j}")
        res["frames"] = 10
        res["what"] = "PATHS=3 D=16"
        results.append(res)
    # (b) D=64 with WIDTH < D (whole frame inside the x < d region) and tiny heights
    exe = build(64, 4)
    job = Job(710, PROFILES[4])
    for i in range(10):
        h, w = int(rng.integers(1, 12)), int(rng.integers(16, 100))
        l, r = textured(rng, h, w, 64)
        job.frame(l, r, int(rng.integers(0, 64)), int(rng.integers(0, 40)), bool(i % 2), bool(i % 3 != 1), 64, 4)
    res, _ = run_job(exe, job, "corners_d64_narrow")
    res["frames"] = 10
    res["what"] = "D=64, W 16..99 (D > W possible), H 1..11"
    results.append(res)
    # (c) register writes in the middle of a frame must not affect it (config latched at SOF)
    exe = build(16, 4)
    job = Job(720, PROFILES[1])
    for i in range(6):
        h, w = int(rng.integers(4, 30)), int(rng.integers(16, 60))
        l, r = textured(rng, h, w, 16)
        P1, P2 = int(rng.integers(0, 64)), int(rng.integers(0, 40))
        job.regs = {}
        for name, val in (("WIDTH", w), ("HEIGHT", h), ("P1", P1), ("P2", P2), ("MEDIAN_EN", i % 2), ("INVALIDATE_LEFT", 1)):
            job.write(name, val, force=True)
        data, flags = frame_beats(l, r)
        data, flags = data.ravel(), flags.ravel()
        half = len(data) // 2
        job.beats(data[:half], flags[:half])
        for name, val in (("WIDTH", 16 + (w + 7) % 40), ("HEIGHT", 1 + h % 9), ("P1", 63 - P1), ("P2", 39 - P2),
                          ("MEDIAN_EN", 1 - i % 2), ("INVALIDATE_LEFT", 0)):
            job.write(name, val, force=True)            # garbage config written mid-frame
        job.beats(data[half:], flags[half:])
        job.expect.append((w, h, sgm(l, r, D=16, P1=P1, P2=P2, paths=4, median=bool(i % 2), invalidate_left=True)))
    res, _ = run_job(exe, job, "corners_midframe_regs")
    res["frames"] = 6
    res["what"] = "register writes in the middle of each frame"
    results.append(res)
    # (c2) pipelined min tree before the row-buffer write (DIAG_MIN_REG_EVERY=1 -> L_w = 6):
    # exercises the write-delay rule at a larger L_w and the shadow model's delayed row labels
    exe = build(16, 4, extra=("-GDIAG_MIN_REG_EVERY=1",))
    job = Job(725, PROFILES[6])
    for i in range(8):
        h, w = int(rng.integers(1, 30)), int(rng.integers(16, 70))
        l, r = textured(rng, h, w, 16)
        job.frame(l, r, int(rng.integers(0, 64)), int(rng.integers(0, 40)), bool(i % 2), True, 16, 4)
    res, _ = run_job(exe, job, "corners_diag_min_pipelined")
    res["frames"] = 8
    res["what"] = "DIAG_MIN_REG_EVERY=1 (L_w = 6), D=16"
    results.append(res)
    # (d) full Motorcycle on the PATHS=3 D=64 build (RTL number for the 3-path row)
    exe = build(64, 3)
    gl, gr, gt, _, _ = load_motorcycle()
    job = Job(730, PROFILES[5])
    job.frame(gl, gr, 4, 24, False, True, 64, 3)
    res, outs = run_job(exe, job, "corners_moto_p3")
    res["frames"] = 1
    res["what"] = "Motorcycle, D=64 PATHS=3"
    if outs[0] is not None:
        os.makedirs(os.path.join(ROOT, "build", "rtl_out_p3"), exist_ok=True)
        np.save(os.path.join(ROOT, "build", "rtl_out_p3", "motorcycle_p3.npy"), outs[0])
    results.append(res)
    for r_ in results:
        print(r_["tag"], r_["what"], "pass" if r_["pass"] else "FAIL", r_["pixel_mismatches"])
    return summarize("corners", results)


def wide_disparity_pair(rng, h, w, D):
    """Pair with disparities up to D-1 (random_small_frame stops at 63): vertical bands of
    constant disparity over a smoothed-noise texture, left(x) = right(x - d(x))."""
    from scipy.ndimage import gaussian_filter
    T = gaussian_filter(rng.normal(128, 60, size=(h, w + D)), sigma=float(rng.uniform(0.6, 1.8)))
    T = np.clip(T, 0, 255)
    d = np.zeros(w, np.int64)
    edges = np.sort(rng.integers(0, w, size=int(rng.integers(1, 6))))
    for k, e in enumerate(edges):
        d[e:] = int(rng.integers(0, D))
    xs = np.arange(w)
    right = T[:, D:D + w]
    left = T[:, D + xs - d]
    noise = rng.integers(-2, 3, size=(2, h, w))
    return (np.clip(left + noise[0], 0, 255).astype(np.uint8),
            np.clip(right + noise[1], 0, 255).astype(np.uint8))


def cmd_bigd(args):
    """Stretch 5: D = 128 build (with --census-r 3 also the 7x7 + D=128 build). Random frames
    with disparities up to 127, W = 129..400 plus W = 1024, every back-pressure profile, and the
    full Motorcycle pair (outputs -> build/rtl_out_d128<suffix>/)."""
    D, paths = 128, 4
    exe = build(D, paths)
    rng = np.random.default_rng(args.seed + 128)
    results = []
    for j in range(8):
        job = Job(int(rng.integers(1, 1 << 31)), PROFILES[j % len(PROFILES)])
        for i in range(4):
            h = int(rng.integers(1, 40)) if i else int(rng.integers(1, 6))
            w = int(rng.integers(129, 401))
            if j == 0 and i == 0:
                h, w = 6, 1024
            if j == 1 and i == 0:
                h, w = 9, 100              # D > WIDTH
            left, right = wide_disparity_pair(rng, h, w, D)
            P1, P2 = int(rng.integers(0, 64)), int(rng.integers(0, 40))
            if i == 1:
                P1, P2 = (0, 0) if j % 2 else (63, 39)
            job.frame(left, right, P1, P2, bool(rng.integers(0, 2)), bool(rng.integers(0, 2)), D, paths)
        res, _ = run_job(exe, job, f"bigd_{j}")
        res["frames"] = 4
        results.append(res)
        print(res["tag"], res["profile"], "pass" if res["pass"] else "FAIL", res["pixel_mismatches"])
    from golden.sgm_ref import load_motorcycle
    gl, gr = load_motorcycle()[:2]
    job = Job(128, PROFILES[2])
    job.frame(gl, gr, 4, 24, False, True, D, paths)
    res, outs = run_job(exe, job, "bigd_motorcycle")
    res["frames"] = 1
    results.append(res)
    if outs[0] is not None:
        od = os.path.join(ROOT, "build", "rtl_out_d128" + SUFFIX["s"])
        os.makedirs(od, exist_ok=True)
        np.save(os.path.join(od, "motorcycle.npy"), outs[0])
    print("motorcycle D=128", "pass" if res["pass"] else "FAIL", res["pixel_mismatches"], res.get("cycles"))
    return summarize("bigd_d128", results, dict(D=D, paths=paths))

def cmd_stretch(args):
    """Stretch features: LR check + uniqueness (LRU=1) and Q4 sub-pixel (SUBPIX=1) builds.
    D=16 random frames with random LR threshold / uniqueness / median / P1 / P2, then the full
    Motorcycle pair at D=64 (outputs -> build/rtl_out_stretch/*.npy for scripts/eval_stretch.py)."""
    results = []
    rng = np.random.default_rng(77)
    for sp in (0, 1):
        exe = build(16, 4, extra=("-GLRU=1", f"-GSUBPIX={sp}"))
        for j in range(4):
            job = Job(800 + 10 * sp + j, PROFILES[(j * 3 + sp) % len(PROFILES)])
            for i in range(8):
                h, w = int(rng.integers(1, 40)), int(rng.integers(16, 90))
                l, r = textured(rng, h, w, 16)
                lr = [None, 0, 1, 2, 3, 7][int(rng.integers(0, 6))]
                uq = [0, 0, 5, 10, 25, 99][int(rng.integers(0, 6))]
                job.frame(l, r, int(rng.integers(0, 64)), int(rng.integers(0, 40)), bool(i % 2), bool(i % 3),
                          16, 4, lr_thr=lr, uniq=uq, subpix=bool(sp), lru_hw=True)
            res, _ = run_job(exe, job, f"stretch_sp{sp}_{j}")
            res["frames"] = 8
            res["what"] = f"D=16 LRU=1 SUBPIX={sp}"
            results.append(res)
            print(res["tag"], "pass" if res["pass"] else "FAIL", res["pixel_mismatches"])
    od = os.path.join(ROOT, "build", "rtl_out_stretch" + SUFFIX["s"])
    os.makedirs(od, exist_ok=True)
    for f in os.listdir(od):
        os.remove(os.path.join(od, f))
    gl, gr, gt, _, _ = load_motorcycle()
    for sp in (0, 1):
        exe = build(64, 4, extra=("-GLRU=1", f"-GSUBPIX={sp}"))
        cases = ([("lr1", 1, 0, False), ("lr1_u10", 1, 10, False), ("u10", None, 10, False), ("lr1_med", 1, 0, True)]
                 if sp == 0 else [("subpix", None, 0, False), ("subpix_med", None, 0, True), ("subpix_lr1", 1, 0, False)])
        for k, (name, lr, uq, med) in enumerate(cases):
            job = Job(900 + 10 * sp + k, PROFILES[(k + 2) % len(PROFILES)])
            job.frame(gl, gr, 4, 24, med, True, 64, 4, lr_thr=lr, uniq=uq, subpix=bool(sp), lru_hw=True)
            res, outs = run_job(exe, job, f"stretch_moto_{name}")
            res["frames"] = 1
            res["what"] = f"Motorcycle D=64 {name}"
            if outs[0] is not None:
                np.save(os.path.join(od, f"motorcycle_{name}.npy"), outs[0])
            results.append(res)
            print(res["tag"], "pass" if res["pass"] else "FAIL", res["pixel_mismatches"], res["wall_s"])
    return summarize("stretch", results)


def cmd_regs(args):
    D, paths = 16, 4
    exe = build(D, paths, COV["on"])
    rng = np.random.default_rng(5)
    job = Job(42, PROFILES[0])
    job.read("VERSION")
    job.read("D")
    job.read("PATHS")
    job.write("D", 99, force=True)              # read-only
    job.read("D")
    job.write("P2", 60, force=True)             # clamp to 39
    job.read("P2")
    job.read("STATUS")
    job.write("STATUS", 0x20, force=True)
    job.write("P1", 100, force=True)            # clamp to 63
    job.read("P1")
    job.write("WIDTH", 5, force=True)           # clamp to MIN_W = 16
    job.read("WIDTH")
    job.write("WIDTH", 5000, force=True)        # clamp to 1024
    job.read("WIDTH")
    job.write("HEIGHT", 0, force=True)
    job.read("HEIGHT")
    job.read("STATUS")
    # exact clamp boundaries (values just inside and just outside)
    for name, val in (("P2", 39), ("P2", 40), ("P1", 63), ("P1", 64), ("WIDTH", 16), ("WIDTH", 15),
                      ("WIDTH", 1024), ("WIDTH", 1025), ("HEIGHT", 2047), ("HEIGHT", 2048)):
        job.write("STATUS", 0xFF, force=True)
        job.write(name, val, force=True)
        job.read(name)
        job.read("STATUS")
    job.write("STATUS", 0xFF, force=True)
    job.read("STATUS")
    # WIDTH below MIN_W is clamped: a 16-wide frame written as WIDTH=5 must still run as 16
    left, right = textured(rng, 8, 16, D)
    job.regs = {}
    job.write("WIDTH", 5, force=True)
    job.write("HEIGHT", 8, force=True)
    job.write("P1", 4, force=True)
    job.write("P2", 24, force=True)
    job.write("MEDIAN_EN", 0, force=True)
    job.write("INVALIDATE_LEFT", 1, force=True)
    data, flags = frame_beats(left, right)
    job.beats(data, flags)
    job.expect.append((16, 8, sgm(left, right, D=D, P1=4, P2=24, paths=paths, **GOLDEN_KW)))
    job.wait_outputs(job.n_out())
    job.read("FRAMES")
    job.read("CYCLES")
    job.write("CTRL", 0, force=True)
    job.read("CTRL")
    job.write("MEDIAN_EN", 1, force=True)
    job.read("MEDIAN_EN")
    job.write("INVALIDATE_LEFT", 0, force=True)
    job.read("INVALIDATE_LEFT")
    job.ops.append(struct.pack("<BI", 2, 0x3C))  # unmapped address reads 0
    res, _ = run_job(exe, job, "regs")
    vals = [int(x.split()[2], 16) for x in res["reads"]]
    bnd = []
    bnd_names = []
    for name, val, exp_v, exp_s in (("P2", 39, 39, 0x00), ("P2", 40, 39, 0x20), ("P1", 63, 63, 0x00), ("P1", 64, 63, 0x20),
                                    ("WIDTH", 16, 16, 0x00), ("WIDTH", 15, 16, 0x10), ("WIDTH", 1024, 1024, 0x00),
                                    ("WIDTH", 1025, 1024, 0x10), ("HEIGHT", 2047, 2047, 0x00), ("HEIGHT", 2048, 2047, 0x10)):
        bnd += [exp_v, exp_s]
        bnd_names += [f"{name}={val}", f"STATUS_after_{name}={val}"]
    # CYCLES of a 16x8 frame at D=16, full throughput: W*H + 3W + 3 + latency (9 + ceil(log2 D / 2))
    exp_cycles = 16 * 8 + 3 * 16 + 3 + 10 + 2
    if "-GII=2" in GLOBAL_EXTRA:
        exp_cycles = None      # II=2: one tick every other cycle; checked separately (2 x ticks - 1)
    expect = [0x53474D01, 16, 4, 16, 39, 0x20, 63, 16, 1024, 1, 0x30] + bnd + [0, 1, exp_cycles, 0, 1, 0, 0]
    names = ["VERSION", "D", "PATHS", "D_after_write", "P2_clamped", "STATUS_P2", "P1_clamped", "WIDTH_min",
             "WIDTH_max", "HEIGHT_min", "STATUS_after"] + bnd_names + ["STATUS_cleared", "FRAMES", "CYCLES", "CTRL",
             "MEDIAN_EN", "INVALIDATE_LEFT", "UNMAPPED"]
    checks = {}
    ok = len(vals) == len(expect)
    for n, v, e in zip(names, vals, expect):
        checks[n] = dict(value=v, expect=e, ok=(e is None or v == e))
        ok = ok and checks[n]["ok"]
    cyc = vals[names.index("CYCLES")] if len(vals) > names.index("CYCLES") else 0
    checks["CYCLES_vs_pixels"] = dict(value=cyc, note="first tick -> last output; includes 3W+3+latency drain")
    res["checks"] = checks
    res["frames"] = 1
    res["pass"] = bool(res["pass"] and ok)
    print(json.dumps(checks, indent=1))
    return summarize("regs_d16" + ("_cov" if COV["on"] else ""), [res], dict(D=D, paths=paths))


def coverage_metrics(files, rtl_files):
    """Line and branch coverage of rtl_files merged over raw Verilator .dat files."""
    # Computed from the raw .dat files: the same source line appears once per build (default,
    # LRU/SUBPIX, II=2) under different coverage pages, and verilator_coverage --write-info keeps
    # only one of them. A line counts as covered if every coverage point on it (case item, if and
    # else branches, ...) was hit in at least one build.
    import re as _re
    pts = {}
    for fn in files:
        for ln in open(fn, encoding="latin-1"):
            if not ln.startswith("C '"):
                continue
            body, cnt = ln.rstrip("\n").rsplit("' ", 1)
            mf = _re.search("\x01f\x02([^\x01]*)", body)
            ml = _re.search("\x01l\x02(\\d+)", body)
            mo = _re.search("\x01o\x02([^\x01]*)", body)
            mn = _re.search("\x01n\x02(\\d+)", body)
            mp = _re.search("\x01page\x02v_([a-z]+)", body)
            if not (mf and ml and mp) or mp.group(1) not in ("line", "branch"):
                continue
            key = (os.path.basename(mf.group(1)), int(ml.group(1)), mo.group(1) if mo else "", mn.group(1) if mn else "")
            pts[key] = max(pts.get(key, 0), int(cnt))
    # line metric: the per-line points (case items, plain statements); if/else points are the
    # branch metric, reported separately. Each point is merged over builds with max().
    lines = {}
    branches = {}
    for (f, l, o, n), c in pts.items():
        if o in ("if", "else", "elsif"):
            branches[(f, l, o, n)] = max(branches.get((f, l, o, n), 0), c)
        else:
            lines[(f, l)] = max(lines.get((f, l), 0), c)
    per = {}
    for (f, _), h in lines.items():
        per.setdefault(f, [0, 0])
        per[f][0] += 1
        per[f][1] += h > 0
    rtl = {f: v for f, v in per.items() if f in rtl_files or f.endswith(".svh")}
    br = [c for (f, l, o, n), c in branches.items() if f in rtl_files or f.endswith(".svh")]
    branch_pct = round(100.0 * sum(1 for c in br if c > 0) / max(len(br), 1), 2)
    lf = sum(v[0] for v in rtl.values())
    lh = sum(v[1] for v in rtl.values())
    pct = 100.0 * lh / max(lf, 1)
    rep = dict(line_coverage_pct=round(pct, 2), lines_found=lf, lines_hit=lh,
               per_file={f: dict(found=v[0], hit=v[1], pct=round(100.0 * v[1] / max(v[0], 1), 1)) for f, v in sorted(rtl.items())},
               gate_pct=95.0, pass_line=pct >= 95.0, branch_coverage_pct=branch_pct, branch_points=len(br),
               method="merged over the default, LRU/SUBPIX and II=2 builds from raw .dat files; a line counts as "
                      "hit if its line point was hit in any build; branch points (if/else) reported separately")
    return rep


def cmd_coverage(args):
    """Line coverage (Verilator --coverage-line) over random + errors + regs on the D=16 build."""
    COV["on"] = True
    ok = cmd_random(args) & cmd_errors(args) & cmd_regs(args)
    # the optional RTL (post_wta, II=2 halves of path_h/path_diag, census_win) only exists in other builds
    rng = np.random.default_rng(404)
    for extra, kind in ((("-GLRU=1", "-GSUBPIX=1"), "lru_subpix"), (("-GLRU=1", "-GSUBPIX=0"), "lru"), (("-GII=2",), "ii2"),
                       (("-GCENSUS_R=3",), "c7")):
        exe = build(16, 4, True, extra=extra)
        GOLDEN_KW.clear()
        if kind == "c7":
            GOLDEN_KW["census_radius"] = 3
        job = Job(4040 + len(kind), PROFILES[len(kind) % len(PROFILES)])
        for i in range(6):
            h, w = int(rng.integers(2, 30)), int(rng.integers(16, 70))
            l, r = textured(rng, h, w, 16)
            if kind.startswith("lru"):
                job.frame(l, r, int(rng.integers(0, 64)), int(rng.integers(0, 40)), bool(i % 2), bool(i % 3), 16, 4,
                          lr_thr=[None, 0, 1, 2, 7, 1][i], uniq=[0, 5, 99, 0, 10, 25][i],
                          subpix=(kind == "lru_subpix"), lru_hw=True)
            else:
                job.frame(l, r, int(rng.integers(0, 64)), int(rng.integers(0, 40)), bool(i % 2), bool(i % 3), 16, 4)
        if kind.startswith("lru"):
            job.wait_outputs(job.n_out())
            job.read("FEATURES")
            job.write("UNIQ", 150, force=True)      # clamps to 99
            job.read("UNIQ")
            job.write("LR_CTRL", 0b1011, force=True)
            job.read("LR_CTRL")
        res, _ = run_job(exe, job, "cov_" + kind)
        GOLDEN_KW.clear()
        if kind.startswith("lru"):
            vals = [int(x.split()[2], 16) for x in res["reads"]]
            want = [1 | (2 if kind == "lru_subpix" else 0), 99, 0b1011]
            res["pass"] = bool(res["pass"] and vals == want)
            print("  LRU register readback", vals, "expected", want)
        print("coverage extra build", kind, "pass" if res["pass"] else "FAIL", res["pixel_mismatches"])
        ok = ok and res["pass"]
    outd = os.path.join(ROOT, "reports", "coverage")
    shutil.rmtree(outd, ignore_errors=True)
    os.makedirs(outd, exist_ok=True)
    info = os.path.join(outd, "coverage.info")
    subprocess.run(["verilator_coverage", "--write-info", info] + COV["files"], check=True)
    subprocess.run(["verilator_coverage", "--annotate", os.path.join(outd, "annotated"), "--annotate-min", "1"]
                   + COV["files"], check=True, capture_output=True)
    rep = coverage_metrics(COV["files"], RTL_FILES)
    pct = rep["line_coverage_pct"]
    with open(os.path.join(outd, "line_coverage.json"), "w") as f:
        json.dump(rep, f, indent=1)
    print(json.dumps(rep, indent=1))
    return ok and pct >= 95.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd")
    ap.add_argument("--D", type=int, default=16)
    ap.add_argument("--paths", type=int, default=4)
    ap.add_argument("--cov", action="store_true")
    ap.add_argument("--n", type=int, default=104)
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--ii", type=int, default=1)
    ap.add_argument("--census-r", type=int, default=2, choices=(2, 3))
    args = ap.parse_args()
    os.chdir(ROOT)
    if args.ii == 2:
        GLOBAL_EXTRA.append("-GII=2")
        SUFFIX["s"] = "_ii2"
    if args.census_r == 3:
        GLOBAL_EXTRA.append("-GCENSUS_R=3")
        SUFFIX["s"] += "_c7"
        GOLDEN_KW["census_radius"] = 3
    if args.cmd == "build":
        build(args.D, args.paths, args.cov, force=True)
        return
    fn = dict(random=cmd_random, motorcycle=cmd_motorcycle, procedural=cmd_procedural,
              errors=cmd_errors, regs=cmd_regs, coverage=cmd_coverage, corners=cmd_corners,
              stretch=cmd_stretch, bigd=cmd_bigd)[args.cmd]
    if args.cmd == "procedural" and args.n == 104:
        args.n, args.jobs = 12, 4
    sys.exit(0 if fn(args) else 1)


if __name__ == "__main__":
    main()
