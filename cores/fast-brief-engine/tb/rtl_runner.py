"""Python front end of the Verilator system harness (tb/sys/harness.cpp).

Public API (used by other scripts -- keep stable):

    run_frames(jobs, patch=25, seed=1, in_stall=0.0, out_stall=0.0, coverage=False)
        -> list[dict]   one result per job: {beats, tlast_idx, regs}
    parse_beats(beats, desc_en) -> dict(kps=(N,3), words=(N,4) uint64, valid=(N,), footer=int)

Job dict keys:
    img      uint8 HxW            (required)
    t        FAST threshold       (default 20)
    nms      bool                 (default True)
    desc_en  bool                 (default True)
    max_kp   int                  (default 0x1FFFFF)
    limit    int KP_FIFO_LIMIT    (default 1024)
    inject   None | 'eol_early' | 'eol_late' | 'eol_missing' | 'sof_early' |
             'garbage' | 'bad_w' | 'bad_h' | 'reset_mid_row' | 'reset_last_beat' | 'reset_drain'
  optional:
    inject_row, inject_col  position of the injected error (default: middle of frame)
    garbage_n               number of garbage beats for 'garbage' (default 5)
    bad_val                 register value for 'bad_w' / 'bad_h' (default 5)
    reset_beat, reset_delay, reset_len   for the reset_* injections: rst_n is asserted for
                            reset_len cycles, reset_delay cycles after beat reset_beat was
                            accepted (mid_row: middle of the middle row; last_beat: after the
                            last beat) or after the ingress entered DRAIN (reset_drain).  A reset
                            job has no footer: its result holds the beats output before the
                            reset (tlast_idx = []) and regs = {RESET_OUTBEATS, RESET_STATE,
                            RESET_CYCLE}; all registers return to their reset values.
    sync     bool  wait for all previous footers + register readbacks before this job
                   (forced on for injected jobs except the job after 'sof_early')

Each job produces exactly one footer.  For 'sof_early' the frame is cut at
(inject_col, inject_row) and the NEXT job's SOF beat follows immediately, so the
next job must exist.  regs (per job) holds the readback after that job's footer:
ERR, ERR_P (after W1C of the lowest set bit), ERR_C (after W1C of all bits),
FRAME_CNT, KP_DETECTED, KP_EMITTED, DROP_MAXKP, DROP_FIFO, DROP_TOTAL, CYCLE.
results[0]['init_regs'] holds all 16 registers read right after reset.
"""
import fcntl
import os
import struct
import subprocess
import tempfile
import time
import zlib

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# FBE_RTL_DIR overrides the RTL directory (experiments with patched copies; never needed
# for the regression itself)
RTL = os.environ.get("FBE_RTL_DIR", os.path.join(ROOT, "rtl"))
_RTL_TAG = "" if "FBE_RTL_DIR" not in os.environ else "_alt%08x" % zlib.crc32(RTL.encode())
HARNESS = os.path.join(ROOT, "tb", "sys", "harness.cpp")
BUILD = os.path.join(ROOT, "build")

REG = {"ID": 0x00, "CTRL": 0x04, "THRESH": 0x08, "WIDTH": 0x0C, "HEIGHT": 0x10,
       "MAX_KP": 0x14, "KP_FIFO_LIMIT": 0x18, "ERR": 0x1C, "FRAME_CNT": 0x20,
       "KP_DETECTED": 0x24, "KP_EMITTED": 0x28, "DROP_MAXKP": 0x2C, "DROP_FIFO": 0x30,
       "DROP_TOTAL": 0x34, "INFO": 0x38, "LAT": 0x3C}
ERR_EOL_EARLY, ERR_EOL_LATE, ERR_SOF_EARLY, ERR_NO_SOF, ERR_CFG = 1, 2, 4, 8, 16
INJECT_ERR = {None: 0, "eol_early": ERR_EOL_EARLY, "eol_late": ERR_EOL_LATE,
              "eol_missing": ERR_EOL_LATE, "sof_early": ERR_SOF_EARLY,
              "garbage": ERR_NO_SOF, "bad_w": ERR_CFG, "bad_h": ERR_CFG,
              "reset_mid_row": 0, "reset_last_beat": 0, "reset_drain": 0}
RESET_INJ = ("reset_mid_row", "reset_last_beat", "reset_drain")
_SYNC_INJ = ("eol_early", "eol_late", "eol_missing", "sof_early", "garbage", "bad_w", "bad_h")


def rtl_sources():
    return sorted(os.path.join(RTL, f) for f in os.listdir(RTL) if f.endswith(".sv"))


def build(patch=25, coverage=False, max_w=1280, extra_dirs=None, tag=None, quiet=True,
          defines=(), brief_en=1, toggle=False):
    """Build (if stale) the Verilator system model; return the executable path."""
    name = tag or (f"vsys_p{patch}_w{max_w}" + ("" if brief_en else "_nobrief")
                   + ("_cov" if coverage else "") + ("t" if coverage and toggle else "") + _RTL_TAG)
    mdir = os.path.join(BUILD, name)
    exe = os.path.join(mdir, "Vsys")
    srcs = rtl_sources()
    for d in (extra_dirs or []):
        srcs += sorted(os.path.join(d, f) for f in os.listdir(d) if f.endswith(".sv"))
    os.makedirs(BUILD, exist_ok=True)
    lock = open(os.path.join(BUILD, f".{name}.lock"), "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    try:
        deps = srcs + [HARNESS] + [os.path.join(RTL, f) for f in os.listdir(RTL)
                                   if f.endswith(".svh")]
        if os.path.exists(exe) and os.path.getmtime(exe) > max(os.path.getmtime(f) for f in deps):
            return exe
        cmd = ["verilator", "--cc", "--exe", "--build", "-j", "4", "--top-module", "fbe_top",
               "--x-assign", "unique", "--x-initial", "unique", "--assert",
               "-Wno-fatal", "-Wno-lint", "-Wno-style", "-Wno-UNOPTFLAT",
               f"-GPATCH={patch}", f"-GMAX_W={max_w}", f"-GBRIEF_EN={int(brief_en)}",
               "-I" + RTL, "--Mdir", mdir, "-o", "Vsys",
               "-CFLAGS", "-O2", "-CFLAGS", "-std=c++17"]
        cmd += ["-D" + d for d in defines]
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
            print(f"[rtl_runner] built {exe} in {time.time() - t0:.0f}s")
        return exe
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


# ------------------------------------------------------------------ job encoding
def frame_beats(img):
    """Normal AXI4-Stream video beats: (data u8[], ctl u8[] with bit0=tuser, bit1=tlast)."""
    H, W = img.shape
    data = np.ascontiguousarray(img, np.uint8).ravel()
    ctl = np.zeros(H * W, np.uint8)
    ctl[0] |= 1
    ctl[W - 1::W] |= 2
    return data, ctl


def job_beats(job, rng):
    """Beats of one job, with the requested protocol error injected."""
    data, ctl = _inject(job, rng)
    n = int(job.get("garbage_n", 5 if job.get("inject") == "garbage" else 0))
    if n:   # garbage (tuser=0) before the SOF
        g = rng.integers(0, 256, n, dtype=np.uint8)
        gk = (rng.integers(0, 2, n).astype(np.uint8) << 1)
        data, ctl = np.concatenate([g, data]), np.concatenate([gk, ctl])
    return data, ctl


def _inject(job, rng):
    img = job["img"]
    H, W = img.shape
    data, ctl = frame_beats(img)
    inj = job.get("inject")
    r = int(job.get("inject_row", H // 2))
    c = int(job.get("inject_col", W // 2))
    if inj in (None, "bad_w", "bad_h", "garbage") or inj in RESET_INJ:
        return data, ctl
    if inj == "eol_early":
        c = min(c, W - 2)
        cut = r * W + c
        d = np.concatenate([data[:cut + 1], data[(r + 1) * W:]])
        k = np.concatenate([ctl[:cut + 1], ctl[(r + 1) * W:]])
        k[cut] |= 2
        return d, k
    if inj == "eol_late":
        extra = rng.integers(0, 256, 3, dtype=np.uint8)
        e = r * W + W
        d = np.concatenate([data[:e], extra, data[e:]])
        k = np.concatenate([ctl[:e], np.array([0, 0, 2], np.uint8), ctl[e:]])
        k[e - 1] &= ~np.uint8(2)
        return d, k
    if inj == "eol_missing":
        k = ctl.copy()
        k[r * W + W - 1] &= ~np.uint8(2)
        return data, k
    if inj == "sof_early":
        cut = r * W + c
        if cut < 1:
            raise ValueError("sof_early needs at least the SOF beat")
        return data[:cut].copy(), ctl[:cut].copy()
    raise ValueError(f"unknown inject {inj!r}")


def job_writes(job):
    img = job["img"]
    H, W = img.shape
    ctrl = (1 if job.get("nms", True) else 0) | (2 if job.get("desc_en", True) else 0)
    w, h = W, H
    if job.get("inject") == "bad_w":
        w = int(job.get("bad_val", 5))
    if job.get("inject") == "bad_h":
        h = int(job.get("bad_val", 5))
    return [(REG["CTRL"], ctrl), (REG["THRESH"], int(job.get("t", 20)) & 0xFF),
            (REG["WIDTH"], w), (REG["HEIGHT"], h),
            (REG["MAX_KP"], int(job.get("max_kp", (1 << 21) - 1))),
            (REG["KP_FIFO_LIMIT"], int(job.get("limit", 1024)))]


def encode_jobs(jobs, seed=1):
    rng = np.random.default_rng(seed + 7919)
    out = [b"FBJ1", struct.pack("<I", len(jobs))]
    for i, job in enumerate(jobs):
        inj = job.get("inject")
        sync = bool(job.get("sync", False)) or inj in _SYNC_INJ or bool(job.get("garbage_n"))
        if i > 0 and jobs[i - 1].get("inject") == "sof_early":
            sync = False
        if inj == "sof_early" and i == len(jobs) - 1:
            raise ValueError("'sof_early' job must be followed by another job")
        wr = job_writes(job)
        d, k = job_beats(job, rng)
        if inj in RESET_INJ:
            H, W = job["img"].shape
            nb = len(d)
            mode, beat = 1, nb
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


# ------------------------------------------------------------------ run
def run_frames(jobs, patch=25, seed=1, in_stall=0.0, out_stall=0.0, coverage=False,
               axil_skew=None, max_w=1280, workdir=None, keep=False, timeout=None,
               brief_en=1, toggle=False):
    """Run jobs through the RTL system model; return one result dict per job."""
    exe = build(patch=patch, coverage=coverage, max_w=max_w, brief_en=brief_en, toggle=toggle)
    if axil_skew is None:
        axil_skew = (seed % 2 == 0)
    os.makedirs(os.path.join(BUILD, "runs"), exist_ok=True)
    wd = workdir or tempfile.mkdtemp(prefix="run_", dir=os.path.join(BUILD, "runs"))
    os.makedirs(wd, exist_ok=True)
    jp = os.path.join(wd, "jobs.bin")
    with open(jp, "wb") as f:
        f.write(encode_jobs(jobs, seed))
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
    regs = {}
    init = {}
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
        raise RuntimeError(f"expected {len(jobs) - n_reset} footers, got {len(ends)} (dir={wd})")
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


def parse_beats(beats, desc_en):
    """Split one frame's beats into keypoints, descriptor words, valid flags, footer."""
    beats = [int(b) for b in beats]
    if not beats:
        raise ValueError("empty frame")
    footer = beats[-1]
    body = beats[:-1]
    step = 5 if desc_en else 1
    if len(body) % step:
        raise ValueError(f"frame body length {len(body)} not a multiple of {step}")
    n = len(body) // step
    kps = np.zeros((n, 3), np.int64)
    words = np.zeros((n, 4), np.uint64)
    valid = np.zeros(n, bool)
    for i in range(n):
        h = body[i * step]
        if (h >> 60) != 0x1:
            raise ValueError(f"beat {i * step}: bad header tag {h:#018x}")
        kps[i] = (h & 0x7FF, (h >> 11) & 0x7FF, (h >> 22) & 0xFF)
        valid[i] = bool((h >> 59) & 1)
        if desc_en:
            words[i] = [body[i * step + 1 + w] for w in range(4)]
    return {"kps": kps, "words": words, "valid": valid, "footer": footer}


def footer_fields(f):
    return {"tag": f >> 60, "drop_fifo": (f >> 40) & 0xFFFFF, "drop_maxkp": (f >> 20) & 0xFFFFF,
            "emitted": f & 0xFFFFF}
