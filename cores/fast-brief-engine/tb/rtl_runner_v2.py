"""Python front end of the v2 Verilator system harness (tb/sys_v2/harness_v2.cpp, top fbe_top_v2).

Public API:

    run_frames_v2(jobs, seed=1, in_stall=0.0, out_stall=0.0, nlev=3, coverage=False, ...)
        -> list[dict]   one result per job: {beats, tlast_idx, regs}
    parse_beats_v2(beats) -> {level: {level, kps (N,3) x,y,score, bins (N,), valid (N,),
                                      words (N,4) uint64, footer int|None}}
    footer_fields_v2(f)   -> {tag, level, drop_fifo, drop_maxkp, emitted}

Job dict keys: as tb/rtl_runner.py (img, t, nms, max_kp, limit, inject, ...); desc_en is ignored
by the v2 hardware (CTRL[1] reads 1).  Each non-reset job produces exactly one TLAST (on the last
level's footer); the job's beats are everything up to and including it.  regs per job: ERR,
ERR_P, ERR_C, FRAME_CNT, KP_DETECTED, KP_EMITTED, DROP_MAXKP, DROP_FIFO, DROP_TOTAL (sums over
levels), L<l>_DETECTED / _EMITTED / _DROP_MAXKP / _DROP_FIFO, CYCLE.
"""
import fcntl
import os
import subprocess
import tempfile
import time

import numpy as np

import rtl_runner as rr

ROOT = rr.ROOT
RTL = rr.RTL
BUILD = rr.BUILD
HARNESS = os.path.join(ROOT, "tb", "sys_v2", "harness_v2.cpp")
RESET_INJ = rr.RESET_INJ
INJECT_ERR = rr.INJECT_ERR


def build(nlev=3, coverage=False, max_w=1280, quiet=True, toggle=False):
    name = f"vsys2_l{nlev}_w{max_w}" + ("_cov" if coverage else "") + \
        ("t" if coverage and toggle else "") + rr._RTL_TAG
    mdir = os.path.join(BUILD, name)
    exe = os.path.join(mdir, "Vsys2")
    srcs = rr.rtl_sources()
    os.makedirs(BUILD, exist_ok=True)
    lock = open(os.path.join(BUILD, f".{name}.lock"), "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    try:
        deps = srcs + [HARNESS] + [os.path.join(RTL, f) for f in os.listdir(RTL)
                                   if f.endswith(".svh")]
        if os.path.exists(exe) and os.path.getmtime(exe) > max(os.path.getmtime(f) for f in deps):
            return exe
        cmd = ["verilator", "--cc", "--exe", "--build", "-j", "4", "--top-module", "fbe_top_v2",
               "--x-assign", "unique", "--x-initial", "unique", "--assert",
               "-Wno-fatal", "-Wno-lint", "-Wno-style", "-Wno-UNOPTFLAT",
               f"-GNLEV={nlev}", f"-GMAX_W={max_w}",
               "-I" + RTL, "--Mdir", mdir, "-o", "Vsys2",
               "-CFLAGS", "-O2", "-CFLAGS", "-std=c++17"]
        if coverage:
            cmd += ["--coverage-line", "--coverage-user"]
            if toggle:
                cmd += ["--coverage-toggle"]
        else:
            cmd += ["-O3"]
        cmd += srcs + [HARNESS]
        t0 = time.time()
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError("verilator build failed:\n" + r.stdout[-5000:] + r.stderr[-5000:])
        if not quiet:
            print(f"[rtl_runner_v2] built {exe} in {time.time() - t0:.0f}s", flush=True)
        return exe
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def run_frames_v2(jobs, seed=1, in_stall=0.0, out_stall=0.0, nlev=3, coverage=False,
                  levels=None, axil_skew=None, max_w=1280, workdir=None, keep=False,
                  timeout=None, toggle=False):
    """Run jobs through the fbe_top_v2 model; one result dict per job.
    `levels` is an alias of `nlev` (used by scripts/features_v2.py)."""
    if levels is not None:
        nlev = int(levels)
    exe = build(nlev=nlev, coverage=coverage, max_w=max_w, toggle=toggle)
    if axil_skew is None:
        axil_skew = (seed % 2 == 0)
    os.makedirs(os.path.join(BUILD, "runs"), exist_ok=True)
    wd = workdir or tempfile.mkdtemp(prefix="run2_", dir=os.path.join(BUILD, "runs"))
    os.makedirs(wd, exist_ok=True)
    jp = os.path.join(wd, "jobs.bin")
    with open(jp, "wb") as f:
        f.write(rr.encode_jobs(jobs, seed))
    cmd = [exe, jp, wd, "--seed", str(seed), "--in-stall", str(in_stall),
           "--out-stall", str(out_stall), f"+verilator+seed+{seed & 0x7FFFFFFF or 1}",
           "+verilator+rand+reset+2"]
    if axil_skew:
        cmd.append("--axil-skew")
    r = subprocess.run(cmd, cwd=wd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"harness failed (rc={r.returncode}, dir={wd}):\n"
                           + r.stdout[-3000:] + r.stderr[-3000:])
    beats = np.fromfile(os.path.join(wd, "beats.u64"), dtype="<u8")
    tl = np.fromfile(os.path.join(wd, "tlast.u8"), dtype=np.uint8)
    regs, init = {}, {}
    with open(os.path.join(wd, "regs.txt")) as f:
        for line in f:
            k, name, v = line.split()
            if k == "stat":
                continue
            if k == "init":
                init[name] = int(v)
            else:
                regs.setdefault(int(k), {})[name] = int(v)
    stats = {}
    with open(os.path.join(wd, "stats.txt")) as f:
        for line in f:
            a, b = line.split()
            stats[a] = int(b)
    ends = list(np.nonzero(tl)[0])
    n_reset = sum(1 for j in jobs if j.get("inject") in RESET_INJ)
    if len(ends) != len(jobs) - n_reset:
        raise RuntimeError(f"expected {len(jobs) - n_reset} TLASTs, got {len(ends)} (dir={wd})")
    res = []
    s = 0
    for i, job in enumerate(jobs):
        rg = regs.get(i, {})
        if job.get("inject") in RESET_INJ:
            e = rg["RESET_OUTBEATS"] - 1
        else:
            e = ends.pop(0)
        b = [int(x) for x in beats[s:e + 1]]
        t = [int(j) for j in np.nonzero(tl[s:e + 1])[0]]
        res.append({"beats": b, "tlast_idx": t, "regs": rg})
        s = e + 1
    if res:
        res[0]["init_regs"] = init
        res[0]["stats"] = stats
    if coverage:
        res[0]["coverage_dat"] = os.path.join(wd, "coverage.dat")
    elif not keep and workdir is None:
        for fn in os.listdir(wd):
            os.unlink(os.path.join(wd, fn))
        os.rmdir(wd)
    return res


def parse_beats_v2(beats, strict=True):
    """Split one frame's v2 beats into per-level records.  Returns {level: dict}; every level that
    has records or a footer appears.  Raises on malformed streams when strict."""
    lv = {}
    i, n = 0, len(beats)
    order = []
    while i < n:
        b = int(beats[i])
        tag = b >> 60
        if tag == 0x2:
            if i + 5 > n:
                raise ValueError("truncated record")
            L = (b >> 57) & 3
            d = lv.setdefault(L, {"kps": [], "bins": [], "valid": [], "words": [], "footer": None})
            if strict and d["footer"] is not None:
                raise ValueError(f"record of level {L} after its footer (beat {i})")
            d["kps"].append((b & 0x7FF, (b >> 11) & 0x7FF, (b >> 22) & 0xFF))
            d["bins"].append((b >> 52) & 0x1F)
            d["valid"].append(bool((b >> 59) & 1))
            d["words"].append([int(w) for w in beats[i + 1:i + 5]])
            if strict and ((b >> 30) & ((1 << 22) - 1)):
                raise ValueError(f"nonzero reserved header bits at beat {i}")
            i += 5
        elif tag in (0xF, 0xE):
            L = (b >> 58) & 3
            d = lv.setdefault(L, {"kps": [], "bins": [], "valid": [], "words": [], "footer": None})
            if strict and d["footer"] is not None:
                raise ValueError(f"second footer for level {L}")
            d["footer"] = b
            order.append(L)
            i += 1
        else:
            raise ValueError(f"unexpected beat tag {tag:#x} at {i}")
    out = {}
    for L, d in sorted(lv.items()):
        out[L] = {"level": L,
                  "kps": np.asarray(d["kps"], np.int64).reshape(-1, 3),
                  "bins": np.asarray(d["bins"], np.int64).reshape(-1),
                  "valid": np.asarray(d["valid"], bool).reshape(-1),
                  "words": np.asarray(d["words"], np.uint64).reshape(-1, 4),
                  "footer": d["footer"]}
    if strict and order != sorted(order):
        raise ValueError(f"footers not in level order: {order}")
    return out


def footer_fields_v2(f):
    return {"tag": f >> 60, "level": (f >> 58) & 3, "drop_fifo": (f >> 40) & 0x3FFFF,
            "drop_maxkp": (f >> 20) & 0xFFFFF, "emitted": f & 0xFFFFF}
