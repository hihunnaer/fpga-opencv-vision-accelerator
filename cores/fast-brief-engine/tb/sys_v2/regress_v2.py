#!/usr/bin/env python3
"""fbe_top_v2 system regression (Verilator harness tb/sys_v2/harness_v2.cpp via tb/rtl_runner_v2.py).

Gates (each prints PASS/FAIL and writes build/reports/v2_<gate>.json):
  parity    for EVERY level: RTL (x,y,score) == cv2.FastFeatureDetector on the cv2.pyrDown image
            (NMS off: (x,y) vs cv2, score vs golden), after the spec admission rule applied to the
            cv2 keypoints; and ALL per-level records + footers == fbe_golden_v2; t in
            {5,10,20,40,80} x NMS on/off, sizes 7x7..320x240 plus 640x480 frames
  rotation  rotated copies (0..345 deg step 15) of bundled images: records == golden; bin
            histogram coverage (all 32 bins must be hit); agreement of RTL bins with cv2.ORB
            angles on co-located keypoints (info)
  drops     small KP_FIFO_LIMIT / MAX_KP + natural overflow at 1024: per-level footers and
            counters == golden
  stalls    random TVALID/TREADY, 4 seeds x 6 probability pairs x 8 frames
  errors    v1 protocol error injection (abort, E footers, resync) + mid-frame resets; the next
            good frame is exact
  tiny      all sizes 7..20 squared, 1280x16, 16x1024, full 1280x1024, NLEV=2 build
  coverage  Verilator line coverage of the v2 hierarchy over a subset

Every frame is also checked for: TLAST only on the last beat, NLEV footers in level order at the
end of the frame, register readback (sums and per-level counters, ERR W1C, FRAME_CNT, DROP_TOTAL).

usage: regress_v2.py [gate ...] [--jobs N] [--quick]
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
sys.path.insert(0, os.path.join(ROOT, "tb", "sys"))
sys.path.insert(0, os.path.join(ROOT, "model"))

import rtl_runner as rr                      # noqa: E402
import rtl_runner_v2 as r2                   # noqa: E402
import fbe_golden as fg                      # noqa: E402
import fast_golden as fast                   # noqa: E402
import datasets as ds                        # noqa: E402
from fbe_golden_v2 import golden_frame_v2    # noqa: E402
from regress import ERR_CASES, _err_seq, _reset_seq, _parse_cov   # noqa: E402,F401

REPORTS = os.path.join(ROOT, "build", "reports")
HUGE_KP = (1 << 21) - 1
QUICK = False
ID_V2 = 0x46424532


# ====================================================================== helpers
@functools.lru_cache(maxsize=None)
def corpus(n, seed, max_h=240, max_w=320, tiny_frac=0.1):
    return ds.frames(n, seed=seed, max_h=max_h, max_w=max_w, tiny_frac=tiny_frac)


def job_cfg(job):
    lim = job.get("limit", 1024) & 0xFFFFFFFF
    return dict(t=int(job.get("t", 20)) & 0xFF, nms=bool(job.get("nms", True)),
                max_kp=int(job.get("max_kp", HUGE_KP)) & HUGE_KP, limit=min(max(lim, 1), 1024))


def golden_for(job, nlev):
    c = job_cfg(job)
    return golden_frame_v2(job["img"], t=c["t"], nms=c["nms"], levels=nlev, max_kp=c["max_kp"],
                           limit=c["limit"])


def ff(f):
    return r2.footer_fields_v2(f)


def lenient_parse(beats):
    """Per-level records of a possibly truncated stream (reset jobs): complete records only."""
    out = {}
    i = 0
    nf = 0
    while i < len(beats):
        b = beats[i]
        tag = b >> 60
        if tag == 0x2:
            if i + 5 > len(beats):
                break
            L = (b >> 57) & 3
            out.setdefault(L, []).append(beats[i:i + 5])
            i += 5
        elif tag in (0xE, 0xF):
            nf += 1
            i += 1
        else:
            return None, nf
    return out, nf


def gold_recs(gl):
    b = gl["beats"]
    return [b[5 * k:5 * k + 5] for k in range(len(b) // 5)]


def pyr_cv2(img, nlev):
    import cv2
    out = [img]
    for _ in range(nlev - 1):
        out.append(cv2.pyrDown(out[-1]))
    return out


def cv2_check(job, p, nlev):
    """RTL per-level keypoints vs cv2 FAST on the cv2.pyrDown image (admission applied to the cv2
    keypoints). Returns (errors, n_compared_keypoints)."""
    errs = []
    c = job_cfg(job)
    n = 0
    for lv, im in enumerate(pyr_cv2(job["img"], nlev)):
        H, W = im.shape
        cvk = fast.cv2_detect(im, c["t"], c["nms"]) if min(H, W) >= 7 else np.zeros((0, 3), np.int64)
        acc, _, _ = fg.admit(cvk, W, H, c["max_kp"], c["limit"], True, 31)
        cvk = cvk[acc]
        rk = p[lv]["kps"] if lv in p else np.zeros((0, 3), np.int64)
        n += len(rk)
        if c["nms"]:
            if not np.array_equal(rk, cvk):
                errs.append(f"L{lv} (x,y,score) != cv2: rtl {len(rk)} cv2 {len(cvk)}")
        else:
            if not np.array_equal(rk[:, :2], cvk[:, :2]):
                errs.append(f"L{lv} (x,y) != cv2 (NMS off): rtl {len(rk)} cv2 {len(cvk)}")
    return errs, n


def check_run(jobs, res, nlev, do_cv2=False):
    recs = []
    drop_total = 0
    fbase = 0
    prev_cyc = None
    for k, (job, r) in enumerate(zip(jobs, res)):
        errs = []
        cyc = r["regs"].get("CYCLE")
        dcyc = (cyc - prev_cyc) if (cyc is not None and prev_cyc is not None) else None
        prev_cyc = cyc
        inj = job.get("inject")
        beats = r["beats"]
        regs = r["regs"]
        base = dict(idx=k, name=job.get("name", ""), shape=list(job["img"].shape),
                    t=job.get("t", 20), nms=bool(job.get("nms", True)), inject=inj,
                    beats=len(beats))
        if inj in rr.RESET_INJ:
            g = golden_for(job, nlev)
            if r["tlast_idx"]:
                errs.append(f"reset job has tlast at {r['tlast_idx']}")
            lp, nf = lenient_parse(beats)
            if lp is None:
                errs.append("bad beat tag before reset")
            else:
                if nf:
                    errs.append(f"{nf} footer beats before the reset")
                for L, rl in lp.items():
                    gr = gold_recs(g[L]) if L < nlev else []
                    if rl != gr[:len(rl)]:
                        errs.append(f"L{L}: records before the reset are not a golden prefix")
            if inj == "reset_drain" and not job.get("reset_delay") and regs.get("RESET_STATE") != 3:
                errs.append(f"reset taken in ingress state {regs.get('RESET_STATE')}, not DRAIN")
            recs.append(dict(base, kps=0, reset_state=regs.get("RESET_STATE"), errs=errs[:6]))
            drop_total = 0
            fbase = k + 1
            continue
        if r["tlast_idx"] != [len(beats) - 1]:
            errs.append(f"tlast positions {r['tlast_idx']} (len {len(beats)})")
        foots = beats[-nlev:] if len(beats) >= nlev else []
        for L, f in enumerate(foots):
            if (f >> 60) not in (0xE, 0xF) or ff(f)["level"] != L:
                errs.append(f"footer block wrong at level {L}: {f:#018x}")
                break
        tags = {f >> 60 for f in foots}
        exp_err = rr.INJECT_ERR[inj] | (rr.ERR_NO_SOF if job.get("garbage_n") else 0)
        n_kp = 0
        exp = {}
        try:
            p = r2.parse_beats_v2(beats)
        except ValueError as e:
            p = None
            errs.append(f"parse: {e}")
        if p is not None and any(L >= nlev for L in p):
            errs.append(f"records/footers tagged with level >= NLEV={nlev}: {sorted(p)}")
        if inj in ("bad_w", "bad_h"):
            want = [(0xE << 60) | (L << 58) for L in range(nlev)]
            if beats != want:
                errs.append(f"bad-cfg frame beats {[hex(b) for b in beats[:6]]}")
            exp = dict(KP_DETECTED=0, KP_EMITTED=0, DROP_MAXKP=0, DROP_FIFO=0)
            for L in range(nlev):
                for q in ("DETECTED", "EMITTED", "DROP_MAXKP", "DROP_FIFO"):
                    exp[f"L{L}_{q}"] = 0
        elif p is not None:
            g = golden_for(job, nlev)
            aborted = inj not in (None, "garbage")
            if tags != ({0xE} if aborted else {0xF}):
                errs.append(f"footer tags {sorted(tags)} (aborted={aborted})")
            exp = dict(KP_DETECTED=0, KP_EMITTED=0, DROP_MAXKP=0, DROP_FIFO=0)
            for L in range(nlev):
                gl = g[L]
                q = p.get(L)
                if q is None or q["footer"] is None:
                    errs.append(f"L{L}: no footer")
                    continue
                fo = ff(q["footer"])
                if not aborted:
                    for key in ("kps", "bins", "valid", "words"):
                        if not np.array_equal(q[key], gl[key]):
                            errs.append(f"L{L} {key} != golden (rtl {len(q['kps'])} gold "
                                        f"{len(gl['kps'])})")
                            break
                    if q["footer"] != gl["footer"]:
                        errs.append(f"L{L} footer {q['footer']:#018x} != {gl['footer']:#018x}")
                    lv = dict(DETECTED=gl["detected"], EMITTED=gl["emitted"],
                              DROP_MAXKP=gl["drop_maxkp"], DROP_FIFO=gl["drop_fifo"])
                else:
                    nr = len(q["kps"])
                    if not (np.array_equal(q["kps"], gl["kps"][:nr])
                            and np.array_equal(q["bins"], gl["bins"][:nr])
                            and np.array_equal(q["valid"], gl["valid"][:nr])
                            and np.array_equal(q["words"], gl["words"][:nr])):
                        errs.append(f"L{L}: aborted body is not a golden prefix")
                    if fo["emitted"] != nr:
                        errs.append(f"L{L}: aborted footer emitted {fo['emitted']} vs {nr} records")
                    if fo["drop_maxkp"] > gl["drop_maxkp"] or fo["drop_fifo"] > gl["drop_fifo"]:
                        errs.append(f"L{L}: aborted drop counts exceed golden")
                    if regs.get(f"L{L}_DETECTED", 0) > gl["detected"]:
                        errs.append(f"L{L}: aborted DETECTED exceeds golden")
                    if regs.get(f"L{L}_DETECTED", 0) < nr + fo["drop_maxkp"] + fo["drop_fifo"]:
                        errs.append(f"L{L}: aborted DETECTED {regs.get(f'L{L}_DETECTED')} < "
                                    f"emitted + drops")
                    lv = dict(EMITTED=fo["emitted"], DROP_MAXKP=fo["drop_maxkp"],
                              DROP_FIFO=fo["drop_fifo"])
                    if f"L{L}_DETECTED" in regs:
                        lv["DETECTED"] = regs[f"L{L}_DETECTED"]
                for nm, v in lv.items():
                    exp[f"L{L}_{nm}"] = v
                    exp["KP_" + nm if nm in ("DETECTED", "EMITTED") else nm] += v
                n_kp += len(q["kps"])
            if do_cv2 and not aborted and not errs:
                e2, _ = cv2_check(job, p, nlev)
                errs += e2
        drop_total += exp.get("DROP_MAXKP", 0) + exp.get("DROP_FIFO", 0)
        exp["DROP_TOTAL"] = drop_total
        exp["FRAME_CNT"] = k + 1 - fbase
        exp["ERR"] = exp_err
        exp["ERR_P"] = exp_err & (exp_err - 1)
        exp["ERR_C"] = 0
        for nm, v in exp.items():
            if regs.get(nm) != v:
                errs.append(f"reg {nm}={regs.get(nm)} expected {v}")
        recs.append(dict(base, kps=int(n_kp), errs=errs[:6], cycles=dcyc))
    return recs


def check_init(init, nlev, max_w=1280):
    exp = dict(ID=ID_V2, CTRL=3, THRESH=20, WIDTH=640, HEIGHT=480, MAX_KP=0x1FFFFF,
               KP_FIFO_LIMIT=1024, ERR=0, FRAME_CNT=0, KP_DETECTED=0, KP_EMITTED=0,
               DROP_MAXKP=0, DROP_FIFO=0, DROP_TOTAL=0,
               INFO=(nlev << 28) | (1 << 24) | (max_w << 8) | 31, LAT=0x0707,
               UNMAPPED_70=0, UNMAPPED_FC=0, L0_DETECTED=0)
    return [f"init {k}={init.get(k)} expected {v}" for k, v in exp.items() if init.get(k) != v]


def run_task(task):
    jobs = task["jobs"]
    kw = dict(task.get("kw", {}))
    nlev = kw.get("nlev", 3)
    t0 = time.time()
    try:
        res = r2.run_frames_v2(jobs, **kw)
    except Exception as e:
        return dict(recs=[dict(idx=i, name=j.get("name", ""), shape=list(j["img"].shape),
                               inject=j.get("inject"), errs=[f"run failed: {str(e)[:400]}"],
                               beats=0, kps=0)
                          for i, j in enumerate(jobs)], cycles=0, wall=time.time() - t0,
                    extra={})
    recs = check_run(jobs, res, nlev, do_cv2=task.get("cv2", False))
    ie = check_init(res[0].get("init_regs", {}), nlev)
    if ie:
        recs[0]["errs"] = recs[0]["errs"] + ie
    extra = {}
    if task.get("want_parse"):
        extra["parsed"] = [r2.parse_beats_v2(r["beats"]) if r["tlast_idx"] else None for r in res]
    if kw.get("coverage"):
        extra["coverage_dat"] = res[0]["coverage_dat"]
    return dict(recs=recs, cycles=res[0]["stats"]["cycles"], wall=time.time() - t0, extra=extra)


def run_tasks(tasks, nproc):
    with mp.get_context("fork").Pool(nproc) as pool:
        return pool.map(run_task, tasks, chunksize=1)


def summarize(gate, outs, t0, extra=None):
    recs = [r for o in outs for r in o["recs"]]
    bad = [r for r in recs if r["errs"]]
    rep = dict(gate=gate, frames=len(recs), mismatching_frames=len(bad),
               keypoints=int(sum(r["kps"] for r in recs)),
               beats=int(sum(r["beats"] for r in recs)),
               sim_cycles=int(sum(o["cycles"] for o in outs)),
               wall_s=round(time.time() - t0, 1), failures=bad[:50])
    if extra:
        rep.update(extra)
    ok = not bad and not (extra or {}).get("fail_reasons")
    rep["result"] = "PASS" if ok else "FAIL"
    os.makedirs(REPORTS, exist_ok=True)
    with open(os.path.join(REPORTS, f"v2_{gate}.json"), "w") as f:
        json.dump(rep, f, indent=1, default=int)
    msg = (f"{rep['result']} v2_{gate}: frames={rep['frames']} records={rep['keypoints']} "
           f"beats={rep['beats']} mismatches={rep['mismatching_frames']} "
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


def level_stats(tasks, nlev=3):
    """Golden per-level record counts of all non-injected jobs (for the reports)."""
    n = [0] * nlev
    v = [0] * nlev
    for t in tasks:
        for j in t["jobs"]:
            if j.get("inject"):
                continue
            for d in golden_for(j, t.get("kw", {}).get("nlev", nlev))[:nlev]:
                n[d["level"]] += d["emitted"]
                v[d["level"]] += int(d["valid"].sum())
    return n, v


# ====================================================================== gates
T_GRID = (5, 10, 20, 40, 80)


def gate_parity(nproc):
    import cv2
    t0 = time.time()
    n_fr = 8 if QUICK else 30
    tasks = []
    k = 0
    bases = ds.base_images()
    names = sorted(bases)
    for t in T_GRID:
        for nms in (True, False):
            fr = list(corpus(n_fr, 7000 + k))
            # one 640x480 frame per setting (natural image, resized)
            b = bases[names[(3 * k) % len(names)]]
            fr.append((names[(3 * k) % len(names)] + "_640x480",
                       cv2.resize(b, (640, 480), interpolation=cv2.INTER_AREA)))
            k += 1
            jobs = [dict(img=im, name=nm, t=t, nms=nms, max_kp=HUGE_KP, limit=1024)
                    for nm, im in fr]
            for c in chunks(jobs, 16):
                tasks.append(dict(jobs=c, kw=dict(seed=len(tasks) + 1), cv2=True))
    outs = run_tasks(tasks, nproc)
    sizes = [r["shape"] for o in outs for r in o["recs"]]
    hs = [s[0] for s in sizes]
    ws = [s[1] for s in sizes]
    nl, vl = level_stats(tasks)
    # frames where the 1024-entry KP FIFO limit dropped keypoints (compared after admission)
    ndrop = sum(1 for t in tasks for j in t["jobs"]
                if any(d["drop_fifo"] for d in golden_for(j, 3)))
    # throughput of the 640x480 frames (back-to-back): cycles per frame / padded level-0 pins
    thr = []
    for o in outs:
        for r in o["recs"]:
            if r["name"].endswith("_640x480") and r.get("cycles"):
                thr.append(dict(name=r["name"], t=r["t"], nms=r["nms"], cycles=r["cycles"],
                                records=r["kps"],
                                cycles_per_pin=round(r["cycles"] / (656 * 481), 3)))
    cpp = [x["cycles_per_pin"] for x in thr]
    summ = (f"settings={len(T_GRID) * 2} frames/setting={n_fr + 1} sizes HxW {min(hs)}..{max(hs)} x "
            f"{min(ws)}..{max(ws)} records/level={nl} valid/level={vl} "
            f"frames_with_fifo_drops@1024={ndrop}; 640x480 cycles/pin min/median/max="
            f"{min(cpp, default=0):.2f}/{float(np.median(cpp)) if cpp else 0:.2f}/{max(cpp, default=0):.2f}")
    return summarize("parity", outs, t0, dict(summary=summ, throughput_640x480=thr,
                                               records_per_level=nl,
                                               valid_per_level=vl, frames_with_fifo_drops=ndrop,
                                               size_range=[min(hs), max(hs), min(ws), max(ws)]))


def rotated(img, ang):
    import cv2
    h, w = img.shape
    M = cv2.getRotationMatrix2D((w / 2, h / 2), ang, 1.0)
    return cv2.warpAffine(img, M, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)


def orb_agreement(img, t, nlev, p):
    """RTL bins vs cv2.ORB angles (nlevels=1 on each cv2.pyrDown level) at co-located kps."""
    import cv2
    n = ex = w1 = 0
    for lv, im in enumerate(pyr_cv2(img, nlev)):
        if min(im.shape) < 40 or lv not in p:
            continue
        orb = cv2.ORB_create(nfeatures=1000000, nlevels=1, edgeThreshold=31, fastThreshold=t,
                             patchSize=31)
        m = {}
        for kp in orb.detect(im, None):
            m[(int(round(kp.pt[0])), int(round(kp.pt[1])))] = int(np.floor(kp.angle / 11.25)) % 32
        q = p[lv]
        for (x, y, _), b, v in zip(q["kps"], q["bins"], q["valid"]):
            c = m.get((int(x), int(y)))
            if c is None or not v:
                continue
            d = min((b - c) % 32, (c - b) % 32)
            n += 1
            ex += int(d == 0)
            w1 += int(d <= 1)
    return n, ex, w1


def gate_rotation(nproc):
    import cv2
    t0 = time.time()
    bases = ds.base_images()
    pick = ["camera", "astronaut", "coffee", "chelsea", "brick", "coins"]
    if QUICK:
        pick = pick[:2]
    angs = list(range(0, 360, 15))
    tasks = []
    meta = []
    for i, nm in enumerate(pick):
        b = bases[nm]
        H, W = b.shape
        sc = min(1.0, 240 / min(H, W))
        b = cv2.resize(b, None, fx=sc, fy=sc, interpolation=cv2.INTER_AREA)
        H, W = b.shape
        s = min(H, W, 240)
        b = np.ascontiguousarray(b[(H - s) // 2:(H - s) // 2 + s, (W - s) // 2:(W - s) // 2 + s])
        jobs = [dict(img=rotated(b, a), name=f"{nm}_rot{a}", t=20 if i % 2 == 0 else 10,
                     nms=True) for a in angs]
        for c in chunks(jobs, 12):
            tasks.append(dict(jobs=c, kw=dict(seed=len(tasks) + 31), want_parse=True))
            meta.append(c)
    outs = run_tasks(tasks, nproc)
    hist = np.zeros(32, np.int64)
    hist_l = np.zeros((3, 32), np.int64)
    n = ex = w1 = 0
    for jobs, o in zip(meta, outs):
        for j, p in zip(jobs, o["extra"].get("parsed", [])):
            if not p:
                continue
            for lv, q in p.items():
                hb = np.bincount(q["bins"][q["valid"]], minlength=32)
                hist += hb
                hist_l[lv] += hb
            a, b_, c = orb_agreement(j["img"], j["t"], 3, p)
            n += a
            ex += b_
            w1 += c
    fails = []
    if (hist == 0).any():
        fails.append(f"bins never hit: {list(np.nonzero(hist == 0)[0])}")
    summ = (f"images={len(pick)} angles={len(angs)} valid_records={int(hist.sum())} "
            f"bins_hit={int((hist > 0).sum())}/32 (per level {[int((h > 0).sum()) for h in hist_l]}) "
            f"min_bin_count={int(hist.min())}; cv2.ORB co-located={n} same_bin="
            f"{100.0 * ex / max(n, 1):.2f}% within+-1={100.0 * w1 / max(n, 1):.2f}% (info)")
    return summarize("rotation", outs, t0, dict(summary=summ, bin_hist=hist.tolist(),
                                                 bin_hist_per_level=hist_l.tolist(),
                                                 orb_colocated=n, orb_same_bin=ex,
                                                 orb_within1=w1, fail_reasons=fails))


def gate_drops(nproc):
    t0 = time.time()
    rng = np.random.default_rng(77)
    fr = corpus(16 if QUICK else 60, 2024, tiny_frac=0.0)
    jobs = []
    for i, (nm, im) in enumerate(fr):
        mode = i % 4
        max_kp = int(rng.integers(0, 65)) if mode in (0, 2) else HUGE_KP
        limit = int(rng.integers(1, 65)) if mode in (1, 2) else 1024
        if mode == 3:
            limit = int(rng.integers(1, 8))
        jobs.append(dict(img=im, name=nm, t=int(rng.choice([5, 10, 20])),
                         nms=bool(rng.integers(0, 2)), max_kp=max_kp, limit=limit))
    tasks = [dict(jobs=c, kw=dict(seed=11 + i)) for i, c in enumerate(chunks(jobs, 15))]
    nat = []
    for i in range(2 if QUICK else 6):
        h, w = [(240, 320), (120, 640), (64, 1280)][i % 3]
        im = ds.procedural("noise" if i % 2 == 0 else "saturated", h, w, rng)
        nat.append(dict(img=im, name=f"noise_ovf_{i}", t=1, nms=False, max_kp=HUGE_KP,
                        limit=1024))
    nm, im = fr[0]
    nat.append(dict(img=im, name=nm + ":lim0", t=5, nms=False, limit=0))
    nat.append(dict(img=im, name=nm + ":lim4000", t=5, nms=False, limit=4000))
    nat.append(dict(img=im, name=nm + ":lim0x10003", t=5, nms=False, limit=0x10003))
    nat.append(dict(img=im, name=nm + ":maxkp0", t=5, nms=False, max_kp=0))
    nat.append(dict(img=im, name=nm + ":maxkp1", t=5, nms=True, max_kp=1))
    if not QUICK:
        # 18-bit drop_fifo footer saturation: 1280x1024 noise, t=1, NMS off, limit 1 (~514 k L0 drops)
        tasks.append(dict(jobs=[dict(img=ds.procedural("noise", 1024, 1280, np.random.default_rng(5)),
                                     name="sat_dfifo_1280x1024", t=1, nms=False, max_kp=HUGE_KP,
                                     limit=1)], kw=dict(seed=3)))
    tasks.append(dict(jobs=nat[:len(nat) // 2], kw=dict(seed=5)))
    tasks.append(dict(jobs=nat[len(nat) // 2:], kw=dict(seed=6, out_stall=0.3)))
    outs = run_tasks(tasks, nproc)
    nd = ndrop = nat_f = 0
    per = np.zeros((3, 2), np.int64)
    for task in tasks:
        for j in task["jobs"]:
            g = golden_for(j, 3)
            s = sum(d["drop_maxkp"] + d["drop_fifo"] for d in g)
            nd += bool(s)
            ndrop += s
            for d in g:
                per[d["level"]] += (d["drop_maxkp"], d["drop_fifo"])
            if j["name"].startswith("noise_ovf"):
                nat_f += sum(d["drop_fifo"] for d in g)
    fails = [] if nat_f else ["natural-overflow frames did not overflow the 1024-entry FIFO"]
    if not QUICK:
        gs = golden_for(tasks[-3]["jobs"][0], 3)
        if (gs[0]["footer"] >> 40) & 0x3FFFF != 0x3FFFF or gs[0]["drop_fifo"] <= 0x3FFFF:
            fails.append("saturation frame did not saturate the 18-bit drop_fifo footer field")
    if (per == 0).any():
        fails.append(f"some level/drop kind never exercised: {per.tolist()}")
    summ = (f"frames_with_drops={nd}/{sum(len(t['jobs']) for t in tasks)} total_drops={ndrop} "
            f"per_level[maxkp,fifo]={per.tolist()} natural_fifo_drops@1024={nat_f}")
    return summarize("drops", outs, t0, dict(summary=summ, frames_with_drops=nd,
                                              total_drops=ndrop, per_level=per.tolist(),
                                              natural_fifo_drops=nat_f, fail_reasons=fails))


def gate_stalls(nproc):
    t0 = time.time()
    combos = [(0.1, 0.1), (0.5, 0.0), (0.0, 0.5), (0.5, 0.5), (0.2, 0.9), (0.9, 0.2)]
    seeds = (1, 2) if QUICK else (1, 2, 3, 4)
    n = 4 if QUICK else 8
    tasks = []
    for si, s in enumerate(seeds):
        for ci, (pin, pout) in enumerate(combos):
            fr = corpus(n, 3000 + 10 * si + ci, max_h=120, max_w=160, tiny_frac=0.2)
            rng = np.random.default_rng(s * 100 + ci)
            jobs = [dict(img=im, name=nm, t=int(rng.choice([5, 10, 20, 40])),
                         nms=bool(rng.integers(0, 2)),
                         max_kp=HUGE_KP if rng.random() < 0.8 else int(rng.integers(1, 40)),
                         limit=1024 if rng.random() < 0.8 else int(rng.integers(1, 40)))
                    for nm, im in fr]
            tasks.append(dict(jobs=jobs, kw=dict(seed=s * 1000 + ci, in_stall=pin,
                                                  out_stall=pout)))
    outs = run_tasks(tasks, nproc)
    summ = f"seeds={len(seeds)} stall_combos(in,out)={combos} frames/run={n}"
    return summarize("stalls", outs, t0, dict(summary=summ, combos=combos, seeds=list(seeds)))


def gate_errors(nproc):
    t0 = time.time()
    pool = corpus(40, 4040, max_h=90, max_w=120, tiny_frac=0.15)
    noisy = [(f"noise_{i}", ds.procedural("noise", 40 + 3 * i, 60 + 5 * i,
                                          np.random.default_rng(i))) for i in range(6)]
    tasks = []
    nrep = 1 if QUICK else 2
    for i, (pin, pout) in enumerate([(0.0, 0.0), (0.3, 0.3), (0.1, 0.8), (0.6, 0.1)]):
        rng = np.random.default_rng(900 + i)
        tasks.append(dict(jobs=_err_seq(rng, pool, True, nrep),
                          kw=dict(seed=70 + i, in_stall=pin, out_stall=pout)))
    for i, (pin, pout, pl) in enumerate([(0.0, 0.0, pool), (0.3, 0.9, noisy), (0.0, 0.95, noisy),
                                         (0.5, 0.5, pool)]):
        rng = np.random.default_rng(700 + i)
        tasks.append(dict(jobs=_reset_seq(rng, pl, True, 1 if QUICK else 2),
                          kw=dict(seed=170 + i, in_stall=pin, out_stall=pout)))
    outs = run_tasks(tasks, nproc)
    recs = [r for o in outs for r in o["recs"]]
    by = {}
    for r in recs:
        k = r.get("inject") or "none"
        by.setdefault(k, [0, 0])
        by[k][0] += 1
        by[k][1] += bool(r["errs"])
    after = [r for r in recs if r["name"].endswith(":after")]
    st = sorted({(r.get("inject"), r.get("reset_state")) for r in recs
                 if r.get("inject") in rr.RESET_INJ})
    summ = ("per inject [n, fails]: " + json.dumps(by) +
            f" ; resync frames checked bit-exact={len(after)} ; (reset inject, ingress state)={st}")
    return summarize("errors", outs, t0, dict(summary=summ, per_inject=by,
                                               resync_frames=len(after),
                                               reset_states=[list(x) for x in st]))


def gate_tiny(nproc):
    import cv2
    t0 = time.time()
    rng = np.random.default_rng(1616)
    kinds = ["polygons", "noise", "saturated", "sparse_noise", "blobs"]
    tiny = []
    for h in range(7, 21):
        for w in range(7, 21):
            im = ds.procedural(kinds[(h * 21 + w) % len(kinds)], h, w, rng)
            tiny.append(dict(img=im, name=f"tiny_{h}x{w}", t=int(rng.choice([1, 5, 10, 20])),
                             nms=bool(rng.integers(0, 2)), max_kp=HUGE_KP, limit=1024))
    if QUICK:
        tiny = tiny[::7]
    tasks = []
    for c in chunks(tiny, 40):
        tasks.append(dict(jobs=c, kw=dict(seed=len(tasks) + 101), cv2=True))
    for c in chunks(tiny[::3], 33):
        tasks.append(dict(jobs=c, kw=dict(seed=len(tasks) + 201, in_stall=0.4, out_stall=0.4)))
    bases = ds.base_images()
    cam = cv2.resize(bases["camera"], (1280, 1024), interpolation=cv2.INTER_LINEAR)
    big = [dict(img=np.ascontiguousarray(cam[500:516]), name="maxw_1280x16", t=10, nms=True),
           dict(img=ds.procedural("noise", 16, 1280, rng), name="noise_1280x16", t=5, nms=False),
           dict(img=np.ascontiguousarray(cam[:, 600:616]), name="maxh_16x1024", t=10, nms=True),
           dict(img=ds.procedural("polygons", 9, 9, rng), name="mix_9x9", t=5, nms=True)]
    tasks.append(dict(jobs=big, kw=dict(seed=303, out_stall=0.2), cv2=True))
    full = [dict(img=cam, name="full_1280x1024", t=20, nms=True)]
    if not QUICK:
        full.append(dict(img=ds.procedural("polygons", 1024, 1280, rng), name="poly_1280x1024",
                         t=10, nms=False, limit=300))
    tasks.append(dict(jobs=full[:1], kw=dict(seed=304), cv2=True))
    if len(full) > 1:
        tasks.append(dict(jobs=full[1:], kw=dict(seed=305, out_stall=0.3)))
    # NLEV = 2 build: normal frames, tiny frames, stalls, errors
    f2 = corpus(12 if QUICK else 40, 2222, max_h=160, max_w=200)
    j2 = [dict(img=im, name=nm + ":l2", t=int(rng.choice([5, 10, 20])),
               nms=bool(rng.integers(0, 2)),
               max_kp=HUGE_KP if rng.random() < 0.8 else int(rng.integers(1, 30)),
               limit=1024 if rng.random() < 0.8 else int(rng.integers(1, 30)))
          for nm, im in f2]
    for c in chunks(j2, 20):
        tasks.append(dict(jobs=c, kw=dict(seed=len(tasks) + 400, nlev=2, in_stall=0.1,
                                          out_stall=0.1), cv2=True))
    tasks.append(dict(jobs=tiny[::5], kw=dict(seed=410, nlev=2), cv2=True))
    tasks.append(dict(jobs=_err_seq(np.random.default_rng(3), f2, True, 1),
                      kw=dict(seed=411, nlev=2, out_stall=0.5)))
    tasks.append(dict(jobs=[dict(img=cam, name="full_1280x1024:l2", t=20, nms=True)],
                      kw=dict(seed=412, nlev=2)))
    outs = run_tasks(tasks, nproc)
    n2 = sum(len(t["jobs"]) for t in tasks if t["kw"].get("nlev") == 2)
    summ = (f"tiny={len(tiny)} sizes(7..20)^2 (cv2-checked + stalled re-run), "
            f"big={[j['name'] for j in big + full]}, NLEV=2 frames={n2}")
    return summarize("tiny", outs, t0, dict(summary=summ))


V2_FILES = ["fbe_top_v2.sv", "fbe_v2_level.sv", "fbe_v2_regs.sv", "fbe_v2_out.sv",
            "fbe_ingress.sv", "fbe_fifo.sv", "fbe_pyrdown.sv", "fbe_lvl_raster.sv",
            "fbe_fast_nms.sv", "fbe_fast_score.sv", "fbe_fast_score_comb.sv", "fbe_fast_preg.sv",
            "fbe_linebuf.sv", "fbe_brief_linebuf.sv", "fbe_orb_desc.sv", "fbe_orb_lb.sv",
            "fbe_orb_colproc.sv", "fbe_orb_bin.sv", "fbe_orb_steer.sv"]


def gate_coverage(nproc):
    import subprocess
    t0 = time.time()
    r2.build(nlev=3, coverage=True)
    rng = np.random.default_rng(31337)
    pool = corpus(30, 5050, max_h=100, max_w=120, tiny_frac=0.2)
    tasks = []
    ckw = dict(coverage=True)
    for i in range(4):
        jobs = [dict(img=im, name=nm, t=int(rng.choice([0, 1, 10, 20, 40, 255])),
                     nms=bool(rng.integers(0, 2)),
                     max_kp=HUGE_KP if rng.random() < 0.7 else int(rng.integers(0, 20)),
                     limit=1024 if rng.random() < 0.7 else int(rng.integers(1, 20)))
                for nm, im in pool[i * 7:(i + 1) * 7]]
        erng = np.random.default_rng(i)
        jobs += _err_seq(erng, pool, True, 1)
        jobs += _reset_seq(erng, pool, True, 1)
        tasks.append(dict(jobs=jobs, kw=dict(ckw, seed=i + 1, in_stall=0.3 * (i % 3),
                                              out_stall=0.25 * i)))
    nat = [dict(img=ds.procedural("noise", 64, 400, rng), name="ovf", t=1, nms=False,
                limit=1024),
           dict(img=ds.procedural("noise", 16, 1280, rng), name="maxw", t=5, nms=False)]
    tasks.append(dict(jobs=nat, kw=dict(ckw, seed=9, out_stall=0.5)))
    outs = run_tasks(tasks, nproc)
    dats = [o["extra"].get("coverage_dat") for o in outs if o["extra"].get("coverage_dat")]
    cdir = os.path.join(ROOT, "build", "coverage_v2")
    os.makedirs(cdir, exist_ok=True)
    merged = os.path.join(cdir, "merged.dat")
    subprocess.run(["verilator_coverage", "--write", merged] + dats, check=True,
                   capture_output=True)
    ann = os.path.join(cdir, "annotated")
    subprocess.run(["verilator_coverage", "--annotate", ann, "--annotate-all",
                    "--annotate-min", "1", merged], check=True, capture_output=True, text=True)
    agg = _parse_cov(merged)
    per = {}
    lh = lt = 0
    for f, d in sorted(agg.items()):
        line = [d.get(t, [0, 0, []]) for t in ("line", "branch")]
        hit = sum(x[0] for x in line)
        tot = sum(x[1] for x in line)
        per[f] = dict(line_hit=hit, line_total=tot,
                      line_pct=round(100.0 * hit / tot, 2) if tot else None,
                      missed_lines=sorted(set(line[0][2] + line[1][2]))[:30])
        lh += hit
        lt += tot
    v2h = sum(per[f]["line_hit"] for f in per if f in V2_FILES[:4])
    v2t = sum(per[f]["line_total"] for f in per if f in V2_FILES[:4])
    pct = 100.0 * lh / max(lt, 1)
    fails = [] if pct >= 90.0 else [f"line coverage {pct:.2f}% < 90%"]
    summ = (f"line+branch coverage of the fbe_top_v2 hierarchy = {pct:.2f}% ({lh}/{lt} points) "
            f"over {len(dats)} runs; new v2 top files (top_v2, v2_level, v2_regs, v2_out) = "
            f"{100.0 * v2h / max(v2t, 1):.2f}% ({v2h}/{v2t})")
    return summarize("coverage", outs, t0, dict(summary=summ, line_coverage_pct=round(pct, 2),
                                                 v2_top_files_pct=round(100.0 * v2h / max(v2t, 1), 2),
                                                 per_file=per, fail_reasons=fails))


GATES = dict(parity=gate_parity, rotation=gate_rotation, drops=gate_drops, stalls=gate_stalls,
             errors=gate_errors, tiny=gate_tiny, coverage=gate_coverage)


def main():
    global QUICK
    ap = argparse.ArgumentParser()
    ap.add_argument("gates", nargs="*", default=list(GATES))
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    ap.add_argument("--quick", action="store_true")
    a = ap.parse_args()
    QUICK = a.quick
    t0 = time.time()
    r2.build(nlev=3, quiet=False)
    r2.build(nlev=2, quiet=False)
    ok = True
    res = {}
    for g in a.gates:
        tg = time.time()
        res[g] = bool(GATES[g](a.jobs))
        res[g + "_wall_s"] = round(time.time() - tg, 1)
        ok &= res[g]
    tot = time.time() - t0
    os.makedirs(REPORTS, exist_ok=True)
    with open(os.path.join(REPORTS, "v2_regress.json"), "w") as f:
        json.dump(dict(gates=a.gates, results=res, total_wall_s=round(tot, 1), quick=QUICK,
                       jobs=a.jobs, result="PASS" if ok else "FAIL"), f, indent=1)
    print(f"{'PASS' if ok else 'FAIL'} regress_v2: gates={a.gates} total wall={tot:.0f}s",
          flush=True)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
