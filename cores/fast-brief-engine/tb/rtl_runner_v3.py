"""Python front end of the v3 Verilator system harness (tb/sys_v3/harness_v3.cpp, top fbe_top_v3).

Public API:

    run_frames_v3(jobs, seed=1, in_stall=0.0, out_stall=0.0, nlev=2, lanes=4, ...)
        -> list[dict]   one result per job: {beats, tlast_idx, regs}
    split_v3(beats, nlev) -> (v2_beats, matcher_beats)   (see model/fbe_golden_v3.py)

Job dict keys: as tb/rtl_runner.py (img, t, nms, max_kp, limit, inject, sync, ...) plus the matcher
configuration written to the v3 registers before the job's frame (captured at its SOF):
    mode (0 match, 1 knn2, 2 crossCheck; default 0), ratio_en (default 0), num / den (default 4 / 5),
    restart (default 0: write MCTRL.RESTART = 1), abort_flush (default 0).
Each non-reset job produces exactly one TLAST (on the matcher footer). regs per job: as
rtl_runner_v2 plus MCTRL, RATIO, MFTR_LO, MFTR_HI, MFRAMES, MSTAT.
"""
import fcntl
import os
import struct
import subprocess
import tempfile
import time

import numpy as np

import rtl_runner as rr

ROOT = rr.ROOT
RTL = rr.RTL
BUILD = rr.BUILD
HARNESS = os.path.join(ROOT, "tb", "sys_v3", "harness_v3.cpp")
RESET_INJ = rr.RESET_INJ
V3REG = {"V3_ID": 0x80, "MCTRL": 0x84, "RATIO": 0x88, "MINFO": 0x8C, "MFTR_LO": 0x90,
         "MFTR_HI": 0x94, "MFRAMES": 0x98, "MSTAT": 0x9C}
ID_V3 = 0x46424533


def build(nlev=2, lanes=4, coverage=False, max_w=1280, quiet=True):
    name = f"vsys3_l{nlev}_p{lanes}_w{max_w}" + ("_cov" if coverage else "") + rr._RTL_TAG
    mdir = os.path.join(BUILD, name)
    exe = os.path.join(mdir, "Vsys3")
    srcs = rr.rtl_sources()
    os.makedirs(BUILD, exist_ok=True)
    lock = open(os.path.join(BUILD, f".{name}.lock"), "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    try:
        deps = srcs + [HARNESS] + [os.path.join(RTL, f) for f in os.listdir(RTL)
                                   if f.endswith(".svh")]
        if os.path.exists(exe) and os.path.getmtime(exe) > max(os.path.getmtime(f) for f in deps):
            return exe
        cmd = ["verilator", "--cc", "--exe", "--build", "-j", "4", "--top-module", "fbe_top_v3",
               "--x-assign", "unique", "--x-initial", "unique", "--assert",
               "-Wno-fatal", "-Wno-lint", "-Wno-style", "-Wno-UNOPTFLAT",
               f"-GNLEV={nlev}", f"-GLANES={lanes}", f"-GMAX_W={max_w}",
               "-I" + RTL, "--Mdir", mdir, "-o", "Vsys3",
               "-CFLAGS", "-O2", "-CFLAGS", "-std=c++17"]
        if coverage:
            cmd += ["--coverage-line", "--coverage-user"]
        else:
            cmd += ["-O3"]
        cmd += srcs + [HARNESS]
        t0 = time.time()
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError("verilator build failed:\n" + r.stdout[-5000:] + r.stderr[-5000:])
        if not quiet:
            print(f"[rtl_runner_v3] built {exe} in {time.time() - t0:.0f}s", flush=True)
        return exe
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def job_writes_v3(job):
    mctrl = ((int(job.get("mode", 0)) & 3) | (int(bool(job.get("ratio_en", 0))) << 2)
             | (int(bool(job.get("restart", 0))) << 3) | (int(bool(job.get("abort_flush", 0))) << 4))
    ratio = (int(job.get("num", 4)) & 0xFF) | ((int(job.get("den", 5)) & 0xFF) << 8)
    return rr.job_writes(job) + [(V3REG["MCTRL"], mctrl), (V3REG["RATIO"], ratio)]


def encode_jobs_v3(jobs, seed=1):
    """rtl_runner.encode_jobs with the v3 register writes appended to every job."""
    rng = np.random.default_rng(seed + 7919)
    out = [b"FBJ1", struct.pack("<I", len(jobs))]
    for i, job in enumerate(jobs):
        inj = job.get("inject")
        sync = bool(job.get("sync", False)) or inj in rr._SYNC_INJ or bool(job.get("garbage_n"))
        if i > 0 and jobs[i - 1].get("inject") == "sof_early":
            sync = False
        if inj == "sof_early" and i == len(jobs) - 1:
            raise ValueError("'sof_early' job must be followed by another job")
        wr = job_writes_v3(job)
        d, k = rr.job_beats(job, rng)
        if inj in RESET_INJ:
            H, W = job["img"].shape
            mode, beat = 1, len(d)
            if inj == "reset_mid_row":
                beat = int(job.get("reset_beat", (H // 2) * W + W // 2))
            elif inj == "reset_drain":
                mode = 2
            out.append(struct.pack("<IIIII", 3, mode, beat, int(job.get("reset_delay", 0)),
                                   int(job.get("reset_len", 3))))
            out.append(struct.pack("<I", len(wr)))
        else:
            out.append(struct.pack("<II", 1 if sync else 0, len(wr)))
        for a, v in wr:
            out.append(struct.pack("<II", a, v & 0xFFFFFFFF))
        out.append(struct.pack("<I", len(d)))
        out.append(np.asarray(d, np.uint8).tobytes())
        out.append(np.asarray(k, np.uint8).tobytes())
    return b"".join(out)


def run_frames_v3(jobs, seed=1, in_stall=0.0, out_stall=0.0, nlev=2, lanes=4, coverage=False,
                  axil_skew=None, max_w=1280, workdir=None, keep=False, timeout=None,
                  max_idle=None):
    exe = build(nlev=nlev, lanes=lanes, coverage=coverage, max_w=max_w)
    if axil_skew is None:
        axil_skew = (seed % 2 == 0)
    os.makedirs(os.path.join(BUILD, "runs"), exist_ok=True)
    wd = workdir or tempfile.mkdtemp(prefix="run3_", dir=os.path.join(BUILD, "runs"))
    os.makedirs(wd, exist_ok=True)
    jp = os.path.join(wd, "jobs.bin")
    with open(jp, "wb") as f:
        f.write(encode_jobs_v3(jobs, seed))
    cmd = [exe, jp, wd, "--seed", str(seed), "--in-stall", str(in_stall),
           "--out-stall", str(out_stall), f"+verilator+seed+{seed & 0x7FFFFFFF or 1}",
           "+verilator+rand+reset+2"]
    if axil_skew:
        cmd.append("--axil-skew")
    if max_idle:
        cmd += ["--max-idle", str(int(max_idle))]
    r = subprocess.run(cmd, cwd=wd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"harness failed (rc={r.returncode}, dir={wd}):\n"
                           + r.stdout[-3000:] + r.stderr[-3000:])
    if "Assertion failed" in r.stderr or "%Error" in r.stderr:
        raise RuntimeError(f"simulation assertion (dir={wd}):\n" + r.stderr[-3000:])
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
