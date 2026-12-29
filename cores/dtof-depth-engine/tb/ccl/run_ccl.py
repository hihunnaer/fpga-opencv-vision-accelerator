#!/usr/bin/env python3
"""CCL chain demo regression (stretch 5): RTL (Verilator) vs golden/ccl_ref.py, bit-exact.

  run_ccl.py --harness H [--harness-eng HE] --data build/data --out build/ccl --seeds 0,1,2
             --report reports/bitexact_ccl.md --json reports/json/ccl_bitexact.json

Stimuli (build/ccl/stim/*.bin + .cfg + golden .exp.txt):
  scen_<set>  : the scenario depth frames (build/data/<set>/*.exp, the engine's golden depth words, bit-exact
                with the RTL engine by criterion A2) x 4 threshold / min-area settings
  rand_<k>    : random + adversarial masks (tb/ccl/shapes.py), half as exact masks, half as random depth
                words around random thresholds (conf == th, depth == th, +-1 boundaries)
  directed    : stream-level corners (pixels before SOF, early SOF = truncated frame, lines longer than
                MAX_W, uneven lines, cfg_h = 0, lines after the frame end, 255 / 256 isolated pixels)
Engine path (--harness-eng): photons -> dtof_ccl_chain -> boxes on a few headline / emerge cases; the
depth words seen inside the chain must equal the engine golden (.exp) and the boxes the CCL golden.
"""
import argparse
import concurrent.futures as cf
import json
import os
import subprocess
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "golden"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ccl_ref  # noqa: E402
import shapes   # noqa: E402

MAX_W, MAX_H, MAX_L = 64, 64, 255          # must match mk/ccl.mk (-G of the harness build)
TH_CFGS = [(16, 4000, 1), (32, 6000, 4), (8, 12000, 2), (0, 65535, 1)]   # (conf_th, depth_th, min_area)
SCEN_SETS = ["headline", "emerge", "bulk", "crlb", "pileup", "multiframe"]


def pack(beats):
    a = np.zeros(len(beats), dtype=np.uint64)
    for i, (w, u, l) in enumerate(beats):
        a[i] = int(w) | (int(u) << 32) | (int(l) << 33)
    return a


def write_stim(d, name, beats, cfg, meta, params=(MAX_W, MAX_H, MAX_L)):
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, name)
    pack(beats).tofile(p + ".bin")
    with open(p + ".cfg", "w") as f:
        for h, m, c, t in cfg:
            f.write(f"{h} {m} {c} {t}\n")
    recs = ccl_ref.run_stream(beats, cfg, *params)
    with open(p + ".exp.txt", "w") as f:
        for w, u, l in recs:
            f.write(f"{w:016x} {u} {l}\n")
    meta = dict(meta, name=name, beats=len(beats), records=len(recs))
    tr = [ccl_ref.decode(r) for r in recs if r[0] >> 63]
    meta.update(frames=len(tr), boxes=len(recs) - len(tr), ovf_frames=sum(t["ovf"] for t in tr),
                trunc_frames=sum(t["trunc"] for t in tr), wide_frames=sum(t["wide"] for t in tr),
                tall_frames=sum(t["tall"] for t in tr), sat_boxes=sum(1 for r in recs if not r[0] >> 63
                                                                    and (r[0] >> 48) & 0x7FFF == 0x7FFF),
                max_labels_used=max([t["nlab"] for t in tr] or [0]))
    return meta


# ---------------------------------------------------------------------------------------- stimuli
def gen_scenario(data, d):
    man = json.load(open(os.path.join(data, "manifest.json")))
    metas = []
    for s in SCEN_SETS:
        beats, cfg = [], []
        for c in [c for c in man["cases"] if c["set"] == s]:
            exp = np.fromfile(os.path.join(ROOT, c["prefix"] + ".exp"), dtype="<u8")
            fi = json.load(open(os.path.join(ROOT, c["prefix"] + ".meta.json")))["frame_info"]
            words = [(int(w) & 0xFFFFFFFF, (int(w) >> 32) & 1, (int(w) >> 33) & 1) for w in exp]
            for ct, dt_, ma in TH_CFGS:
                beats += words
                cfg += [(f["H"], ma, ct, dt_) for f in fi]
        metas.append(write_stim(d, f"scen_{s}", beats, cfg, dict(category="scenario", set=s)))
    return metas


def word_stream(mask, rng, cth, dth):
    """Random depth words whose threshold result is `mask` (boundary values favoured)."""
    H, W = mask.shape
    out = []
    for y in range(H):
        for x in range(W):
            if mask[y, x]:
                c = cth if rng.random() < 0.3 else int(rng.integers(cth, 256))
                dd = dth if rng.random() < 0.3 else int(rng.integers(0, dth + 1))
                w = (1 << 31) | (c << 16) | dd | (int(rng.integers(0, 128)) << 24 if rng.random() < 0.1 else 0)
            else:
                opts = ["inv"] + (["conf"] if cth > 0 else []) + (["depth"] if dth < 65535 else [])
                o = opts[int(rng.integers(0, len(opts)))]
                c, dd, v = int(rng.integers(0, 256)), int(rng.integers(0, 65536)), 1
                if o == "inv":
                    v = 0
                elif o == "conf":
                    c = cth - 1 if rng.random() < 0.5 else int(rng.integers(0, cth))
                else:
                    dd = dth + 1 if rng.random() < 0.5 else int(rng.integers(dth + 1, 65536))
                w = (v << 31) | (c << 16) | dd
            out.append((w, int(x == 0 and y == 0), int(x == W - 1)))
    return out


def gen_random(d, n_files, per_file, seed):
    rng = np.random.default_rng(seed)
    metas, kinds_all = [], {}
    for k in range(n_files):
        beats, cfg, kinds = [], [], {}
        for _ in range(per_file):
            kind, m = shapes.random_mask(rng, MAX_W, MAX_H)
            kinds[kind] = kinds.get(kind, 0) + 1
            H = m.shape[0]
            mina = [1, 1, 1, 2, 3, 5, 10][int(rng.integers(0, 7))]
            if rng.random() < 0.5:
                beats += ccl_ref.mask_beats(m)
                cfg.append((H, mina, 0, 0xFFFF))
            else:
                cth, dth = int(rng.integers(0, 256)), int(rng.integers(0, 65536))
                beats += word_stream(m, rng, cth, dth)
                cfg.append((H, mina, cth, dth))
        for kk, v in kinds.items():
            kinds_all[kk] = kinds_all.get(kk, 0) + v
        metas.append(write_stim(d, f"rand_{k:02d}", beats, cfg, dict(category="random", kinds=kinds)))
    return metas, kinds_all


def gen_directed(d, seed):
    rng = np.random.default_rng(seed)
    beats, cfg = [], []
    F = 0x80FF0000

    def frame(m, h=None, mina=1, sof=True, line_lens=None):
        H, W = m.shape
        for y in range(H):
            n = W if line_lens is None else line_lens[y]
            for x in range(n):
                v = m[y, x] if x < W else int(rng.random() < 0.5)
                beats.append((F if v else 0, int(sof and x == 0 and y == 0), int(x == n - 1)))
        cfg.append((H if h is None else h, mina, 0, 0xFFFF))

    beats += [(F, 0, int(i % 5 == 4)) for i in range(23)]                 # pixels before the first SOF
    frame(shapes.blobs(20, 30, rng))
    m = shapes.u_shape(30, 40, 3)                                         # early SOF: cut after 17.5 lines
    beats += [(F if m[y, x] else 0, int(x == 0 and y == 0), int(x == 39)) for y in range(17) for x in range(40)]
    beats += [(F if m[17, x] else 0, 0, 0) for x in range(20)]
    cfg.append((30, 1, 0, 0xFFFF))
    frame(shapes.spiral(16, 16))
    wide = (rng.random((12, 80)) < 0.4).astype(np.int64)                  # lines longer than MAX_W
    frame(wide)
    frame(np.ones((10, 70), np.int64))
    uneven = (rng.random((20, 64)) < 0.5).astype(np.int64)                # uneven line lengths
    frame(uneven, line_lens=[int(rng.integers(1, 65)) for _ in range(20)])
    frame(np.ones((20, 64), np.int64), line_lens=[64 - 3 * y for y in range(20)])
    frame(np.ones((20, 64), np.int64), line_lens=[2 + 3 * y for y in range(20)])
    frame((rng.random((64, 64)) < 0.3).astype(np.int64), h=0)             # cfg_h = 0 -> MAX_H
    frame(shapes.comb(10, 20), h=6)                                       # lines 6..9 after the frame end
    beats += [(F, 0, int(i % 7 == 6)) for i in range(21)]                 # more out-of-frame pixels
    iso = np.zeros((64, 64), np.int64)                                    # exactly 255 / 256 / 300 labels
    pts = [(y, x) for y in range(0, 64, 2) for x in range(0, 64, 2)]
    for n in (255, 256, 300):
        mm = iso.copy()
        for (y, x) in pts[:n]:
            mm[y, x] = 1
        frame(mm)
    frame(shapes.dots(64, 64, 2), mina=1)                                 # overflow mid-frame, then merges
    ov = shapes.dots(64, 64, 2)
    ov[40:, :] = 1
    frame(ov)
    frame(np.ones((1, 2), np.int64))                                      # 1-line frames
    frame(np.ones((1, 64), np.int64), mina=65)                            # filtered by min_area
    frame(np.zeros((64, 64), np.int64))
    frame(np.ones((64, 64), np.int64), mina=4096)
    frame(np.ones((64, 64), np.int64), mina=4097)
    beats.append((F, 1, 1))                                               # 1x1 frame with h = 1
    cfg.append((1, 1, 0, 0xFFFF))
    beats.append((0, 1, 1))
    cfg.append((1, 1, 0, 0xFFFF))
    for k in range(3):                                                    # back-to-back SOFs (truncation chain)
        beats.append((F, 1, 0))
        cfg.append((5, 1, 0, 0xFFFF))
    frame(shapes.checker(8, 8))
    # review fixes (C6-C9): UR of a line's last pixel when the previous line is longer
    for lines in ([[0, 1], [1]], [[0, 0, 1], [0, 1]], [[1, 0, 1, 1], [0, 1], [1, 0, 0, 1]], [[0] * 63 + [1], [0] * 62 + [1]]):
        bl = ccl_ref.lines_beats(lines)
        beats.extend(bl)
        cfg.append((len(lines), 1, 0, 0xFFFF))
    m = np.zeros((70, 20), np.int64)                                      # cfg_h > MAX_H: too_tall, rows >= 64 out of frame
    m[60:70, 3:6] = 1
    m[2, 2] = 1
    frame(m, h=70)
    frame(np.ones((5, 5), np.int64), h=65)
    for mina in (4096, 4097, 8191, 8192, 8193, 12289, 16385, 32769, 65535):   # min_area >= 2^CW (= 8192) saturates
        frame(np.ones((64, 64), np.int64), mina=mina)
        frame(shapes.blobs(64, 64, rng), mina=mina)
    for n in (127, 128, 129, 130, 200, 260):                              # column counter saturation (lines >= 128)
        mm = np.zeros((6, n), np.int64)
        mm[:, n - 3:] = 1                                                  # aliases of columns n-3.. (mod 128)
        mm[1, 1] = 1
        mm[3, 60:64] = 1
        frame(mm)
    return [write_stim(d, "directed", beats, cfg, dict(category="directed"))]


def gen_big(d):
    """Count saturation (15-bit field) needs > 32767 pixels: own build MAX_W 256, MAX_H 160 (CW = 16)."""
    BW, BH, BL = 256, 160, 255
    beats, cfg = [], []
    for H, W, mina in ((160, 256, 1), (128, 256, 1), (160, 205, 1), (150, 200, 32767), (160, 256, 32768),
                       (160, 256, 40960), (160, 256, 40961), (160, 256, 65535)):
        beats += ccl_ref.mask_beats(np.ones((H, W), np.int64))
        cfg.append((H, mina, 0, 0xFFFF))
    rng = np.random.default_rng(11)
    for _ in range(4):
        m = (rng.random((160, 256)) < 0.6).astype(np.int64)
        beats += ccl_ref.mask_beats(m)
        cfg.append((160, 1, 0, 0xFFFF))
    return [write_stim(d, "big_sat", beats, cfg, dict(category="big", params=[BW, BH, BL]), (BW, BH, BL))]


# ---------------------------------------------------------------------------------------- running
def run_one(harness, stim, seed, outdir):
    out = os.path.join(outdir, f"{os.path.basename(stim)}.s{seed}.txt")
    st = os.path.join(outdir, f"{os.path.basename(stim)}.s{seed}.json")
    r = subprocess.run([harness, "--in", stim + ".bin", "--cfg", stim + ".cfg", "--out", out, "--seed", str(seed),
                        "--stats", st], capture_output=True, text=True, timeout=300)
    exp = open(stim + ".exp.txt").read().split("\n")
    got = open(out).read().split("\n") if os.path.exists(out) else []
    mism = sum(1 for a, b in zip(exp, got) if a != b) + abs(len(exp) - len(got))
    stats = json.load(open(st)) if os.path.exists(st) else {}
    return dict(stim=os.path.basename(stim), seed=seed, rc=r.returncode, mismatches=mism,
                violations=stats.get("violations", -1), cycles=stats.get("cycles"),
                max_input_stall=stats.get("max_input_stall"), max_pixel_period=stats.get("max_pixel_period"), err=r.stderr[-500:])


def run_set(harness, stims, seeds, outdir, jobs=4):
    os.makedirs(outdir, exist_ok=True)
    with cf.ThreadPoolExecutor(jobs) as ex:
        futs = [ex.submit(run_one, harness, s, sd, outdir) for s in stims for sd in seeds]
        return [f.result() for f in futs]


def run_engine(harness, data, outdir, seeds):
    man = json.load(open(os.path.join(data, "manifest.json")))
    pick = [c for c in man["cases"] if c["set"] in ("headline", "emerge", "multiframe")]
    os.makedirs(outdir, exist_ok=True)
    with cf.ThreadPoolExecutor(4) as ex:
        return [r for f in [ex.submit(_eng_case, harness, c, outdir, seeds) for c in pick] for r in f.result()]


def _eng_case(harness, c, outdir, seeds):
    res = []
    if True:
        pre = os.path.join(ROOT, c["prefix"])
        ct, dt_, ma = 16, 6000, 4
        cfgp = os.path.join(outdir, c["name"] + ".cfg")
        fi = json.load(open(pre + ".meta.json"))["frame_info"]
        fcfg = [(f["H"], ma, ct, dt_) for f in fi]          # cfg_h = each frame's H (engine H register)
        open(cfgp, "w").write("".join(f"{h} {m} {a} {b}\n" for h, m, a, b in fcfg))
        exp = np.fromfile(pre + ".exp", dtype="<u8")
        words = [(int(w) & 0xFFFFFFFF, (int(w) >> 32) & 1, (int(w) >> 33) & 1) for w in exp]
        recs = ccl_ref.run_stream(words, fcfg, MAX_W, MAX_H, MAX_L)
        trl = [ccl_ref.decode(r) for r in recs if r[0] >> 63]
        for sd in seeds:
            out = os.path.join(outdir, f"{c['name']}.s{sd}.txt")
            dep = os.path.join(outdir, f"{c['name']}.s{sd}.dep")
            t0 = time.time()
            stp = os.path.join(outdir, f"{c['name']}.s{sd}.json")
            r = subprocess.run([harness, "--evt", pre + ".evt", "--regs", pre + ".regs", "--cfg", cfgp, "--out", out,
                                "--depth-out", dep, "--seed", str(sd), "--drain", "60000", "--stats", stp],
                               capture_output=True, text=True, timeout=900)
            st = json.load(open(stp)) if os.path.exists(stp) else {}
            got = [ln.split() for ln in open(out).read().split("\n") if ln]
            gotr = [(int(a, 16), int(u), int(l)) for a, u, l in got]
            depw = np.fromfile(dep, dtype="<u8") if os.path.exists(dep) else np.zeros(0, np.uint64)
            res.append(dict(case=c["name"], seed=sd, rc=r.returncode, depth_words=int(len(depw)),
                            depth_match=bool(len(depw) == len(exp) and np.array_equal(depw, exp)),
                            records=len(recs), boxes=len(recs) - len(trl), box_match=gotr == recs,
                            frames=len(fi), packets=sum(1 for g in gotr if g[2]),
                            on_time=(sum(1 for g in gotr if g[2]) == len(fi) and not any(t["trunc"] for t in trl)),
                            max_pkt_latency=st.get("max_pkt_latency"), set=c["set"],
                            secs=round(time.time() - t0, 1), err=r.stderr[-300:]))
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--harness", required=True)
    ap.add_argument("--harness-eng")
    ap.add_argument("--harness-big")
    ap.add_argument("--data", default=os.path.join(ROOT, "build", "data"))
    ap.add_argument("--out", default=os.path.join(ROOT, "build", "ccl"))
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--rand-files", type=int, default=8)
    ap.add_argument("--rand-per-file", type=int, default=250)
    ap.add_argument("--report", default=os.path.join(ROOT, "reports", "bitexact_ccl.md"))
    ap.add_argument("--json", default=os.path.join(ROOT, "reports", "json", "ccl_bitexact.json"))
    a = ap.parse_args()
    seeds = [int(s) for s in a.seeds.split(",")]
    sd = os.path.join(a.out, "stim")
    t0 = time.time()
    metas = gen_scenario(a.data, sd) + gen_directed(sd, 5)
    rm, kinds = gen_random(sd, a.rand_files, a.rand_per_file, 2026)
    metas += rm
    big = gen_big(sd) if a.harness_big else []
    json.dump(metas, open(os.path.join(sd, "manifest.json"), "w"), indent=1)
    t_gen = time.time() - t0

    # golden vs scipy cross-check on exact masks (well-formed, no overflow)
    rng = np.random.default_rng(7)
    xc_frames = xc_bad = 0
    for _ in range(600):
        kind, m = shapes.random_mask(rng, MAX_W, MAX_H)
        mina = int(rng.integers(1, 6))
        b, trl = ccl_ref.label_frame(m, MAX_L, mina, MAX_W)
        if trl["ovf"]:
            continue
        s, n = ccl_ref.scipy_boxes(m, mina)
        xc_frames += 1
        xc_bad += int(b != s or trl["ncomp"] != n)
    # ... and on uneven / too-wide lines (zero-padded rectangle cropped to MAX_W; independent of RTL choices)
    xu_frames = xu_bad = 0
    for _ in range(600):
        H = int(rng.integers(1, 24))
        dens = rng.random()
        lines = [[int(v) for v in (rng.random(int(rng.integers(1, MAX_W + 12))) < dens)] for _ in range(H)]
        recs = ccl_ref.run_stream(ccl_ref.lines_beats(lines), [(H, 1, 0, 0xFFFF)], MAX_W, MAX_H, MAX_L)
        d = [ccl_ref.decode(r) for r in recs]
        if d[-1]["ovf"]:
            continue
        sb, n = ccl_ref.scipy_lines(lines, MAX_W)
        xu_frames += 1
        xu_bad += int([(x["xmin"], x["xmax"], x["ymin"], x["ymax"], x["count"]) for x in d[:-1]] != sb or d[-1]["ncomp"] != n)

    t1 = time.time()
    res = run_set(a.harness, [os.path.join(sd, m["name"]) for m in metas], seeds, os.path.join(a.out, "run"))
    if big:
        res += run_set(a.harness_big, [os.path.join(sd, m["name"]) for m in big], seeds, os.path.join(a.out, "run"))
    metas += big
    t_run = time.time() - t1
    eng = run_engine(a.harness_eng, a.data, os.path.join(a.out, "eng"), [0, 1]) if a.harness_eng else []

    by = {m["name"]: m for m in metas}
    cats = {}
    for m in metas:
        c = cats.setdefault(m["category"], dict(stimuli=0, frames=0, boxes=0, ovf_frames=0, trunc_frames=0,
                                                wide_frames=0, tall_frames=0, sat_boxes=0, mismatches=0, violations=0,
                                                failures=0, runs=0, max_input_stall=0,
                                                max_pixel_period_s0=0))
        c["stimuli"] += 1
        for k in ("frames", "boxes", "ovf_frames", "trunc_frames", "wide_frames", "tall_frames", "sat_boxes"):
            c[k] += m[k]
    for r in res:
        c = cats[by[r["stim"]]["category"]]
        c["runs"] += 1
        c["mismatches"] += r["mismatches"]
        c["violations"] += max(r["violations"], 0)
        c["failures"] += int(r["rc"] != 0 or r["violations"] < 0)
        c["max_input_stall"] = max(c["max_input_stall"], r.get("max_input_stall") or 0)
        if r["seed"] == 0:
            c["max_pixel_period_s0"] = max(c["max_pixel_period_s0"], r.get("max_pixel_period") or 0)
    tot_mis = sum(r["mismatches"] for r in res)
    tot_viol = sum(max(r["violations"], 0) for r in res)
    tot_fail = sum(int(r["rc"] != 0 or r["violations"] < 0) for r in res)
    frames = sum(m["frames"] for m in metas)
    eng_ok = all(e["rc"] == 0 and e["depth_match"] and e["box_match"] and e["on_time"] for e in eng) and len(eng) > 0
    runs_ok = len(res) > 0 and len(res) == len(metas) * len(seeds) and all(c["runs"] == c["stimuli"] * len(seeds)
                                                                         for c in cats.values())
    out = dict(generated_unix=time.time(), seeds=seeds, params=dict(MAX_W=MAX_W, MAX_H=MAX_H, MAX_LABELS=MAX_L),
               frames_per_seed=frames, frames_total=frames * len(seeds),
               records_per_seed=sum(m["records"] for m in metas), boxes_per_seed=sum(m["boxes"] for m in metas),
               mismatches=tot_mis, violations=tot_viol, harness_failures=tot_fail, runs=len(res),
               stimuli=len(metas), runs_expected=len(metas) * len(seeds),
               categories=cats, random_kinds=kinds, scipy_cross=dict(frames=xc_frames, mismatches=xc_bad),
               scipy_cross_uneven=dict(frames=xu_frames, mismatches=xu_bad),
               engine=dict(runs=len(eng), cases_n=len({e["case"] for e in eng}), pass_=eng_ok,
                           multiframe_cases=len({e["case"] for e in eng if e["set"] == "multiframe"}),
                           frames=sum(e["frames"] for e in eng), packets=sum(e["packets"] for e in eng),
                           max_pkt_latency_seed0=max([e["max_pkt_latency"] or 0 for e in eng if e["seed"] == 0] or [0]),
                           cases=eng),
               max_cycles_run=max(r["cycles"] or 0 for r in res), t_gen_s=round(t_gen, 1), t_run_s=round(t_run, 1),
               pass_=(tot_mis == 0 and tot_viol == 0 and tot_fail == 0 and xc_bad == 0 and xu_bad == 0 and runs_ok
                      and (eng_ok or not a.harness_eng)))
    os.makedirs(os.path.dirname(a.json), exist_ok=True)
    json.dump(out, open(a.json, "w"), indent=1)
    L = ["# CCL chain demo: RTL vs golden (bit-exact)", "",
         f"`depth_ccl_chain` (MAX_W={MAX_W}, MAX_H={MAX_H}, MAX_LABELS={MAX_L}, Verilator) against "
         "`golden/ccl_ref.py`; every output record (box words + trailer, TUSER, TLAST) compared. "
         f"Seeds {seeds} (0 = full speed; >0 = random input gaps and output stalls). Category `big` runs on a "
         "second build (MAX_W 256, MAX_H 160, 255 labels) for the 15-bit count saturation.", "",
         "| category | stimuli | frames/seed | boxes/seed | overflow | truncated | too wide | too tall | saturated counts | runs | mismatches | violations | failures | max input stall (clk) | max pixel period, seed 0 (clk) |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for k, c in cats.items():
        L.append(f"| {k} | {c['stimuli']} | {c['frames']} | {c['boxes']} | {c['ovf_frames']} | {c['trunc_frames']} | "
                 f"{c['wide_frames']} | {c['tall_frames']} | {c['sat_boxes']} | {c['runs']} | {c['mismatches']} | "
                 f"{c['violations']} | {c['failures']} | {c['max_input_stall']} | {c['max_pixel_period_s0']} |")
    L += ["", f"**Total: {frames} frames x {len(seeds)} seeds = {frames * len(seeds)} frame runs, "
          f"{out['boxes_per_seed']} boxes per seed, {tot_mis} mismatches, {tot_viol} violations, {tot_fail} harness failures.**",
          "", "Random shape families (frames): " + ", ".join(f"{k} {v}" for k, v in sorted(kinds.items())), "",
          f"Golden cross-check vs `scipy.ndimage.label` (8-connected, find_objects): {xc_frames} frames without "
          f"label overflow, {xc_bad} mismatches; on uneven / too-wide lines (zero-padded, cropped to MAX_W): "
          f"{xu_frames} frames, {xu_bad} mismatches.", "",
          "Max input stall = longest TVALID && !TREADY run (includes end-of-frame emission and output stalls). "
          "Max pixel period = longest accept-to-accept time of a non-SOF pixel with no record sent meanwhile "
          "(seed 0: pure pixel processing incl. parent-chain hops).", ""]
    if eng:
        L += ["## Photons to boxes (`dtof_ccl_chain`, engine + threshold + CCL)", "",
              "conf_th 16, depth_th 6000 mm, min_area 4, cfg_h = each frame's H (multiframe: register writes of "
              "frame k before its SOF, cfg_h switched when frame k's SOF depth word reaches the CCL). depth = words "
              "between engine and threshold vs the engine golden (.exp); boxes vs the CCL golden on that golden "
              "depth; on time = one untruncated packet per frame, each emitted after the frame's last depth word "
              f"(max latency at seed 0: {out['engine']['max_pkt_latency_seed0']} clk).", "",
              f"**{len(eng)} runs ({len(eng) // 2} cases incl. {out['engine']['multiframe_cases']} multiframe x seeds 0, 1; "
              f"{out['engine']['frames']} frames, {out['engine']['packets']} packets): on time in "
              f"{sum(e['on_time'] for e in eng)}, depth words bit-exact in "
              f"{sum(e['depth_match'] for e in eng)}, box packets bit-exact in {sum(e['box_match'] for e in eng)}, "
              f"{sum(e['depth_words'] for e in eng)} depth words, {sum(e['boxes'] for e in eng)} boxes.**", "",
              "| case | seed | depth words | depth bit-exact | boxes | boxes bit-exact | sim s |", "|---|---|---|---|---|---|---|"]
        for e in eng:
            if e["seed"] == 0 and (e["case"][:2] in ("e_", "m0") or e["case"].startswith("h00")):
                L.append(f"| {e['case']} | {e['seed']} | {e['depth_words']} | {e['depth_match']} | {e['boxes']} | "
                         f"{e['box_match']} | {e['secs']} |")
        L.append("| (other rows: reports/json/ccl_bitexact.json) | | | | | | |")
    open(a.report, "w").write("\n".join(L) + "\n")
    print("\n".join(L))
    bad = [r for r in res if r["mismatches"] or r["rc"]]
    for r in bad[:5]:
        print("FAIL", r)
    for e in eng:
        if not (e["depth_match"] and e["box_match"] and e["rc"] == 0):
            print("ENGINE FAIL", e)
    print("ccl regression:", "PASS" if out["pass_"] else "FAIL")
    return 0 if out["pass_"] else 1


if __name__ == "__main__":
    sys.exit(main())
