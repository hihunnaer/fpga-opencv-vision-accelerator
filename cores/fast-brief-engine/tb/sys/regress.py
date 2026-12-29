#!/usr/bin/env python3
"""fbe_top system regression (Verilator harness tb/sys/harness.cpp via tb/rtl_runner.py).

Gates (each prints PASS/FAIL and writes build/reports/<gate>.json):
  parity       RTL == fbe_golden == cv2 over many frames, t x NMS grid (DESC_EN=0, plus
               a DESC_EN=1 subset compared beat-for-beat)
  descriptors  every descriptor == golden; cv2.BFMatcher(NORM_HAMMING) distances on RTL
               descriptors == golden-derived Hamming distances (image vs. warped copy)
  drops        MAX_KP / KP_FIFO_LIMIT drops (small limits + natural overflow) == admit()
  stalls       random TVALID/TREADY back-pressure, several probabilities and seeds
  errors       protocol error injection, sticky ERR + W1C, abort footer, resync
  tiny         all sizes 7..16 x 7..16, MAX_W / MAX_H frames, back-to-back config changes,
               PATCH=31 build
  coverage     Verilator line coverage over a representative subset

usage: regress.py [gate ...] [--jobs N] [--quick]
"""
import argparse
import functools
import json
import multiprocessing as mp
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "tb"))
sys.path.insert(0, os.path.join(ROOT, "model"))

import rtl_runner as rr                      # noqa: E402
import fbe_golden as fg                      # noqa: E402
import fast_golden as fast                   # noqa: E402
import brief_golden as bg                    # noqa: E402
import datasets as ds                        # noqa: E402

REPORTS = os.path.join(ROOT, "build", "reports")
HUGE_KP = (1 << 21) - 1
T_GRID = (0, 1, 5, 10, 20, 40, 80, 254, 255)
QUICK = False


# ====================================================================== helpers
@functools.lru_cache(maxsize=None)
def corpus(n, seed, max_h=240, max_w=320, tiny_frac=0.1):
    return ds.frames(n, seed=seed, max_h=max_h, max_w=max_w, tiny_frac=tiny_frac)


def golden_for(job, patch, brief_en=1):
    lim = job.get("limit", 1024) & 0xFFFFFFFF
    return fg.golden_frame(job["img"], t=job.get("t", 20), nms=job.get("nms", True),
                           desc_en=bool(job.get("desc_en", True)) and bool(brief_en),
                           max_kp=job.get("max_kp", HUGE_KP) & HUGE_KP,
                           limit=min(max(lim, 1), 1024),   # register clamps to 1..DEPTH
                           patch=patch)


def check_run(jobs, res, patch, cv2_check=False, brief_en=1):
    """Compare one run (list of jobs/results) against the golden model.
    Returns list of per-job records."""
    recs = []
    drop_total = 0
    fbase = 0                       # FRAME_CNT origin (moves after a reset job)
    for k, (job, r) in enumerate(zip(jobs, res)):
        errs = []
        inj = job.get("inject")
        desc_en = bool(job.get("desc_en", True)) and bool(brief_en)
        beats = r["beats"]
        regs = r["regs"]
        if inj in rr.RESET_INJ:
            # mid-frame reset: everything output before the reset is a golden prefix
            g = golden_for(job, patch, brief_en)
            if r["tlast_idx"]:
                errs.append(f"reset job has tlast at {r['tlast_idx']}")
            if beats != g["beats"][:len(beats)]:
                errs.append("beats before the reset are not a golden prefix")
            if inj == "reset_drain" and not job.get("reset_delay") and regs.get("RESET_STATE") != 3:
                errs.append(f"reset taken in ingress state {regs.get('RESET_STATE')}, not DRAIN")
            recs.append(dict(idx=k, name=job.get("name", ""), shape=list(job["img"].shape),
                             t=job.get("t", 20), nms=bool(job.get("nms", True)),
                             desc_en=desc_en, inject=inj, beats=len(beats), kps=0,
                             reset_state=regs.get("RESET_STATE"), errs=errs[:6]))
            drop_total = 0          # registers restart from their reset values
            fbase = k + 1
            continue
        if r["tlast_idx"] != [len(beats) - 1]:
            errs.append(f"tlast positions {r['tlast_idx']} (len {len(beats)})")
        foot = rr.footer_fields(beats[-1])
        g = golden_for(job, patch, brief_en) if inj not in ("bad_w", "bad_h") else None
        exp_err = rr.INJECT_ERR[inj] | (rr.ERR_NO_SOF if job.get("garbage_n") else 0)
        n_kp = 0
        if inj in (None, "garbage"):
            if beats != g["beats"]:
                nb = min(len(beats), len(g["beats"]))
                first = next((i for i in range(nb) if beats[i] != g["beats"][i]), nb)
                errs.append(f"beats differ: rtl {len(beats)} gold {len(g['beats'])}, first diff "
                            f"at {first}: rtl {beats[first] if first < len(beats) else None!r:} "
                            f"gold {g['beats'][first] if first < len(g['beats']) else None!r:}")
            exp = dict(KP_DETECTED=g["detected"], KP_EMITTED=g["emitted"],
                       DROP_MAXKP=g["drop_maxkp"], DROP_FIFO=g["drop_fifo"])
            n_kp = g["emitted"]
            if cv2_check:
                p = rr.parse_beats(beats, desc_en)
                cvk = fast.cv2_detect(job["img"], job.get("t", 20), job.get("nms", True))
                if job.get("nms", True):
                    if not np.array_equal(p["kps"], cvk):
                        errs.append(f"(x,y,score) != cv2: rtl {len(p['kps'])} cv2 {len(cvk)}")
                else:
                    if not np.array_equal(p["kps"][:, :2], cvk[:, :2]):
                        errs.append(f"(x,y) != cv2: rtl {len(p['kps'])} cv2 {len(cvk)}")
                    if not np.array_equal(p["kps"], g["kps"]):
                        errs.append("(x,y,score) != golden")
        elif inj in ("bad_w", "bad_h"):
            if beats != [0xE << 60]:
                errs.append(f"bad-cfg frame beats {[hex(b) for b in beats[:4]]}")
            exp = dict(KP_DETECTED=0, KP_EMITTED=0, DROP_MAXKP=0, DROP_FIFO=0)
        else:   # aborted frame: emitted beats must be a prefix of the golden stream
            if foot["tag"] != 0xE:
                errs.append(f"aborted frame footer tag {foot['tag']:#x}")
            body = beats[:-1]
            if body != g["beats"][:len(body)]:
                errs.append("aborted frame body is not a prefix of the golden stream")
            nh = len(body) // (5 if desc_en else 1)
            if foot["emitted"] != nh or len(body) % (5 if desc_en else 1):
                errs.append(f"aborted footer emitted {foot['emitted']} vs {nh} headers")
            if foot["drop_maxkp"] > g["drop_maxkp"] or foot["drop_fifo"] > g["drop_fifo"]:
                errs.append("aborted footer drop counts exceed golden")
            exp = dict(KP_EMITTED=foot["emitted"], DROP_MAXKP=foot["drop_maxkp"],
                       DROP_FIFO=foot["drop_fifo"])
            if regs.get("KP_DETECTED", 0) > g["detected"]:
                errs.append("aborted KP_DETECTED exceeds golden")
            n_kp = nh
        # footer fields vs registers
        if inj not in ("bad_w", "bad_h"):
            for nm, f in (("KP_EMITTED", "emitted"), ("DROP_MAXKP", "drop_maxkp"),
                          ("DROP_FIFO", "drop_fifo")):
                if min(regs.get(nm, -1), 0xFFFFF) != foot[f]:
                    errs.append(f"footer {f}={foot[f]} vs reg {nm}={regs.get(nm)}")
        drop_total += exp["DROP_MAXKP"] + exp["DROP_FIFO"]
        exp["DROP_TOTAL"] = drop_total
        exp["FRAME_CNT"] = k + 1 - fbase
        exp["ERR"] = exp_err
        exp["ERR_P"] = exp_err & (exp_err - 1)
        exp["ERR_C"] = 0
        for nm, v in exp.items():
            if regs.get(nm) != v:
                errs.append(f"reg {nm}={regs.get(nm)} expected {v}")
        recs.append(dict(idx=k, name=job.get("name", ""), shape=list(job["img"].shape),
                         t=job.get("t", 20), nms=bool(job.get("nms", True)), desc_en=desc_en,
                         inject=inj, beats=len(beats), kps=int(n_kp), errs=errs[:6]))
    return recs


def check_init(init, patch, max_w=1280, brief_en=1):
    exp = dict(ID=0x46424531, CTRL=3 if brief_en else 1, THRESH=20, WIDTH=640, HEIGHT=480,
               MAX_KP=0x1FFFFF,
               KP_FIFO_LIMIT=1024, ERR=0, FRAME_CNT=0, KP_DETECTED=0, KP_EMITTED=0,
               DROP_MAXKP=0, DROP_FIFO=0, DROP_TOTAL=0,
               INFO=(int(bool(brief_en)) << 24) | (max_w << 8) | patch,
               UNMAPPED_40=0, UNMAPPED_FC=0)
    errs = [f"init {k}={init.get(k)} expected {v}" for k, v in exp.items() if init.get(k) != v]
    lat = init.get("LAT", 0)
    if lat >> 16 or (lat & 0xFF) > 7:
        errs.append(f"init LAT={lat:#x} out of range")
    return errs


def run_task(task):
    """Worker: run one harness process over task['jobs'] and check against golden."""
    jobs = task["jobs"]
    kw = task.get("kw", {})
    patch = kw.get("patch", 25)
    t0 = time.time()
    try:
        res = rr.run_frames(jobs, **kw)
    except Exception as e:     # harness crash / timeout -> every job fails
        return dict(recs=[dict(idx=i, name=j.get("name", ""), shape=list(j["img"].shape),
                               errs=[f"run failed: {str(e)[:400]}"], beats=0, kps=0)
                          for i, j in enumerate(jobs)], cycles=0, wall=time.time() - t0,
                    extra={})
    be = kw.get("brief_en", 1)
    recs = check_run(jobs, res, patch, cv2_check=task.get("cv2", False), brief_en=be)
    ie = check_init(res[0].get("init_regs", {}), patch, brief_en=be)
    if ie:
        recs[0]["errs"] = recs[0]["errs"] + ie
    extra = {}
    if task.get("want_desc"):
        extra["desc"] = [rr.parse_beats(r["beats"], True) for r in res]
    if kw.get("coverage"):
        extra["coverage_dat"] = res[0]["coverage_dat"]
    extra["init_regs"] = res[0].get("init_regs", {})
    return dict(recs=recs, cycles=res[0]["stats"]["cycles"], wall=time.time() - t0, extra=extra)


def run_tasks(tasks, nproc):
    with mp.get_context("fork").Pool(nproc) as pool:
        return pool.map(run_task, tasks, chunksize=1)


def summarize(gate, outs, t0, extra=None, quiet=False):
    recs = [r for o in outs for r in o["recs"]]
    bad = [r for r in recs if r["errs"]]
    rep = dict(gate=gate, frames=len(recs), mismatching_frames=len(bad),
               keypoints=int(sum(r["kps"] for r in recs)),
               beats=int(sum(r["beats"] for r in recs)),
               sim_cycles=int(sum(o["cycles"] for o in outs)),
               wall_s=round(time.time() - t0, 1),
               failures=bad[:50])
    if extra:
        rep.update(extra)
    ok = not bad and not (extra or {}).get("fail_reasons")
    rep["result"] = "PASS" if ok else "FAIL"
    os.makedirs(REPORTS, exist_ok=True)
    with open(os.path.join(REPORTS, f"{gate}.json"), "w") as f:
        json.dump(rep, f, indent=1, default=int)
    msg = (f"{rep['result']} {gate}: frames={rep['frames']} keypoints={rep['keypoints']} "
           f"beats={rep['beats']} mismatches={rep['mismatching_frames']} "
           f"cycles={rep['sim_cycles']} wall={rep['wall_s']}s")
    if extra and "summary" in extra:
        msg += " | " + extra["summary"]
    print(msg, flush=True)
    for b in bad[:5]:
        print("   ", b["idx"], b["name"], b["shape"], b.get("inject"), b["errs"][:3])
    for fr in (extra or {}).get("fail_reasons", [])[:5]:
        print("   ", fr)
    return ok


def chunks(seq, n):
    return [seq[i:i + n] for i in range(0, len(seq), n)]


# ====================================================================== gates
def gate_parity(nproc):
    t0 = time.time()
    n_fr = 40 if QUICK else 200
    n_desc = 8 if QUICK else 40
    tasks = []
    k = 0
    for t in T_GRID:
        for nms in (True, False):
            fr = corpus(n_fr, 1000 + k)
            k += 1
            jobs = [dict(img=im, name=nm, t=t, nms=nms, desc_en=False, max_kp=HUGE_KP,
                         limit=1024) for nm, im in fr]
            for c in chunks(jobs, 50):
                tasks.append(dict(jobs=c, kw=dict(seed=len(tasks) + 1), cv2=True))
            djobs = [dict(j, desc_en=True) for j in jobs[:n_desc]]
            for c in chunks(djobs, 40):
                tasks.append(dict(jobs=c, kw=dict(seed=len(tasks) + 1)))
    outs = run_tasks(tasks, nproc)
    sizes = [r["shape"] for o in outs for r in o["recs"]]
    hs = [s[0] for s in sizes]
    ws = [s[1] for s in sizes]
    nd = sum(1 for o in outs for r in o["recs"] if r.get("desc_en"))
    summ = (f"settings={len(T_GRID) * 2} frames/setting={n_fr} (+{n_desc} DESC_EN=1) "
            f"desc_frames={nd} sizes HxW {min(hs)}..{max(hs)} x {min(ws)}..{max(ws)}")
    return summarize("parity", outs, t0, dict(summary=summ, frames_per_setting=n_fr,
                                               desc_frames_per_setting=n_desc,
                                               size_range=[min(hs), max(hs), min(ws), max(ws)]))


def _warp(img, rng):
    import cv2
    H, W = img.shape
    src = np.float32([[0, 0], [W - 1, 0], [W - 1, H - 1], [0, H - 1]])
    j = rng.uniform(-0.06, 0.06, (4, 2)) * np.array([W, H])
    M = cv2.getPerspectiveTransform(src, (src + j).astype(np.float32))
    return cv2.warpPerspective(img, M, (W, H), flags=cv2.INTER_LINEAR,
                               borderMode=cv2.BORDER_REFLECT)


def gate_descriptors(nproc):
    import cv2
    t0 = time.time()
    rng = np.random.default_rng(55)
    bases = ds.base_images()
    names = sorted(bases)
    npairs = 6 if QUICK else 24
    pairs = []
    for i in range(npairs):
        b = bases[names[i % len(names)]]
        H, W = b.shape
        sc = min(1.0, 320 / W, 240 / H) if i % 3 else min(1.0, 160 / W, 120 / H)
        b = cv2.resize(b, None, fx=sc, fy=sc, interpolation=cv2.INTER_AREA)
        pairs.append((names[i % len(names)], b, _warp(b, rng)))
    tasks = []
    for i, (nm, a, w) in enumerate(pairs):
        patch = 31 if i % 4 == 3 else 25
        jobs = [dict(img=a, name=nm, t=20, nms=True, desc_en=True),
                dict(img=w, name=nm + "_warp", t=20, nms=True, desc_en=True)]
        tasks.append(dict(jobs=jobs, kw=dict(seed=i + 1, patch=patch), want_desc=True,
                          patch=patch))
    outs = run_tasks(tasks, nproc)
    fails = []
    n_match = 0
    n_desc = 0
    dist_sum = 0
    bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
    for (nm, a, w), task, o in zip(pairs, tasks, outs):
        if "desc" not in o["extra"]:
            fails.append(f"{nm}: run failed")
            continue
        patch = task["kw"]["patch"]
        pa, pw = o["extra"]["desc"]
        ga = fg.golden_frame(a, 20, True, True, patch=patch)
        gw = fg.golden_frame(w, 20, True, True, patch=patch)
        for p, g, tag in ((pa, ga, "a"), (pw, gw, "w")):
            if not (np.array_equal(p["words"], g["words"]) and np.array_equal(p["valid"], g["valid"])):
                fails.append(f"{nm}/{tag}: descriptors differ from golden")
        da = bg.words_to_bytes(pa["words"][pa["valid"]])
        dw = bg.words_to_bytes(pw["words"][pw["valid"]])
        n_desc += len(da) + len(dw)
        if len(da) == 0 or len(dw) == 0:
            continue
        gd = bg.hamming(bg.words_to_bytes(ga["words"][ga["valid"]]),
                        bg.words_to_bytes(gw["words"][gw["valid"]]))
        ms = bf.match(da, dw)
        n_match += len(ms)
        for m in ms:
            dist_sum += m.distance
            if int(m.distance) != int(gd[m.queryIdx, m.trainIdx]):
                fails.append(f"{nm}: match {m.queryIdx}->{m.trainIdx} cv2 dist {m.distance} "
                             f"golden {gd[m.queryIdx, m.trainIdx]}")
                break
            if int(m.distance) != int(gd[m.queryIdx].min()):
                fails.append(f"{nm}: cv2 best distance != golden row minimum")
                break
    summ = (f"pairs={len(pairs)} (PATCH 25 and 31) valid_descriptors={n_desc} "
            f"cv2_matches={n_match} mean_dist={dist_sum / max(n_match, 1):.1f}")
    return summarize("descriptors", outs, t0, dict(summary=summ, pairs=len(pairs),
                                                    descriptors=n_desc, matches=n_match,
                                                    fail_reasons=fails))


def gate_drops(nproc):
    t0 = time.time()
    rng = np.random.default_rng(77)
    tasks = []
    fr = corpus(60 if not QUICK else 16, 2024, tiny_frac=0.0)
    jobs = []
    for i, (nm, im) in enumerate(fr):
        mode = i % 4
        max_kp = int(rng.integers(0, 65)) if mode in (0, 2) else HUGE_KP
        limit = int(rng.integers(1, 65)) if mode in (1, 2) else 1024
        if mode == 3:
            limit = int(rng.integers(1, 8))
        jobs.append(dict(img=im, name=nm, t=int(rng.choice([5, 10, 20])),
                         nms=bool(rng.integers(0, 2)), desc_en=bool(mode != 0 or i % 8 == 0),
                         max_kp=max_kp, limit=limit))
    for c in chunks(jobs, 15):
        tasks.append(dict(jobs=c, kw=dict(seed=len(tasks) + 11)))
    # natural overflow at limit 1024: noise, NMS off, t=1
    nat = []
    for i in range(2 if QUICK else 6):
        h, w = [(240, 320), (120, 640), (64, 1280)][i % 3]
        im = ds.procedural("noise" if i % 2 == 0 else "saturated", h, w, rng)
        nat.append(dict(img=im, name=f"noise_ovf_{i}", t=1, nms=False, desc_en=True,
                        max_kp=HUGE_KP, limit=1024))
    # KP_FIFO_LIMIT clamping (0 -> 1, 4000 -> 1024) and MAX_KP=0
    nm, im = fr[0]
    nat.append(dict(img=im, name=nm + ":lim0", t=5, nms=False, desc_en=True, limit=0))
    nat.append(dict(img=im, name=nm + ":lim4000", t=5, nms=False, desc_en=True, limit=4000))
    nat.append(dict(img=im, name=nm + ":lim0x800", t=5, nms=False, desc_en=True, limit=0x800))
    nat.append(dict(img=im, name=nm + ":lim0x10003", t=5, nms=False, desc_en=True,
                    limit=0x10003))
    nat.append(dict(img=im, name=nm + ":maxkp0", t=5, nms=False, desc_en=False, max_kp=0))
    tasks.append(dict(jobs=nat[:len(nat) // 2], kw=dict(seed=5)))
    tasks.append(dict(jobs=nat[len(nat) // 2:], kw=dict(seed=6, out_stall=0.3)))
    outs = run_tasks(tasks, nproc)
    recs = [r for o in outs for r in o["recs"]]
    # count frames that really dropped (golden)
    nd = 0
    ndrop = 0
    nfifo_nat = 0
    for task in tasks:
        for j in task["jobs"]:
            g = golden_for(j, 25)
            if g["drop_maxkp"] + g["drop_fifo"]:
                nd += 1
                ndrop += g["drop_maxkp"] + g["drop_fifo"]
            if j["name"].startswith("noise_ovf"):
                nfifo_nat += g["drop_fifo"]
    fails = []
    if nfifo_nat == 0:
        fails.append("natural-overflow frames did not overflow the 1024-entry FIFO")
    summ = (f"frames_with_drops={nd}/{len(recs)} total_drops={ndrop} "
            f"natural_fifo_drops@1024={nfifo_nat}")
    return summarize("drops", outs, t0, dict(summary=summ, frames_with_drops=nd,
                                              total_drops=ndrop, natural_fifo_drops=nfifo_nat,
                                              fail_reasons=fails))


def gate_stalls(nproc):
    t0 = time.time()
    tasks = []
    combos = [(0.1, 0.1), (0.5, 0.0), (0.0, 0.5), (0.5, 0.5), (0.2, 0.9), (0.9, 0.2), (0.7, 0.7)]
    seeds = (1, 2) if QUICK else (1, 2, 3, 4)
    n = 4 if QUICK else 10
    for si, s in enumerate(seeds):
        for ci, (pin, pout) in enumerate(combos):
            fr = corpus(n, 3000 + 10 * si + ci, max_h=100, max_w=140, tiny_frac=0.2)
            rng = np.random.default_rng(s * 100 + ci)
            jobs = [dict(img=im, name=nm, t=int(rng.choice([5, 10, 20, 40])),
                         nms=bool(rng.integers(0, 2)), desc_en=bool(rng.random() < 0.7),
                         max_kp=HUGE_KP if rng.random() < 0.8 else int(rng.integers(1, 40)),
                         limit=1024 if rng.random() < 0.8 else int(rng.integers(1, 40)))
                    for nm, im in fr]
            tasks.append(dict(jobs=jobs, kw=dict(seed=s * 1000 + ci, in_stall=pin,
                                                  out_stall=pout)))
    outs = run_tasks(tasks, nproc)
    summ = f"seeds={len(seeds)} stall_combos(in,out)={combos} frames/run={n}"
    return summarize("stalls", outs, t0, dict(summary=summ, combos=combos, seeds=list(seeds)))


ERR_CASES = [
    dict(inject="eol_early"),
    dict(inject="eol_early", inject_row=0, inject_col=0),
    dict(inject="eol_early", inject_row=-1, inject_col=-2),
    dict(inject="eol_late"),
    dict(inject="eol_late", inject_row=0),
    dict(inject="eol_missing"),
    dict(inject="eol_missing", inject_row=-1),
    dict(inject="sof_early"),
    dict(inject="sof_early", inject_row=0, inject_col=1),
    dict(inject="sof_early", inject_row=2, inject_col=0),
    dict(inject="sof_early", inject_row=-1, inject_col=-1),
    dict(inject="garbage", garbage_n=1),
    dict(inject="garbage", garbage_n=37),
    dict(inject="bad_w", bad_val=5),
    dict(inject="bad_w", bad_val=0),
    dict(inject="bad_w", bad_val=1281),
    dict(inject="bad_w", bad_val=2047),
    dict(inject="bad_h", bad_val=6),
    dict(inject="bad_h", bad_val=1025),
    dict(inject="bad_w", bad_val=3, garbage_n=4),            # two sticky bits -> W1C partial
    dict(inject="eol_late", inject_row=3, garbage_n=2),
]


def _err_seq(rng, img_pool, desc_en, nrep):
    jobs = []
    for rep in range(nrep):
        for case in ERR_CASES:
            nm, im = img_pool[int(rng.integers(len(img_pool)))]
            H, W = im.shape
            c = dict(case)
            if c.get("inject_row", 0) < 0:
                c["inject_row"] = H + c["inject_row"]
            if c.get("inject_col", 0) < 0:
                c["inject_col"] = W + c["inject_col"]
            if "inject_row" not in c:
                c["inject_row"] = int(rng.integers(0, H))
            if "inject_col" not in c and c["inject"] != "eol_late":
                c["inject_col"] = int(rng.integers(1, W - 1))
            base = dict(t=int(rng.choice([10, 20])), nms=True, desc_en=desc_en)
            # good frame before, injected frame, good frame after (resync check)
            nm0, im0 = img_pool[int(rng.integers(len(img_pool)))]
            jobs.append(dict(base, img=im0, name=nm0))
            jobs.append(dict(base, img=im, name=f"{nm}:{c['inject']}", **c))
            nm2, im2 = img_pool[int(rng.integers(len(img_pool)))]
            jobs.append(dict(base, img=im2, name=nm2 + ":after", t=int(rng.choice([5, 20])),
                             nms=bool(rng.integers(0, 2))))
    return jobs


def gate_errors(nproc):
    t0 = time.time()
    pool = corpus(40, 4040, max_h=90, max_w=120, tiny_frac=0.15)
    tasks = []
    nrep = 1 if QUICK else 2
    for i, (desc_en, pin, pout) in enumerate([(False, 0.0, 0.0), (True, 0.0, 0.0),
                                              (True, 0.3, 0.3), (False, 0.5, 0.6),
                                              (True, 0.1, 0.8), (True, 0.6, 0.1)]):
        rng = np.random.default_rng(900 + i)
        jobs = _err_seq(rng, pool, desc_en, nrep)
        tasks.append(dict(jobs=jobs, kw=dict(seed=70 + i, in_stall=pin, out_stall=pout)))
    outs = run_tasks(tasks, nproc)
    recs = [r for o in outs for r in o["recs"]]
    by = {}
    for r in recs:
        k = r.get("inject") or "none"
        by.setdefault(k, [0, 0])
        by[k][0] += 1
        by[k][1] += bool(r["errs"])
    after = [r for r in recs if r["name"].endswith(":after")]
    summ = ("per inject [n, fails]: " + json.dumps(by) +
            f" ; resync frames checked bit-exact={len(after)}")
    return summarize("errors", outs, t0, dict(summary=summ, per_inject=by,
                                               resync_frames=len(after)))


def _reset_seq(rng, pool, desc_en, nrep):
    jobs = []
    for rep in range(nrep):
        for inj in ("reset_mid_row", "reset_last_beat", "reset_drain"):
            for variant in range(2):
                nm, im = pool[int(rng.integers(len(pool)))]
                H, W = im.shape
                base = dict(t=int(rng.choice([5, 10, 20])), nms=bool(rng.integers(0, 2)),
                            desc_en=desc_en)
                nm0, im0 = pool[int(rng.integers(len(pool)))]
                jobs.append(dict(base, img=im0, name=nm0))
                j = dict(base, img=im, name=f"{nm}:{inj}", inject=inj,
                         reset_len=int(rng.integers(1, 6)),
                         reset_delay=int(rng.integers(0, 3)) if variant else 0)
                if inj == "reset_mid_row":
                    r = int(rng.integers(0, H))
                    j["reset_beat"] = r * W + (W // 2 if variant == 0 else W - 1)
                jobs.append(j)
            nm2, im2 = pool[int(rng.integers(len(pool)))]
            jobs.append(dict(base, img=im2, name=nm2 + ":after"))
    return jobs


def gate_reset(nproc):
    t0 = time.time()
    pool = corpus(40, 6060, max_h=90, max_w=120, tiny_frac=0.15)
    noisy = [(f"noise_{i}", ds.procedural("noise", 40 + 3 * i, 60 + 5 * i,
                                          np.random.default_rng(i))) for i in range(6)]
    tasks = []
    nrep = 1 if QUICK else 3
    for i, (desc_en, pin, pout, pl) in enumerate([(False, 0.0, 0.0, pool), (True, 0.0, 0.0, pool),
                                                  (True, 0.3, 0.9, noisy), (True, 0.0, 0.95, noisy),
                                                  (False, 0.5, 0.9, noisy), (True, 0.5, 0.5, pool)]):
        rng = np.random.default_rng(700 + i)
        tasks.append(dict(jobs=_reset_seq(rng, pl, desc_en, nrep),
                          kw=dict(seed=170 + i, in_stall=pin, out_stall=pout)))
    outs = run_tasks(tasks, nproc)
    recs = [r for o in outs for r in o["recs"]]
    by = {}
    for r in recs:
        k = r.get("inject") or "none"
        by.setdefault(k, [0, 0])
        by[k][0] += 1
        by[k][1] += bool(r["errs"])
    st = sorted({(r.get("inject"), r.get("reset_state")) for r in recs if r.get("inject")})
    summ = ("per inject [n, fails]: " + json.dumps(by) + f" ; (inject, ingress state at reset)="
            f"{st} ; heavy back-pressure runs out_stall 0.9/0.95")
    return summarize("reset", outs, t0, dict(summary=summ, per_inject=by,
                                              reset_states=[list(x) for x in st]))


def gate_tiny(nproc):
    t0 = time.time()
    rng = np.random.default_rng(1616)
    kinds = ["polygons", "noise", "saturated", "sparse_noise", "blobs"]
    tiny = []
    for h in range(7, 17):
        for w in range(7, 17):
            im = ds.procedural(kinds[(h * 17 + w) % len(kinds)], h, w, rng)
            tiny.append(dict(img=im, name=f"tiny_{h}x{w}", t=int(rng.choice([1, 5, 10, 20])),
                             nms=bool(rng.integers(0, 2)), desc_en=bool(rng.integers(0, 2)),
                             max_kp=HUGE_KP, limit=1024))
    if QUICK:
        tiny = tiny[::5]
    tasks = []
    # back-to-back (no sync) with config changing every frame, two stall settings
    for c in chunks(tiny, 25):
        tasks.append(dict(jobs=c, kw=dict(seed=len(tasks) + 101)))
    for c in chunks(tiny[::3], 34):
        tasks.append(dict(jobs=c, kw=dict(seed=len(tasks) + 201, in_stall=0.4, out_stall=0.4)))
    # MAX_W / MAX_H frames and mixed sizes back-to-back
    big = []
    bases = ds.base_images()
    import cv2
    cam = cv2.resize(bases["camera"], (1280, 1024), interpolation=cv2.INTER_LINEAR)
    big.append(dict(img=np.ascontiguousarray(cam[500:508]), name="maxw_1280x8", t=10,
                    nms=True, desc_en=True))
    big.append(dict(img=ds.procedural("noise", 7, 1280, rng), name="maxw_1280x7", t=5,
                    nms=False, desc_en=False))
    big.append(dict(img=np.ascontiguousarray(cam[100:140]), name="maxw_1280x40", t=10,
                    nms=True, desc_en=True))
    big.append(dict(img=ds.procedural("polygons", 9, 9, rng), name="mix_9x9", t=5, nms=True,
                    desc_en=True))
    big.append(dict(img=np.ascontiguousarray(cam[:, 600:608]), name="maxh_8x1024", t=10,
                    nms=True, desc_en=True))
    if not QUICK:
        big.append(dict(img=cam, name="full_1280x1024", t=20, nms=True, desc_en=True))
        big.append(dict(img=ds.procedural("polygons", 1024, 1280, rng), name="poly_1280x1024",
                        t=10, nms=False, desc_en=True, limit=300))
    big.append(dict(img=ds.procedural("blobs", 30, 31, rng), name="mix_30x31", t=1, nms=True,
                    desc_en=True))
    tasks.append(dict(jobs=big, kw=dict(seed=303, out_stall=0.2)))
    # PATCH=31 build
    fr31 = corpus(12 if QUICK else 40, 3131, max_h=160, max_w=200)
    j31 = [dict(img=im, name=nm + ":p31", t=int(rng.choice([10, 20])), nms=True, desc_en=True)
           for nm, im in fr31]
    for c in chunks(j31, 20):
        tasks.append(dict(jobs=c, kw=dict(seed=len(tasks) + 400, patch=31, in_stall=0.1,
                                          out_stall=0.1)))
    # BRIEF_EN=0 (FAST-only) build: DESC_EN requests are ignored, records are 1 beat
    fnb = corpus(12 if QUICK else 40, 3232, max_h=120, max_w=160)
    jnb = [dict(img=im, name=nm + ":nobrief", t=int(rng.choice([5, 10, 20])),
                nms=bool(rng.integers(0, 2)), desc_en=bool(rng.integers(0, 2)),
                max_kp=HUGE_KP if rng.random() < 0.8 else int(rng.integers(1, 30)))
           for nm, im in fnb]
    jnb_err = _err_seq(np.random.default_rng(3), fnb, True, 1)
    tasks.append(dict(jobs=jnb, kw=dict(seed=501, brief_en=0, in_stall=0.2, out_stall=0.3)))
    tasks.append(dict(jobs=jnb_err, kw=dict(seed=502, brief_en=0, out_stall=0.5)))
    outs = run_tasks(tasks, nproc)
    summ = (f"tiny={len(tiny)} sizes(7..16)^2, big frames={[j['name'] for j in big]}, "
            f"patch31 frames={len(j31)}, BRIEF_EN=0 frames={len(jnb) + len(jnb_err)}")
    return summarize("tiny", outs, t0, dict(summary=summ))


def _parse_cov(dat):
    """Per-file, per-type (line/branch/toggle/user) point counts from a coverage.dat."""
    import re
    pat = re.compile(r"^C '(.*)' (\d+)$")
    agg = {}
    for line in open(dat, errors="replace"):
        m = pat.match(line.rstrip("\n"))
        if not m:
            continue
        kv = dict(x.split("\x02", 1) for x in m.group(1).split("\x01") if "\x02" in x)
        f = os.path.basename(kv.get("f", "?"))
        typ = kv.get("page", "?/").split("/")[0].replace("v_", "")
        a = agg.setdefault(f, {}).setdefault(typ, [0, 0, []])
        a[1] += 1
        if int(m.group(2)) > 0:
            a[0] += 1
        elif typ != "toggle" and len(a[2]) < 30:
            a[2].append(int(kv.get("l", 0)))
    return agg


def gate_coverage(nproc):
    import subprocess
    t0 = time.time()
    rr.build(patch=25, coverage=True, toggle=True)
    rr.build(patch=31, coverage=True, toggle=True)
    rr.build(patch=25, coverage=True, toggle=True, brief_en=0)
    rng = np.random.default_rng(31337)
    pool = corpus(30, 5050, max_h=80, max_w=100, tiny_frac=0.2)
    tasks = []
    ckw = dict(coverage=True, toggle=True)
    for i in range(4):
        jobs = [dict(img=im, name=nm, t=int(rng.choice([0, 1, 10, 20, 40, 255])),
                     nms=bool(rng.integers(0, 2)), desc_en=bool(rng.integers(0, 2)),
                     max_kp=HUGE_KP if rng.random() < 0.7 else int(rng.integers(0, 20)),
                     limit=1024 if rng.random() < 0.7 else int(rng.integers(1, 20)))
                for nm, im in pool[i * 7:(i + 1) * 7]]
        erng = np.random.default_rng(i)
        jobs += _err_seq(erng, pool, bool(i % 2), 1)
        jobs += _reset_seq(erng, pool, bool(i % 2), 1)
        tasks.append(dict(jobs=jobs, kw=dict(ckw, seed=i + 1, in_stall=0.3 * (i % 3),
                                              out_stall=0.25 * i, patch=31 if i == 3 else 25)))
    nat = [dict(img=ds.procedural("noise", 64, 400, rng), name="ovf", t=1, nms=False,
                desc_en=True, limit=1024),
           dict(img=ds.procedural("noise", 7, 1280, rng), name="maxw", t=5, nms=False,
                desc_en=False)]
    tasks.append(dict(jobs=nat, kw=dict(ckw, seed=9, out_stall=0.5)))
    nb = [dict(img=im, name=nm + ":nobrief", t=10, nms=True, desc_en=True) for nm, im in pool[:6]]
    nb += _err_seq(np.random.default_rng(8), pool, True, 1)[:12]
    tasks.append(dict(jobs=nb, kw=dict(ckw, seed=10, brief_en=0, out_stall=0.6)))
    outs = run_tasks(tasks, nproc)
    dats = [o["extra"].get("coverage_dat") for o in outs if o["extra"].get("coverage_dat")]
    cdir = os.path.join(ROOT, "build", "coverage")
    os.makedirs(cdir, exist_ok=True)
    merged = os.path.join(cdir, "merged.dat")
    subprocess.run(["verilator_coverage", "--write", merged] + dats, check=True,
                   capture_output=True)
    ann = os.path.join(cdir, "annotated")
    subprocess.run(["rm", "-rf", ann])
    subprocess.run(["verilator_coverage", "--annotate", ann, "--annotate-all",
                    "--annotate-min", "1", merged], check=True, capture_output=True, text=True)
    agg = _parse_cov(merged)
    per = {}
    lh = lt = 0
    th = tt = 0
    for f, d in sorted(agg.items()):
        line = [d.get(t, [0, 0, []]) for t in ("line", "branch")]
        hit = sum(x[0] for x in line)
        tot = sum(x[1] for x in line)
        tog = d.get("toggle", [0, 0, []])
        per[f] = dict(line_hit=hit, line_total=tot,
                      line_pct=round(100.0 * hit / tot, 2) if tot else None,
                      missed_lines=sorted(set(line[0][2] + line[1][2]))[:30],
                      toggle_hit=tog[0], toggle_total=tog[1],
                      toggle_pct=round(100.0 * tog[0] / tog[1], 2) if tog[1] else None)
        lh += hit
        lt += tot
        th += tog[0]
        tt += tog[1]
    for f in sorted(os.listdir(os.path.join(ROOT, "rtl"))):
        if f.endswith(".sv") and f not in per:
            per[f] = dict(note="not instantiated in the fbe_top hierarchy: no coverage points")
        elif f.endswith(".sv") and not per[f].get("line_total"):
            per[f]["note"] = ("no line/branch coverage points (pure assign / generate logic); "
                              "see toggle numbers")
    pct = 100.0 * lh / max(lt, 1)
    fails = [] if pct >= 95.0 else [f"line coverage {pct:.2f}% < 95%"]
    fs = {f: per[f].get("toggle_pct") for f in per if f.startswith("fbe_fast_score")}
    summ = (f"line+branch coverage rtl/ = {pct:.2f}% ({lh}/{lt} points), toggle = "
            f"{100.0 * th / max(tt, 1):.2f}% ({th}/{tt}) over {len(dats)} runs; "
            f"fbe_fast_score* toggle % = {fs}")
    return summarize("coverage", outs, t0, dict(summary=summ, line_coverage_pct=round(pct, 2),
                                                 toggle_coverage_pct=round(100.0 * th / max(tt, 1), 2),
                                                 per_file=per, fail_reasons=fails))


GATES = dict(parity=gate_parity, descriptors=gate_descriptors, drops=gate_drops,
             stalls=gate_stalls, errors=gate_errors, reset=gate_reset, tiny=gate_tiny,
             coverage=gate_coverage)


def main():
    global QUICK
    ap = argparse.ArgumentParser()
    ap.add_argument("gates", nargs="*", default=list(GATES))
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    ap.add_argument("--quick", action="store_true")
    a = ap.parse_args()
    QUICK = a.quick
    t0 = time.time()
    rr.build(patch=25, quiet=False)
    rr.build(patch=31, quiet=False)
    rr.build(patch=25, brief_en=0, quiet=False)
    ok = True
    for g in a.gates:
        ok &= GATES[g](a.jobs)
    print(f"{'PASS' if ok else 'FAIL'} regress: gates={a.gates} total wall={time.time() - t0:.0f}s",
          flush=True)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
