#!/usr/bin/env python3
"""G2: rtl/fbe_bfm.sv (Verilator) vs model/bfm_golden.bfm_frame -> build/reports/bfm_unit.json.

Every output beat is compared with the golden stream (footer cycle field masked; it is reported).
A run = one simulation of a sequence of cases (train set + query set + CSR); suites:
  random  : LANES 1/4/16 x 5 back-pressure profiles (train/query tvalid gaps, m_axis_tready) x seeds;
            N, M random (0, 1, small, up to 300, some 1024 and > 1024 overflow), modes 0..3, ratio on/off
            with random num/den (standard ratios or random bytes incl. 0), uniform / low-entropy /
            tiny-pool heavy-tie / duplicate descriptors, reused train banks (no new train set),
            terminator / truncated (fmt) set endings, empty sets; auto-swap and manual swap_req runs
  hazard  : crossCheck with heavy ties for every M = 1 .. 2*LANES*D (D = issue->root depth + 1),
            i.e. all bq read-modify-write distances, with and without back-pressure
  maxima  : N, M = 1024 (= MAX_Q, MAX_T), 1024 x 1, overflow 1100 x 1030, every mode
  reset   : rst_n pulled low in the middle of a query set; the following cases must be exact
  perf    : no back-pressure; footer cycle counts -> cycles per query and pairs per clock
Additionally the RTL records of every complete case are decoded and checked directly against
cv2.BFMatcher (match / knnMatch k=2 / crossCheck=True; ratio = the Python idiom on knnMatch for the
standard ratios, integer form otherwise).

usage: python3 tb/bfm_unit/run.py [--quick] [--lanes 1 4 16] [-j 4]
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "model"))
import bfm_golden as G  # noqa: E402

TB = os.path.join(ROOT, "tb", "bfm_unit")
BUILD = os.path.join(ROOT, "build", "bfm_unit")
REPORT = os.path.join(ROOT, "build", "reports", "bfm_unit.json")
RTL_DIR = os.path.join(ROOT, "rtl")
OBJ_TAG = ""
RTL_FILES = ("fbe_bfm.sv", "fbe_bfm_ram.sv", "fbe_bfm_popcnt.sv")
STALLS = [(0.0, 0.0, 0.0), (0.3, 0.3, 0.3), (0.7, 0.5, 0.1), (0.1, 0.1, 0.9), (0.5, 0.8, 0.6)]
STD_RATIOS = [(1, 2, 0.5), (3, 5, 0.6), (13, 20, 0.65), (7, 10, 0.7), (3, 4, 0.75), (4, 5, 0.8),
              (17, 20, 0.85), (9, 10, 0.9)]


def depth(lanes):
    """issue -> tree root latency + 1 (2 RAM stages + 4 popcount + log2 LANES tree + accumulator)."""
    return 2 + 4 + int(np.log2(lanes)) + 1


# ----------------------------------------------------------------------------- build / run
def build(lanes):
    mdir = os.path.join(BUILD, f"obj{OBJ_TAG}_L{lanes}")
    exe = os.path.join(mdir, "Vbfm")
    srcs = [os.path.join(RTL_DIR, f) for f in RTL_FILES]
    deps = srcs + [os.path.join(TB, "harness.cpp")]
    if os.path.exists(exe) and os.path.getmtime(exe) > max(os.path.getmtime(f) for f in deps):
        return exe
    cmd = ["verilator", "--cc", "--exe", "--build", "-O3", "-j", "4", "-Wall", "-Wno-DECLFILENAME",
           "--assert", "--x-assign", "unique", "--x-initial", "unique", f"-GLANES={lanes}",
           "--top-module", "fbe_bfm", "--Mdir", mdir, "-o", "Vbfm", "-CFLAGS", "-O2", *srcs,
           os.path.join(TB, "harness.cpp")]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-4000:], r.stderr[-4000:])
        raise SystemExit("verilator build failed")
    return exe


def encode_set(desc, end, rng):
    """4 beats per descriptor; end in normal / term (extra terminator beat) / trunc1 / trunc2."""
    beats = G.desc_to_beats(desc)
    tl = [0] * len(beats)
    if end == "normal" and beats:
        tl[-1] = 1
    elif end in ("trunc1", "trunc2"):
        k = 2 if end == "trunc1" else 3          # tlast on word position 1 or 2
        beats += [int(v) for v in rng.integers(0, 1 << 63, k)]
        tl += [0] * (k - 1) + [1]
    else:                                        # terminator (also the only beat of an empty set)
        beats.append(int(rng.integers(0, 1 << 63)))
        tl.append(1)
    return beats, tl


def write_cases(path, cases):
    words = [len(cases)]
    for c in cases:
        words += [int(c["has_train"]), c["mode"], int(c["ratio_en"]), c["num"], c["den"],
                  c["reset_after"] & ((1 << 64) - 1), len(c["tb"]), len(c["qb"])]
        words += c["tb"] + c["tl"] + c["qb"] + c["ql"]
    np.array(words, dtype=np.uint64).astype("<u8").tofile(path)


def run_sim(exe, cases, seed, stall, manual, tag):
    wd = os.path.join(BUILD, "runs", tag)
    os.makedirs(wd, exist_ok=True)
    write_cases(os.path.join(wd, "cases.bin"), cases)
    cmd = [exe, os.path.join(wd, "cases.bin"), wd, "--seed", str(seed), "--t-stall", str(stall[0]),
           "--q-stall", str(stall[1]), "--out-stall", str(stall[2]), f"+verilator+seed+{seed}",
           "+verilator+rand+reset+2"] + (["--manual-swap"] if manual else [])
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"sim {tag} failed rc={r.returncode}:\n{r.stdout[-2000:]}{r.stderr[-2000:]}")
    out = np.fromfile(os.path.join(wd, "out.u64"), "<u8")
    ol = np.fromfile(os.path.join(wd, "out_tlast.u8"), np.uint8)
    stats = dict((a, int(b)) for a, b in (ln.split() for ln in open(os.path.join(wd, "stats.txt"))))
    shutil.rmtree(wd)
    return [int(v) for v in out], [int(v) for v in ol], stats


# ----------------------------------------------------------------------------- case generation
def gen_desc(rng, n, kind, pool):
    if n == 0:
        return np.zeros((0, 32), np.uint8)
    if kind == "uniform":
        return rng.integers(0, 256, (n, 32), dtype=np.uint8)
    if kind == "lowent":
        return np.packbits((rng.random((n, 256)) < rng.choice([0.01, 0.05])).astype(np.uint8), axis=1)
    d = pool[rng.integers(0, len(pool), n)].copy()          # tiny pool + few flipped bits: heavy ties
    for r in range(n):
        for b in rng.integers(0, 256, int(rng.integers(0, 3))):
            d[r, b >> 3] ^= np.uint8(1 << (b & 7))
    return d


def rand_cfg(rng):
    mode = int(rng.choice([0, 1, 2, 3], p=[0.3, 0.3, 0.3, 0.1]))
    ratio_en = bool(rng.random() < 0.4)
    if rng.random() < 0.6:
        num, den, _ = STD_RATIOS[int(rng.integers(0, len(STD_RATIOS)))]
    else:
        num, den = int(rng.integers(0, 256)), int(rng.integers(0, 256))
    return mode, ratio_en, num, den


def make_case(rng, M, N, kind=None, mode=None, has_train=True, t_end=None, q_end=None, reset_after=-1,
              qcopy=0.3):
    kind = kind or str(rng.choice(["uniform", "lowent", "pool", "pool"]))
    pool = rng.integers(0, 256, (int(rng.integers(1, 6)), 32), dtype=np.uint8)
    T = gen_desc(rng, M, kind, pool) if has_train else None
    Q = gen_desc(rng, N, kind, pool)
    if has_train and M and N and rng.random() < qcopy:      # duplicates: queries copied from the train set
        k = int(rng.integers(0, N + 1))
        Q[:k] = T[rng.integers(0, M, k)]
    m, r, num, den = rand_cfg(rng)
    ends = ["normal"] * 6 + ["term", "trunc1", "trunc2"]
    return dict(T=T, Q=Q, has_train=has_train, mode=m if mode is None else mode, ratio_en=r, num=num, den=den,
                t_end=t_end or str(rng.choice(ends)), q_end=q_end or str(rng.choice(ends)),
                reset_after=reset_after)


def finalize(cases, rng):
    """Encode beats and compute the expected golden beats per case."""
    cur_T, cur_fmt = np.zeros((0, 32), np.uint8), False
    for c in cases:
        if c["has_train"]:
            c["tb"], c["tl"] = encode_set(c["T"], c["t_end"], rng)
            cur_T, cur_fmt = c["T"], c["t_end"].startswith("trunc")
        else:
            c["tb"], c["tl"] = [], []
        c["qb"], c["ql"] = encode_set(c["Q"], c["q_end"], rng)
        c["T_used"], c["t_fmt"] = cur_T, cur_fmt
        c["exp"], _, c["mask"] = G.bfm_frame(cur_T, c["Q"], c["mode"], c["ratio_en"], c["num"], c["den"],
                                             t_fmt=cur_fmt, q_fmt=c["q_end"].startswith("trunc"))
        if c["reset_after"] >= 0:      # after a reset both banks are empty; next case must load a train set
            cur_T, cur_fmt = np.zeros((0, 32), np.uint8), False
    return cases


# ----------------------------------------------------------------------------- checking
def cv2_check(c, recs):
    """Decoded RTL records vs cv2.BFMatcher on the stored sets. Returns #mismatching records."""
    import cv2
    T, Q = c["T_used"][:G.MAX_T], c["Q"][:G.MAX_Q]
    if len(T) == 0 or len(Q) == 0:
        return int(len(recs) != 0)
    bf = cv2.BFMatcher(cv2.NORM_HAMMING)
    kn = [[(m.trainIdx, int(m.distance)) for m in row] for row in bf.knnMatch(Q, T, k=2)]
    sel = ([(m.queryIdx, m.trainIdx, int(m.distance)) for m in
            cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(Q, T)] if c["mode"] >= 2 else
           [(m.queryIdx, m.trainIdx, int(m.distance)) for m in bf.match(Q, T)])
    std = {(n, d): r for n, d, r in STD_RATIOS}
    exp = []
    for (qi, ti, dist) in sel:
        kr = kn[qi]
        has2 = len(kr) == 2
        if (c["num"], c["den"]) in std:
            ok = has2 and kr[0][1] < std[(c["num"], c["den"])] * kr[1][1]
        else:
            ok = has2 and c["den"] * kr[0][1] < c["num"] * kr[1][1]
        if c["ratio_en"] and not ok:
            continue
        v2 = has2 and c["mode"] != 0
        exp.append((qi, ti, dist, kr[1][0] if v2 else 0, kr[1][1] if v2 else 0, int(v2), int(ok)))
    got = [(r["i"], r["j1"], r["d1"], r["j2"], r["d2"], r["valid2"], r["ok"]) for r in map(G.decode_rec, recs)]
    if len(got) != len(exp):
        return max(len(got), len(exp))
    return sum(int(a != b) for a, b in zip(got, exp))


def check_run(job):
    """Simulate one run and compare. Returns a result dict (executed in a worker process)."""
    lanes, cases, seed, stall, manual, tag, do_cv2, obj_tag = job
    exe = os.path.join(BUILD, f"obj{obj_tag}_L{lanes}", "Vbfm")
    t0 = time.time()
    try:
        out, ol, st = run_sim(exe, cases, seed, stall, manual, tag)
    except RuntimeError as e:
        return dict(tag=tag, lanes=lanes, cases=len(cases), error=str(e)[:3000], mismatches=1, beats=0,
                    seconds=round(time.time() - t0, 1))
    full = (1 << 64) - 1
    exp, mask, owner = [], [], []
    for k, c in enumerate(cases):
        exp += c["exp"]
        mask += c["mask"]
        owner += [k] * len(c["exp"])
    errs = []
    rp = st["reset_pos"]
    if rp >= 0:
        kr = next(k for k, c in enumerate(cases) if c["reset_after"] >= 0)
        pre = [i for i in range(len(exp)) if owner[i] <= kr]
        npre_full = sum(len(c["exp"]) for c in cases[:kr])
        if rp < npre_full:
            errs.append(f"reset prefix too short: {rp} < {npre_full}")
        for p in range(min(rp, len(exp))):
            if (out[p] ^ exp[p]) & mask[p]:
                errs.append(f"pre-reset beat {p}: got {out[p]:016x} exp {exp[p]:016x}")
                break
        exp_after = [i for i in range(len(exp)) if owner[i] > kr]
        o2 = out[rp:]
        ol2 = ol[rp:]
        idx = exp_after
        del pre
    else:
        o2, ol2, idx = out, ol, list(range(len(exp)))
    if len(o2) != len(idx):
        errs.append(f"beat count {len(o2)} != expected {len(idx)}")
    nm = 0
    for p, e in zip(range(len(o2)), idx):
        tl_exp = int((exp[e] >> 60) == 0xF)
        if ((o2[p] ^ exp[e]) & mask[e]) or ol2[p] != tl_exp:
            nm += 1
            if len(errs) < 8:
                errs.append(f"beat {p} (case {owner[e]}): got {o2[p]:016x}/{ol2[p]} exp {exp[e]:016x}/{tl_exp}")
    nm += abs(len(o2) - len(idx))
    # per-case footers: cycles, cv2 direct check
    cyc, cv2_mm, cv2_cases, ftr_i = [], 0, 0, 0
    cases_after = [k for k in range(len(cases)) if rp < 0 or k > kr]
    pos = 0
    for k in cases_after:
        n = len(cases[k]["exp"])
        seg = o2[pos:pos + n]
        pos += n
        if len(seg) == n and n:
            f = G.decode_ftr(seg[-1])
            cyc.append(dict(case=k, n=f["n"], m=f["m"], mode=f["mode"], cycles=f["cycles"]))
            if do_cv2:
                cv2_mm += cv2_check(cases[k], seg[:-1])
                cv2_cases += 1
        ftr_i += 1
    return dict(tag=tag, lanes=lanes, cases=len(cases), complete_cases=len(cases_after), beats=len(out),
                mismatches=nm + (len(errs) if nm == 0 else 0), errors=errs, sim_cycles=st["cycles"],
                stall=stall, manual=manual, seed=seed, footers=cyc, cv2_cases=cv2_cases, cv2_mismatches=cv2_mm,
                in_stall_cycles=st["t_stall_cycles"] + st["q_stall_cycles"], out_bp_cycles=st["out_bp_cycles"],
                seconds=round(time.time() - t0, 1),
                modes=[int(c["mode"]) for c in cases], ratio=[int(c["ratio_en"]) for c in cases],
                NM=[(int(min(len(c["Q"]), 1024)), int(len(c["T_used"]))) for c in cases],
                fmt=sum(int(c["q_end"].startswith("trunc") or c["t_end"].startswith("trunc")) for c in cases),
                reuse=sum(int(not c["has_train"]) for c in cases), reset=int(rp >= 0))


# ----------------------------------------------------------------------------- suites
def suite_random(lanes, rng, n_runs_per_stall, cases_per_run, quick):
    jobs = []
    for si, stall in enumerate(STALLS):
        for r in range(n_runs_per_stall):
            cases = []
            for k in range(cases_per_run):
                u = rng.random()
                if u < 0.05:
                    M, N = int(rng.integers(0, 3)), int(rng.integers(0, 3))
                elif u < 0.15:
                    M, N = 1, int(rng.integers(1, 60))
                elif u < 0.75:
                    M, N = int(rng.integers(0, 100)), int(rng.integers(0, 100))
                elif u < 0.97 or quick:
                    M, N = int(rng.integers(50, 300)), int(rng.integers(20, 300 if lanes > 1 else 120))
                else:
                    M, N = int(rng.choice([1024, 1030, 1100])), int(rng.choice([64, 200] if lanes == 1 else [1024, 1050]))
                reuse = k > 0 and rng.random() < 0.12
                cases.append(make_case(rng, M, N, has_train=not reuse))
            seed = 1000 * lanes + 10 * si + r
            jobs.append((lanes, finalize(cases, rng), seed, stall, bool(r % 2 == 1), f"rand_L{lanes}_s{si}_r{r}", True))
    return jobs


def suite_hazard(lanes, rng, quick):
    D = depth(lanes)
    Ms = list(range(1, 2 * lanes * D + 1))
    if quick:
        Ms = Ms[:: max(1, len(Ms) // 12)]
    jobs, chunk = [], 48
    for r, a in enumerate(range(0, len(Ms), chunk)):
        cases = [make_case(rng, M, int(rng.integers(2, 40)), kind=str(rng.choice(["pool", "lowent"])),
                           mode=int(rng.choice([2, 3])), t_end="normal", q_end="normal", qcopy=0.5)
                 for M in Ms[a:a + chunk]]
        stall = STALLS[r % len(STALLS)] if r % 2 else STALLS[0]
        jobs.append((lanes, finalize(cases, rng), 5000 + 100 * lanes + r, stall, False, f"hazard_L{lanes}_r{r}", True))
    return jobs


def suite_maxima(lanes, rng, quick):
    if quick:
        sizes = [(1024, 1024 if lanes > 1 else 64, 2)]
    else:
        sizes = [(1024, 1024, 0), (1024, 1024, 1), (1024, 1024, 2), (1100, 1030, 2), (1030, 1100, 1),
                 (1, 1024, 2), (1024, 1, 3), (1025, 1025, 0)]
    cases = [make_case(rng, M, N, kind=str(rng.choice(["uniform", "pool"])), mode=mode, t_end="normal", q_end="normal")
             for (M, N, mode) in sizes]
    return [(lanes, finalize(cases, rng), 7000 + lanes, STALLS[1], False, f"maxima_L{lanes}", True)]


def suite_reset(lanes, rng):
    cases = [make_case(rng, 60, 40), make_case(rng, 200, 120, mode=2, reset_after=int(rng.integers(30, 300))),
             make_case(rng, 40, 50, mode=2, t_end="normal"), make_case(rng, 33, 17, mode=1),
             make_case(rng, 0, 5, has_train=False)]
    cases[3]["has_train"] = True
    return [(lanes, finalize(cases, rng), 8000 + lanes, STALLS[4], False, f"reset_L{lanes}", True)]


def suite_perf(lanes, rng):
    cases = []
    for G_ in (1, 4, 8, 16, 64):
        M = min(1024, G_ * lanes)
        for mode in (0, 2):
            cases.append(make_case(rng, M, 256, kind="uniform", mode=mode, t_end="normal", q_end="normal"))
            cases[-1]["ratio_en"] = False
    return [(lanes, finalize(cases, rng), 9000 + lanes, STALLS[0], False, f"perf_L{lanes}", False)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--lanes", type=int, nargs="+", default=[1, 4, 16])
    ap.add_argument("-j", type=int, default=4)
    ap.add_argument("--seed", type=int, default=3)
    ap.add_argument("--rtl-dir", default=None, help="alternative RTL directory (mutation tests; no report)")
    a = ap.parse_args()
    global RTL_DIR, OBJ_TAG
    if a.rtl_dir:
        import zlib
        RTL_DIR = os.path.abspath(a.rtl_dir)
        OBJ_TAG = "_%08x" % zlib.crc32(RTL_DIR.encode())
    t0 = time.time()
    os.makedirs(BUILD, exist_ok=True)
    with ThreadPoolExecutor(max_workers=min(3, a.j)) as ex:     # threads: share RTL_DIR / OBJ_TAG
        list(ex.map(build, a.lanes))
    rng = np.random.default_rng(a.seed)
    jobs = []
    for L in a.lanes:
        jobs += suite_random(L, rng, 1 if a.quick else 2, 8 if a.quick else 32, a.quick)
        jobs += suite_hazard(L, rng, a.quick)
        jobs += suite_maxima(L, rng, a.quick)
        jobs += suite_reset(L, rng)
        jobs += suite_perf(L, rng)
    jobs = [j + (OBJ_TAG,) for j in jobs]
    print(f"[bfm_unit] {len(jobs)} runs, {sum(len(j[1]) for j in jobs)} cases, lanes {a.lanes}")
    res = []
    with ProcessPoolExecutor(max_workers=a.j) as ex:
        for r in ex.map(check_run, jobs):
            res.append(r)
            flag = "OK " if r["mismatches"] == 0 and r.get("cv2_mismatches", 0) == 0 else "BAD"
            print(f"  {flag} {r['tag']:<22} cases {r['cases']:3d} beats {r['beats']:6d} mism {r['mismatches']} "
                  f"cv2 {r.get('cv2_mismatches', 0)}/{r.get('cv2_cases', 0)} cyc {r.get('sim_cycles', 0):8d} {r['seconds']} s")
            for e in r.get("errors", [])[:4]:
                print("     ", e)
            if r.get("error"):
                print("     ", r["error"][:1500])
    # perf summary
    perf = {}
    for r in res:
        if not r["tag"].startswith("perf"):
            continue
        rows = []
        for f in r["footers"]:
            if f["n"] and f["m"]:
                G_ = -(-f["m"] // r["lanes"])
                rows.append(dict(N=f["n"], M=f["m"], mode=f["mode"], groups=G_, cycles=f["cycles"],
                                 cycles_per_query=round(f["cycles"] / max(1, f["n"]), 3),
                                 pairs_per_cycle=round(f["n"] * f["m"] / max(1, f["cycles"]), 3),
                                 expected_cpq=max(4, G_)))
        perf[str(r["lanes"])] = rows
    tot = lambda k: sum(r.get(k, 0) for r in res)  # noqa: E731
    per_lanes = {str(L): dict(runs=sum(r["lanes"] == L for r in res), cases=sum(r["cases"] for r in res if r["lanes"] == L))
                 for L in a.lanes}
    modes = {str(m): sum(x == m for r in res for x in r.get("modes", [])) for m in range(4)}
    nm_all = [nm for r in res for nm in r.get("NM", [])]
    hazard_Ms = sorted(set(m for r in res if r["tag"].startswith("hazard") for (_, m) in r.get("NM", [])))
    rep = dict(dut="rtl/fbe_bfm.sv MAX_T=1024 MAX_Q=1024 OFIFO_DEPTH=16", quick=a.quick, lanes=a.lanes,
               runs=len(res), cases=tot("cases"), complete_cases=tot("complete_cases"), beats=tot("beats"),
               mismatches=tot("mismatches"), sim_errors=[r["tag"] for r in res if r.get("error")],
               cv2_cases=tot("cv2_cases"), cv2_mismatches=tot("cv2_mismatches"), per_lanes=per_lanes, modes=modes,
               ratio_en_cases=sum(x for r in res for x in r.get("ratio", [])),
               max_N=max(n for n, _ in nm_all), max_M=max(m for _, m in nm_all),
               overflow_cases=sum(1 for j in jobs for c in j[1] if len(c["Q"]) > 1024 or len(c["T_used"]) > 1024),
               zero_cases=sum(1 for n, m in nm_all if n == 0 or m == 0),
               fmt_cases=tot("fmt"), reuse_train_cases=tot("reuse"), reset_runs=tot("reset"),
               manual_swap_runs=sum(int(r.get("manual", False)) for r in res),
               hazard=dict(M_values={str(L): [m for m in hazard_Ms if m <= 2 * L * depth(L)][-1:] for L in a.lanes},
                           note="crossCheck, every M = 1 .. 2*LANES*D, D = depth(LANES) = 2+4+log2(LANES)+1"),
               stall_profiles=[dict(t_stall=s[0], q_stall=s[1], out_stall=s[2]) for s in STALLS],
               in_stall_cycles=tot("in_stall_cycles"), out_bp_cycles=tot("out_bp_cycles"),
               sim_cycles=tot("sim_cycles"), perf=perf, seconds=round(time.time() - t0, 1),
               failing_runs=[dict(tag=r["tag"], errors=r.get("errors", [])[:4], error=r.get("error", "")[:500])
                             for r in res if r["mismatches"] or r.get("cv2_mismatches")])
    rep["pass"] = (rep["mismatches"] == 0 and rep["cv2_mismatches"] == 0 and not rep["sim_errors"]
                   and (a.quick or rep["cases"] >= 1000))
    os.makedirs(os.path.dirname(REPORT), exist_ok=True)
    if not a.quick and not a.rtl_dir:
        json.dump(rep, open(REPORT, "w"), indent=1)
    else:
        json.dump(rep, open(os.path.join(BUILD, "quick.json"), "w"), indent=1)
    print(f"[bfm_unit] {rep['cases']} cases / {rep['runs']} runs, {rep['beats']} beats, {rep['mismatches']} mismatches, "
          f"cv2 direct {rep['cv2_cases']} cases / {rep['cv2_mismatches']} mismatches, {rep['seconds']} s -> "
          f"{'PASS' if rep['pass'] else 'FAIL'}")
    for L, rows in perf.items():
        for x in rows:
            print(f"  perf L={L} M={x['M']:4d} G={x['groups']:3d} mode={x['mode']} cyc/query={x['cycles_per_query']:7.2f} "
                  f"(max(4,G)={x['expected_cpq']}) pairs/clk={x['pairs_per_cycle']}")
    sys.exit(0 if rep["pass"] else 1)


if __name__ == "__main__":
    main()
