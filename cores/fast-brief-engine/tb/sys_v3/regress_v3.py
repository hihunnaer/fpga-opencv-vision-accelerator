#!/usr/bin/env python3
"""fbe_top_v3 system regression (Verilator harness tb/sys_v3/harness_v3.cpp via tb/rtl_runner_v3.py).

Build: fbe_top_v3 NLEV=2, LANES=$V3_LANES (default 4 = the integrated configuration that is placed & routed by
syn/synth_v3.sh; MAX_T = MAX_Q = 1024).
Gates (each prints PASS/FAIL and writes build/reports/v3_<gate>.json):
  e2e       G4: multi-frame synthetic sequences (rotation / scale / small homography of the bundled
            base images) through fbe_top_v3 in every matcher configuration (match, knn2, crossCheck,
            knn2 + ratio 0.8, crossCheck + ratio 0.8) x 2 seeds, plus a 640x480 sequence:
            * every output beat == model/fbe_golden_v3 (v2 part per level from golden_frame_v2 in the RTL's
              level interleaving, matcher part = bfm_frame(previous frame's valid descriptors, this
              frame's); footer cycle field masked);
            * the RTL match records == cv2.BFMatcher(NORM_HAMMING) match / knnMatch(k=2) / crossCheck=True
              (+ the ratio idiom) on the descriptors taken from the RTL stream;
            * correct-match rate under the known homography (eps 3 px on level-0 coordinates; a level-l
              coordinate is scaled by 2^l), per configuration (reported);
            * cycles per frame (640x480: end-to-end frame rate, reported).
  stalls    random TVALID/TREADY (4 seeds x 6 probability pairs x 8 frames), the matcher configuration
            (mode, ratio_en, num/den, RESTART) changing randomly from frame to frame.
  errors    v1 protocol error injection (aborted frames, E footers, ERR_CFG, garbage, resync) and mid-frame
            resets, with random matcher configurations and ABORT_FLUSH on/off: the aborted frame's valid
            prefix is its query set and (ABORT_FLUSH = 0) the next frame's train set; after ERR_CFG /
            reset / RESTART the train set is empty.
  capacity  frames with > 1024 valid descriptors (MAX_T = MAX_Q = 1024): queries beyond 1024 dropped,
            train set cut at 1024, t_ovf / q_ovf footer flags, every mode, with stalls.
Every frame is also checked for: exactly one TLAST (last beat), v2 records/footers/registers as in
tb/sys_v2/regress_v2.check_run (aborted frames: golden prefix), v3 registers (MFTR_LO/HI == the matcher
footer, MFRAMES, MCTRL / RATIO readback), init register values.

usage: regress_v3.py [gate ...] [--jobs N] [--quick]
"""
import argparse
import json
import math
import multiprocessing as mp
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "tb"))
sys.path.insert(0, os.path.join(ROOT, "tb", "sys"))
sys.path.insert(0, os.path.join(ROOT, "tb", "sys_v2"))
sys.path.insert(0, os.path.join(ROOT, "model"))

import rtl_runner as rr                      # noqa: E402
import rtl_runner_v3 as r3                   # noqa: E402
import regress_v2 as R2                      # noqa: E402
import datasets as ds                        # noqa: E402
import bfm_golden as G                       # noqa: E402
import fbe_golden_v3 as g3                   # noqa: E402
from regress import _err_seq, _reset_seq     # noqa: E402

REPORTS = os.path.join(ROOT, "build", "reports")
NLEV, LANES = 2, int(os.environ.get("V3_LANES", "4"))
QUICK = False
EMPTY = np.zeros((0, 32), np.uint8)
STD_RATIOS = [(1, 2, 0.5), (3, 5, 0.6), (13, 20, 0.65), (7, 10, 0.7), (3, 4, 0.75), (4, 5, 0.8),
              (17, 20, 0.85), (9, 10, 0.9)]
CONFIGS = [("match", dict(mode=0, ratio_en=0)),
           ("knn2", dict(mode=1, ratio_en=0)),
           ("crossCheck", dict(mode=2, ratio_en=0)),
           ("knn2+ratio0.8", dict(mode=1, ratio_en=1, num=4, den=5)),
           ("crossCheck+ratio0.8", dict(mode=2, ratio_en=1, num=4, den=5))]


# ====================================================================== cv2 reference
def cv2_check(T, Q, mode, ratio_en, num, den, recs):
    """Decoded RTL records vs cv2.BFMatcher on the RTL's descriptor sets. Returns #mismatching records."""
    import cv2
    T, Q = T[:G.MAX_T], Q[:G.MAX_Q]
    if len(T) == 0 or len(Q) == 0:
        return int(len(recs) != 0)
    bf = cv2.BFMatcher(cv2.NORM_HAMMING)
    kn = [[(m.trainIdx, int(m.distance)) for m in row] for row in bf.knnMatch(Q, T, k=2)]
    sel = ([(m.queryIdx, m.trainIdx, int(m.distance)) for m in
            cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(Q, T)] if mode >= 2 else
           [(m.queryIdx, m.trainIdx, int(m.distance)) for m in bf.match(Q, T)])
    std = {(n, d): r for n, d, r in STD_RATIOS}
    exp = []
    for (qi, ti, dist) in sel:
        kr = kn[qi]
        has2 = len(kr) == 2
        if (num, den) in std:
            ok = has2 and kr[0][1] < std[(num, den)] * kr[1][1]     # the Python idiom (float ratio)
        else:
            ok = has2 and den * kr[0][1] < num * kr[1][1]
        if ratio_en and not ok:
            continue
        v2 = has2 and mode != 0
        exp.append((qi, ti, dist, kr[1][0] if v2 else 0, kr[1][1] if v2 else 0, int(v2), int(ok)))
    got = [(r["i"], r["j1"], r["d1"], r["j2"], r["d2"], r["valid2"], r["ok"]) for r in map(G.decode_rec, recs)]
    if len(got) != len(exp):
        return max(len(got), len(exp))
    return sum(int(a != b) for a, b in zip(got, exp))


# ====================================================================== checking
def mcfg(job):
    return dict(mode=int(job.get("mode", 0)) & 3, ratio_en=int(bool(job.get("ratio_en", 0))),
                num=int(job.get("num", 4)) & 0xFF, den=int(job.get("den", 5)) & 0xFF,
                restart=bool(job.get("restart", 0)), abort_flush=bool(job.get("abort_flush", 0)))


def check_run_v3(jobs, res):
    """Check one simulation run (a sequence of jobs). Returns (records, extra) where extra holds per-frame
    data (descriptors, keypoints, match records) for the e2e statistics."""
    # v2 part: reuse the v2 checker on the v2 beats of every frame
    pseudo = []
    split = []
    for job, r in zip(jobs, res):
        if job.get("inject") in rr.RESET_INJ:
            v2b, mb = g3.split_v3(r["beats"], NLEV, strict=False)
            pseudo.append(dict(beats=v2b, tlast_idx=list(r["tlast_idx"]), regs=r["regs"]))
        else:
            try:
                v2b, mb = g3.split_v3(r["beats"], NLEV)
            except ValueError:
                v2b, mb = r["beats"], []
            pseudo.append(dict(beats=v2b, tlast_idx=[len(v2b) - 1], regs=r["regs"]))
        split.append((v2b, mb))
    recs = R2.check_run(jobs, pseudo, NLEV)
    train = EMPTY
    mframes = 0
    frames = []
    for k, (job, r, (v2b, mb), rec) in enumerate(zip(jobs, res, split, recs)):
        errs = rec["errs"]
        c = mcfg(job)
        inj = job.get("inject")
        fr = dict(idx=k, cfg=c, n_q=0, n_t=len(train), recs=0, cv2_mm=0, ovf=(0, 0), cycles=rec.get("cycles"))
        if inj in rr.RESET_INJ:
            # beats before the reset: v2 prefix (checked above); a matcher part must be a prefix of the expected
            if mb:
                desc, _ = g3.valid_desc(v2b)
                eb, _, em = g3.matcher_beats(EMPTY if c["restart"] else train, desc, c)
                if len(mb) > len(eb) or any((a ^ b) & m for a, b, m in zip(mb, eb, em)):
                    errs.append("matcher beats before the reset are not a golden prefix")
            train = EMPTY
            mframes = 0
            frames.append(fr)
            continue
        if c["restart"]:
            train = EMPTY
        beats = r["beats"]
        if r["tlast_idx"] != [len(beats) - 1]:
            errs.append(f"tlast positions {r['tlast_idx']} (len {len(beats)})")
        tags = {b >> 60 for b in v2b[-NLEV:]} if len(v2b) >= NLEV else set()
        aborted = 0xE in tags
        desc, kps = g3.valid_desc(v2b)
        if not aborted and not errs:
            j2 = R2.job_cfg(job)
            try:
                e = g3.expected_frame_v3(job["img"], dict(c, **j2), train, NLEV, g3.level_sequence(v2b))
            except ValueError as ex:
                e = None
                errs.append(f"golden merge: {ex}")
            if e is not None:
                if len(beats) != len(e["beats"]):
                    errs.append(f"beat count {len(beats)} != golden {len(e['beats'])}")
                nbad = sum(1 for a, b, m in zip(beats, e["beats"], e["mask"]) if (a ^ b) & m)
                if nbad:
                    p = next(i for i, (a, b, m) in enumerate(zip(beats, e["beats"], e["mask"])) if (a ^ b) & m)
                    errs.append(f"{nbad} beats != golden (first {p}: {beats[p]:016x} vs {e['beats'][p]:016x})")
                desc = e["desc"]
        else:
            # aborted frame: the v2 body is a golden prefix (checked by the v2 checker); matcher part from it
            eb, _, em = g3.matcher_beats(train, desc, c)
            if len(mb) != len(eb) or any((a ^ b) & m for a, b, m in zip(mb, eb, em)):
                errs.append(f"aborted frame: matcher part != golden ({len(mb)} vs {len(eb)} beats)")
        if not mb or (mb[-1] >> 60) != 0xF:
            errs.append("no matcher footer")
            frames.append(fr)
            continue
        recs_m = mb[:-1]
        if any((b >> 60) != 0x3 for b in recs_m):
            errs.append("non-record beat in the matcher part")
        f = G.decode_ftr(mb[-1])
        fr.update(n_q=len(desc), recs=len(recs_m), ovf=(f["t_ovf"], f["q_ovf"]), ftr=f, kps=kps,
                  rec_beats=recs_m, train_kps=None)
        mm = cv2_check(train, desc, c["mode"], c["ratio_en"], c["num"], c["den"], recs_m)
        fr["cv2_mm"] = mm
        fr["cv2_checked"] = 1
        if mm:
            errs.append(f"{mm} match records != cv2.BFMatcher")
        # v3 registers
        mframes += 1
        rg = r["regs"]
        mf1, mf2 = rg.get("MFRAMES"), rg.get("MFRAMES2")
        if mf1 is None or mf2 is None or mf1 < mframes or mf2 < mf1:
            errs.append(f"reg MFRAMES={mf1}/{mf2} expected >= {mframes}")
        elif mf1 == mframes and mf2 == mframes:
            fr["mftr_checked"] = 1
            if rg.get("MFTR_LO") != mb[-1] & 0xFFFFFFFF or rg.get("MFTR_HI") != mb[-1] >> 32:
                errs.append(f"reg MFTR {rg.get('MFTR_HI')}:{rg.get('MFTR_LO')} != footer {mb[-1]:#x}")
        if k + 1 == len(jobs):  # the next job's writes may land before an earlier frame's readback
            exp = dict(MCTRL=c["mode"] | (c["ratio_en"] << 2) | (int(c["abort_flush"]) << 4),
                       RATIO=c["num"] | (c["den"] << 8))
            for nm, v in exp.items():
                if rg.get(nm) != v:
                    errs.append(f"reg {nm}={rg.get(nm)} expected {v}")
        if not (rg.get("MSTAT", 0) >> 4) <= 4:
            errs.append(f"MSTAT {rg.get('MSTAT')}")
        fr["train_desc_n"] = len(train)
        frames.append(fr)
        train = g3.next_train(desc, aborted, c)
        rec["errs"] = errs[:6]
    return recs, frames


def check_init_v3(init):
    exp = dict(V3_ID=r3.ID_V3, MCTRL=0, RATIO=0x0504, MINFO=(LANES << 22) | (1024 << 11) | 1024,
               MFTR_LO=0, MFTR_HI=0, MFRAMES=0, MSTAT=0, UNMAPPED_A0=0)
    return R2.check_init(init, NLEV) + [f"init {k}={init.get(k)} expected {v}" for k, v in exp.items()
                                        if init.get(k) != v]


def run_task(task):
    jobs = task["jobs"]
    kw = dict(task.get("kw", {}))
    t0 = time.time()
    try:
        res = r3.run_frames_v3(jobs, nlev=NLEV, lanes=LANES, **kw)
    except Exception as e:
        return dict(recs=[dict(idx=i, name=j.get("name", ""), shape=list(j["img"].shape),
                               inject=j.get("inject"), errs=[f"run failed: {str(e)[:600]}"],
                               beats=0, kps=0)
                          for i, j in enumerate(jobs)], frames=[], cycles=0, wall=time.time() - t0)
    recs, frames = check_run_v3(jobs, res)
    ie = check_init_v3(res[0].get("init_regs", {}))
    if ie:
        recs[0]["errs"] = recs[0]["errs"] + ie
    if not task.get("keep_frames"):
        for f in frames:
            f.pop("kps", None)
            f.pop("rec_beats", None)
    return dict(recs=recs, frames=frames, cycles=res[0]["stats"]["cycles"], wall=time.time() - t0,
                meta=task.get("meta"))


def run_tasks(tasks, nproc):
    with mp.get_context("fork").Pool(nproc) as pool:
        return pool.map(run_task, tasks, chunksize=1)


def summarize(gate, outs, t0, extra=None):
    recs = [r for o in outs for r in o["recs"]]
    frames = [f for o in outs for f in o["frames"]]
    bad = [r for r in recs if r["errs"]]
    rep = dict(gate=gate, build=f"fbe_top_v3 NLEV={NLEV} LANES={LANES}", frames=len(recs),
               mismatching_frames=len(bad),
               keypoints=int(sum(r["kps"] for r in recs)),
               valid_descriptors=int(sum(f["n_q"] for f in frames)),
               match_records=int(sum(f["recs"] for f in frames)),
               cv2_checked_frames=int(sum(f.get("cv2_checked", 0) for f in frames)),
               cv2_mismatches=int(sum(f["cv2_mm"] for f in frames)),
               mftr_register_checked_frames=int(sum(f.get("mftr_checked", 0) for f in frames)),
               beats=int(sum(r["beats"] for r in recs)),
               sim_cycles=int(sum(o["cycles"] for o in outs)),
               wall_s=round(time.time() - t0, 1), failures=bad[:50])
    if extra:
        rep.update(extra)
    ok = not bad and not (extra or {}).get("fail_reasons") and rep["cv2_mismatches"] == 0
    rep["result"] = "PASS" if ok else "FAIL"
    os.makedirs(REPORTS, exist_ok=True)
    with open(os.path.join(REPORTS, f"v3_{gate}.json"), "w") as f:
        json.dump(rep, f, indent=1, default=int)
    msg = (f"{rep['result']} v3_{gate}: frames={rep['frames']} v2_records={rep['keypoints']} "
           f"valid_desc={rep['valid_descriptors']} match_records={rep['match_records']} "
           f"mismatches={rep['mismatching_frames']} cv2_mism={rep['cv2_mismatches']} "
           f"cycles={rep['sim_cycles']} wall={rep['wall_s']}s")
    if extra and "summary" in extra:
        msg += " | " + extra["summary"]
    print(msg, flush=True)
    for b in bad[:5]:
        print("   ", b["idx"], b["name"], b["shape"], b.get("inject"), b["errs"][:3], flush=True)
    for fr in (extra or {}).get("fail_reasons", [])[:5]:
        print("   ", fr, flush=True)
    return ok


def chunks(seq, n):
    return [seq[i:i + n] for i in range(0, len(seq), n)]


def rand_mcfg(rng):
    mode = int(rng.choice([0, 1, 2, 3], p=[0.3, 0.3, 0.3, 0.1]))
    ratio_en = int(rng.random() < 0.4)
    if rng.random() < 0.7:
        num, den, _ = STD_RATIOS[int(rng.integers(0, len(STD_RATIOS)))]
    else:
        num, den = int(rng.integers(0, 256)), int(rng.integers(0, 256))
    return dict(mode=mode, ratio_en=ratio_en, num=num, den=den, restart=int(rng.random() < 0.1))


# ====================================================================== synthetic sequences
FW, FH = 320, 240


def seq_homographies(kind, n, rng, fw=FW, fh=FH, bw=None, bh=None):
    """H_k: base image pixel -> frame k pixel. kind: rot / scale / homog."""
    bw = bw or fw
    bh = bh or fh
    Tb = np.array([[1, 0, -bw / 2], [0, 1, -bh / 2], [0, 0, 1]], float)
    Tf = np.array([[1, 0, fw / 2], [0, 1, fh / 2], [0, 0, 1]], float)
    th0 = rng.uniform(0, 2 * np.pi) if kind == "rot" else 0.0
    dth = np.deg2rad(rng.choice([-1, 1]) * rng.uniform(3, 6)) if kind == "rot" else \
        np.deg2rad(rng.uniform(-1.5, 1.5))
    s0 = rng.uniform(0.95, 1.1)
    ds = rng.choice([0.965, 1.035]) if kind == "scale" else rng.uniform(0.99, 1.01)
    tx, ty = rng.uniform(-2, 2, 2)
    p = rng.uniform(-6e-5, 6e-5, 2) if kind == "homog" else np.zeros(2)
    out = []
    for k in range(n):
        th, s = th0 + k * dth, s0 * ds ** k
        A = np.array([[s * np.cos(th), -s * np.sin(th), k * tx], [s * np.sin(th), s * np.cos(th), k * ty],
                      [k * p[0], k * p[1], 1.0]])
        out.append(Tf @ A @ Tb)
    return out


def make_sequence(base, kind, n, rng, fw=FW, fh=FH):
    import cv2
    H0, W0 = base.shape
    sc = 1.25 * max(fw / W0, fh / H0)
    b = cv2.resize(base, None, fx=sc, fy=sc, interpolation=cv2.INTER_AREA if sc < 1 else cv2.INTER_LINEAR)
    bh, bw = b.shape
    Hs = seq_homographies(kind, n, rng, fw, fh, bw, bh)
    frames = [cv2.warpPerspective(b, H, (fw, fh), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
              for H in Hs]
    return frames, Hs


def correct_matches(fr_prev, fr, Hp, Hc, eps=3.0):
    """(#correct, #records) of a frame's match records under the known homography prev -> cur."""
    if not fr.get("rec_beats") or fr_prev.get("kps") is None:
        return 0, 0
    Hpair = Hc @ np.linalg.inv(Hp)
    kq, kt = fr["kps"], fr_prev["kps"]
    n = ok = 0
    for b in fr["rec_beats"]:
        d = G.decode_rec(b)
        lq, xq, yq = kq[d["i"]]
        lt, xt, yt = kt[d["j1"]]
        pt = np.array([xt * 2.0 ** lt, yt * 2.0 ** lt, 1.0])
        q = Hpair @ pt
        q = q[:2] / q[2]
        n += 1
        ok += int(math.hypot(q[0] - xq * 2.0 ** lq, q[1] - yq * 2.0 ** lq) < eps)
    return ok, n


# ====================================================================== gates
def gate_e2e(nproc):
    t0 = time.time()
    bases = ds.base_images()
    pick = ["camera", "astronaut", "coffee", "chelsea", "brick", "coins", "rocket", "china", "flower",
            "page", "text", "horse", "moon", "clock", "cat", "grass", "gravel"]
    pick = [p for p in pick if p in bases]
    kinds = ["rot", "scale", "homog"]
    nfr = 4 if QUICK else 8
    seeds = (1, 2)
    tasks = []
    # every configuration runs on the SAME sequences (seed x kind), so the correct-match rates compare
    for si, seed in enumerate(seeds):
        for ki, kind in enumerate(kinds):
            rng = np.random.default_rng(1000 * seed + ki)
            nm = pick[(3 * si + ki) % len(pick)]
            frames, Hs = make_sequence(bases[nm], kind, nfr, rng)
            for ci, (cname, cfg) in enumerate(CONFIGS):
                jobs = [dict(img=f, name=f"{nm}_{kind}_{i}", t=20, nms=True, **cfg)
                        for i, f in enumerate(frames)]
                stall = (0.0, 0.0) if (ci + ki + si) % 2 == 0 else (0.2, 0.3)
                tasks.append(dict(jobs=jobs, kw=dict(seed=seed * 100 + 10 * ki + ci, in_stall=stall[0],
                                                     out_stall=stall[1]),
                                  keep_frames=True, meta=dict(config=cname, seed=seed, kind=kind, base=nm,
                                                              H=[h.tolist() for h in Hs])))
    # 640x480 sequence, back to back, no stalls: end-to-end frame rate of the integrated top
    rng = np.random.default_rng(640)
    frames, Hs = make_sequence(bases["astronaut"], "rot", 3 if QUICK else 5, rng, 640, 480)
    tasks.append(dict(jobs=[dict(img=f, name=f"astronaut_640x480_rot_{i}", t=20, nms=True, mode=2)
                            for i, f in enumerate(frames)],
                      kw=dict(seed=640), keep_frames=True,
                      meta=dict(config="crossCheck", seed=640, kind="rot", base="astronaut", big=True,
                                H=[h.tolist() for h in Hs])))
    outs = run_tasks(tasks, nproc)
    per = {}
    pair_dump = None
    big = []
    for task, o in zip(tasks, outs):
        m = o["meta"]
        Hs = [np.array(h) for h in m["H"]]
        fr = o["frames"]
        for i in range(1, len(fr)):
            okc, n = correct_matches(fr[i - 1], fr[i], Hs[i - 1], Hs[i])
            key = m["config"]
            d = per.setdefault(key, dict(pairs=0, records=0, correct=0, queries=0, per_kind={}))
            d["pairs"] += 1
            d["records"] += n
            d["correct"] += okc
            d["queries"] += fr[i]["n_q"]
            pk = d["per_kind"].setdefault(m["kind"], [0, 0])
            pk[0] += okc
            pk[1] += n
            if (pair_dump is None and m["config"] == "crossCheck" and not m.get("big") and i == 1
                    and n > 0):
                pair_dump = dict(meta=m, i=i, kq=fr[i]["kps"], kt=fr[i - 1]["kps"],
                                 recs=fr[i]["rec_beats"], H=[Hs[i - 1], Hs[i]],
                                 imgs=[task["jobs"][i - 1]["img"], task["jobs"][i]["img"]])
        if m.get("big"):
            for f in fr[1:]:
                if f.get("cycles"):
                    big.append(dict(cycles=int(f["cycles"]), valid_desc=int(f["n_q"]),
                                    train=int(f["train_desc_n"]), records=int(f["recs"])))
    for d in per.values():
        d["correct_rate"] = round(d["correct"] / max(d["records"], 1), 4)
        d["records_per_pair"] = round(d["records"] / max(d["pairs"], 1), 1)
    if pair_dump is not None:
        np.savez(os.path.join(REPORTS, "v3_e2e_pair.npz"), kq=pair_dump["kq"], kt=pair_dump["kt"],
                 recs=np.array(pair_dump["recs"], np.uint64), H0=pair_dump["H"][0], H1=pair_dump["H"][1],
                 img_train=pair_dump["imgs"][0], img_query=pair_dump["imgs"][1],
                 meta=json.dumps({k: v for k, v in pair_dump["meta"].items() if k != "H"} | {"i": pair_dump["i"]}))
    cyc = [b["cycles"] for b in big]
    fails = []
    nfr_tot = sum(len(t["jobs"]) for t in tasks)
    if not QUICK and nfr_tot < 100:
        fails.append(f"only {nfr_tot} frames")
    if set(per) != {c for c, _ in CONFIGS}:
        fails.append(f"configs without pairs: {set(c for c, _ in CONFIGS) - set(per)}")
    summ = ("correct-match rate (eps 3 px): " +
            ", ".join(f"{k} {v['correct_rate']:.3f} ({v['correct']}/{v['records']})" for k, v in per.items()) +
            f"; 640x480 cycles/frame (back to back, NLEV=2 LANES={LANES}) median {int(np.median(cyc)) if cyc else 0}")
    return summarize("e2e", outs, t0, dict(summary=summ, per_config=per, seeds=list(seeds),
                                            frames_per_sequence=nfr, frame_size=[FW, FH],
                                            big_640x480=big, fail_reasons=fails))


def gate_stalls(nproc):
    t0 = time.time()
    combos = [(0.1, 0.1), (0.5, 0.0), (0.0, 0.5), (0.5, 0.5), (0.2, 0.9), (0.9, 0.2)]
    seeds = (1, 2) if QUICK else (1, 2, 3, 4)
    n = 4 if QUICK else 8
    tasks = []
    bases = ds.base_images()
    names = sorted(bases)
    for si, s in enumerate(seeds):
        for ci, (pin, pout) in enumerate(combos):
            rng = np.random.default_rng(s * 100 + ci)
            # half of the runs: a coherent sequence (many matches), half: corpus frames (random sizes)
            if ci % 2 == 0:
                fr, _ = make_sequence(bases[names[(si * 7 + ci) % len(names)]], ["rot", "scale", "homog"][ci % 3],
                                      n, rng, 160, 120)
                fr = [(f"seq{i}", f) for i, f in enumerate(fr)]
            else:
                fr = R2.corpus(n, 3300 + 10 * si + ci, max_h=120, max_w=160, tiny_frac=0.2)
            jobs = [dict(img=im, name=nm, t=int(rng.choice([5, 10, 20, 40])), nms=bool(rng.integers(0, 2)),
                         max_kp=R2.HUGE_KP if rng.random() < 0.85 else int(rng.integers(1, 40)),
                         limit=1024 if rng.random() < 0.85 else int(rng.integers(1, 40)), **rand_mcfg(rng))
                    for nm, im in fr]
            tasks.append(dict(jobs=jobs, kw=dict(seed=s * 1000 + ci, in_stall=pin, out_stall=pout)))
    outs = run_tasks(tasks, nproc)
    summ = f"seeds={len(seeds)} stall_combos(in,out)={combos} frames/run={n}"
    return summarize("stalls", outs, t0, dict(summary=summ, combos=combos, seeds=list(seeds)))


def gate_errors(nproc):
    t0 = time.time()
    pool = R2.corpus(40, 4040, max_h=90, max_w=120, tiny_frac=0.15)
    noisy = [(f"noise_{i}", ds.procedural("noise", 40 + 3 * i, 60 + 5 * i, np.random.default_rng(i)))
             for i in range(6)]
    tasks = []
    nrep = 1 if QUICK else 2

    def decorate(jobs, rng):
        for j in jobs:
            j.update(rand_mcfg(rng))
            j["abort_flush"] = int(rng.random() < 0.5)
        return jobs
    for i, (pin, pout) in enumerate([(0.0, 0.0), (0.3, 0.3), (0.1, 0.8), (0.6, 0.1)]):
        rng = np.random.default_rng(900 + i)
        tasks.append(dict(jobs=decorate(_err_seq(rng, pool, True, nrep), rng),
                          kw=dict(seed=70 + i, in_stall=pin, out_stall=pout)))
    for i, (pin, pout, pl) in enumerate([(0.0, 0.0, pool), (0.3, 0.9, noisy), (0.0, 0.95, noisy),
                                         (0.5, 0.5, pool)]):
        rng = np.random.default_rng(700 + i)
        tasks.append(dict(jobs=decorate(_reset_seq(rng, pl, True, 1 if QUICK else 2), rng),
                          kw=dict(seed=170 + i, in_stall=pin, out_stall=pout)))
    # larger natural frames: aborted frames with many valid descriptors (prefix used / flushed)
    bases = ds.base_images()
    names = sorted(bases)
    rng = np.random.default_rng(4141)
    big = []
    for i in range(24):
        b = bases[names[i % len(names)]]
        h, w = 140, 180
        y0, x0 = int(rng.integers(0, b.shape[0] - h + 1)), int(rng.integers(0, b.shape[1] - w + 1))
        big.append((names[i % len(names)] + f"_{i}", np.ascontiguousarray(b[y0:y0 + h, x0:x0 + w])))
    for i, (pin, pout) in enumerate([(0.0, 0.0), (0.2, 0.5)]):
        rng = np.random.default_rng(950 + i)
        seq = _err_seq(rng, big, True, 1)
        tasks.append(dict(jobs=decorate(seq, rng), kw=dict(seed=90 + i, in_stall=pin, out_stall=pout)))
    outs = run_tasks(tasks, nproc)
    recs = [r for o in outs for r in o["recs"]]
    frames = [f for o in outs for f in o["frames"]]
    by = {}
    for r in recs:
        k = r.get("inject") or "none"
        by.setdefault(k, [0, 0])
        by[k][0] += 1
        by[k][1] += bool(r["errs"])
    jobs_all = [j for t in tasks for j in t["jobs"]]
    # aborted frames whose valid prefix was non-empty and used as the next train set / flushed
    n_ab_used = n_ab_flush = 0
    for t, o in zip(tasks, outs):
        for k, (j, f) in enumerate(zip(t["jobs"], o["frames"])):
            if j.get("inject") in ("eol_early", "eol_late", "eol_missing", "sof_early") and f["n_q"]:
                if k + 1 < len(t["jobs"]) and not t["jobs"][k + 1].get("restart"):
                    if j.get("abort_flush"):
                        n_ab_flush += 1
                    else:
                        n_ab_used += 1
    after = [r for r in recs if r["name"].endswith(":after")]
    fails = []
    if not QUICK and (n_ab_used < 10 or n_ab_flush < 10):
        fails.append(f"too few aborted frames with a non-empty prefix: used {n_ab_used}, flushed {n_ab_flush}")
    summ = ("per inject [n, fails]: " + json.dumps(by) +
            f" ; resync frames bit-exact={len(after)} ; aborted frames with non-empty valid prefix: used as next "
            f"train set {n_ab_used}, flushed (ABORT_FLUSH) {n_ab_flush}; restarts "
            f"{sum(1 for j in jobs_all if j.get('restart'))}")
    return summarize("errors", outs, t0, dict(summary=summ, per_inject=by, resync_frames=len(after),
                                               aborted_prefix_used=n_ab_used, aborted_prefix_flushed=n_ab_flush,
                                               fail_reasons=fails, frames_checked=len(frames)))


def gate_capacity(nproc):
    t0 = time.time()
    rng = np.random.default_rng(1024)
    tasks = []
    sizes = [(120, 200), (140, 220), (100, 180), (160, 240)]
    for s in range(2 if QUICK else 4):
        jobs = []
        for i in range(4 if QUICK else 6):
            h, w = sizes[(s + i) % len(sizes)]
            if i % 3 == 2:
                im = ds.procedural("polygons", h, w, rng)            # few descriptors: N small, M > 1024
                t = 10
            else:
                im = ds.procedural("noise", h, w, rng)
                t = 20
            jobs.append(dict(img=im, name=f"cap_{s}_{i}_{h}x{w}", t=t, nms=True, mode=(s + i) % 3,
                             ratio_en=int(i == 4), num=4, den=5))
        tasks.append(dict(jobs=jobs, kw=dict(seed=50 + s, in_stall=0.3 * (s % 2), out_stall=0.4 * (s // 2))))
    outs = run_tasks(tasks, nproc)
    frames = [f for o in outs for f in o["frames"]]
    big_q = sum(1 for f in frames if f["n_q"] > 1024)
    tovf = sum(1 for f in frames if f["ovf"][0])
    qovf = sum(1 for f in frames if f["ovf"][1])
    maxn = max((f["n_q"] for f in frames), default=0)
    fails = []
    if not QUICK and (big_q < 8 or tovf < 6 or qovf < 8):
        fails.append(f"capacity not exercised: frames with > 1024 valid desc {big_q}, t_ovf {tovf}, q_ovf {qovf}")
    summ = (f"frames with > 1024 valid descriptors={big_q} (max {maxn}); footers with t_ovf={tovf}, q_ovf={qovf}; "
            f"modes={sorted({f['cfg']['mode'] for f in frames})}")
    return summarize("capacity", outs, t0, dict(summary=summ, frames_over_1024=big_q, max_valid_desc=maxn,
                                                 t_ovf_frames=tovf, q_ovf_frames=qovf, fail_reasons=fails))


GATES = dict(e2e=gate_e2e, stalls=gate_stalls, errors=gate_errors, capacity=gate_capacity)


def main():
    global QUICK
    ap = argparse.ArgumentParser()
    ap.add_argument("gates", nargs="*", default=list(GATES))
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    ap.add_argument("--quick", action="store_true")
    a = ap.parse_args()
    QUICK = a.quick
    t0 = time.time()
    r3.build(nlev=NLEV, lanes=LANES, quiet=False)
    ok = True
    res = {}
    for g in a.gates:
        tg = time.time()
        res[g] = bool(GATES[g](a.jobs))
        res[g + "_wall_s"] = round(time.time() - tg, 1)
        ok &= res[g]
    tot = time.time() - t0
    os.makedirs(REPORTS, exist_ok=True)
    with open(os.path.join(REPORTS, "v3_regress.json"), "w") as f:
        json.dump(dict(gates=a.gates, results=res, total_wall_s=round(tot, 1), quick=QUICK,
                       jobs=a.jobs, result="PASS" if ok else "FAIL"), f, indent=1)
    print(f"{'PASS' if ok else 'FAIL'} regress_v3: gates={a.gates} total wall={tot:.0f}s", flush=True)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
