#!/usr/bin/env python3
"""AF (v1.7): convergence study, full 3A closed loop twin, RTL re-check, figures.

  study()            50+ synthetic defocus scenes (golden/lens_model.py), AF firmware
                     (golden/af_fw.HillClimb) on the twin's AF statistics, each lens move
                     renders the next RAW -> reports/af_convergence.csv, gate 'af_converge'
  twin_3a(...)       AE + AWB + AF closed simultaneously (used live by
                     tb/cocotb/test_3a_full.py, same firmware functions, same per-frame RNG)
  main()             study + 3A checks + RTL dump re-check (build/af_loop/) -> gate '3a_full',
                     figures docs/img/af_curve.png, af_trajectory.png, af_focus_pull.gif, af_3a.png
  --study-only       only the study (no RTL dump needed)
"""
from __future__ import annotations

import csv
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (os.path.join(ROOT, "golden"), os.path.join(ROOT, "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)
import ae_fw  # noqa: E402
import af_fw  # noqa: E402
import awb_fw  # noqa: E402
import isp_ref as R  # noqa: E402
import lens_model as L  # noqa: E402
import raw_synth as S  # noqa: E402
from gate import write_gate  # noqa: E402

WORK = os.path.join(ROOT, "build", "af_loop")
IMG = os.path.join(ROOT, "docs", "img")
N_SCENES = 60
MAX_FRAMES = 40
# 3A scenario: near subject under 3200 K halogen, start 0.25x exposure, unity WB, lens at infinity
A3 = dict(seed=7, plane="near", illum="3200K", e0=64, start=0, frames=28)
AE_TOL = 6


def isp_cfg(sc, gains=None):
    c = R.default_cfg(L.W, L.H)
    c.update(RAW_BITS=L.RAW_BITS, CFA_PHASE=0, BL=[L.BL] * 4, CCM=list(S.SENSOR_CCM_Q10),
             WB_GAIN=list(gains) if gains is not None else L.wb_gains(sc))
    c.update(af_fw.af_regs())
    return c


def frame_rng(seed, k):
    return np.random.default_rng(1_000_003 * (seed + 1) + k)


def measure(sc, p, e, cfg, rng):
    t = R.run_chain(L.render_raw(sc, p, e, rng), cfg)
    return t, af_fw.focus_value(t["stats"]["AF_FV"], t["stats"]["AF_YS"])


# ---------------------------------------------------------------------------
# AF-only study
# ---------------------------------------------------------------------------
def af_run(sc, start, e=256, max_frames=MAX_FRAMES):
    cfg = isp_cfg(sc)
    hc = af_fw.HillClimb(L.N_POS, start)
    k = 0
    while not hc.done and k < max_frames:
        _, fvn = measure(sc, hc.pos, e, cfg, frame_rng(sc["seed"], k))
        hc.step(fvn)
        k += 1
    return hc, k


def study(n=N_SCENES, seed0=1000, start0=5000, quiet=False):
    rows = []
    planes = ["near", "mid", "far"]
    for i in range(n):
        sc = L.make_scene(seed0 + i, subj_plane=planes[i % 3])
        start = int(np.random.default_rng(start0 + i).integers(0, L.N_POS))
        hc, k = af_run(sc, start)
        tb = L.true_best(sc)
        rows.append(dict(scene=i, seed=sc["seed"], plane=sc["subj_plane"], d_subj=round(sc["d_subj"], 3),
                         true_best=tb, start=start, final=hc.pos, err=hc.pos - tb, frames=k,
                         done=hc.done, reversals=hc.n_reversals, trace=hc.trace))
        if not quiet:
            print(f"[af] scene {i:2d} {sc['subj_plane']:4s} d={sc['d_subj']:.2f} m  true {tb:2d}  start {start:2d}"
              f"  -> {hc.pos:2d} in {k:2d} frames")
    return rows


# ---------------------------------------------------------------------------
# 3A closed loop (AE + AWB + AF simultaneously)
# ---------------------------------------------------------------------------
def scene_3a():
    return L.make_scene(A3["seed"], subj_plane=A3["plane"], illum=A3["illum"])


def twin_3a(sc=None, frames=None, freeze=None):
    """freeze = (e, gains): AE and AWB disabled (non-interference reference run)."""
    sc = sc or scene_3a()
    frames = frames or A3["frames"]
    e, g = (A3["e0"], [256, 256, 256]) if freeze is None else (freeze[0], list(freeze[1]))
    hc = af_fw.HillClimb(L.N_POS, A3["start"])
    out = []
    prev = None
    for k in range(frames):
        cfg = isp_cfg(sc, g)
        raw = L.render_raw(sc, hc.pos, e, frame_rng(sc["seed"], k))
        t = R.run_chain(raw, cfg)
        st = t["stats"]
        fvn = af_fw.focus_value(st["AF_FV"], st["AF_YS"])
        rec = dict(frame=k, exposure=e, gains=list(g), lens=hc.pos, af_state=hc.state, fvn=fvn,
                   fv_raw=af_fw.focus_value_raw(st["AF_FV"]), mean=ae_fw.ae_mean(st["HIST"]), stats=st,
                   raw=raw, tdata=t["tdata"].astype(np.int64))
        cur = (e, list(g))
        valid = af_fw.stable(prev, cur) if freeze is None else True
        prev = cur
        rec["af_valid"] = valid
        if not hc.done:
            hc.step(fvn, valid)
        if freeze is None:
            e = ae_fw.ae_update(st["HIST"], e)
            g = awb_fw.awb_update(st, g)
        rec.update(e_next=e, g_next=list(g), lens_next=hc.pos)
        out.append(rec)
    return out, hc


def normalisation_check(sc, e_ref, gains):
    """FVn vs raw FV over an exposure sweep at fixed lens positions (in focus, +-3 steps)."""
    tb = L.true_best(sc)
    res = {}
    for p in (tb, max(0, tb - 3), min(L.N_POS - 1, tb + 3)):
        fvn, raw = [], []
        for f in (0.35, 0.5, 0.71, 0.84, 1.0, 1.19, 1.41):
            e = max(8, int(round(e_ref * f)))
            t = R.run_chain(L.render_raw(sc, p, e, frame_rng(sc["seed"], 900 + p)), isp_cfg(sc, gains))
            fvn.append(af_fw.focus_value(t["stats"]["AF_FV"], t["stats"]["AF_YS"]))
            raw.append(af_fw.focus_value_raw(t["stats"]["AF_FV"]))
        hs = slice(2, 7)                       # 0.71 .. 1.41x = +-1/2 stop
        res[int(p)] = dict(fvn=fvn, fv_raw=raw, fvn_spread=round(max(fvn[hs]) / max(1, min(fvn[hs])) - 1, 3),
                           raw_spread=round(max(raw[hs]) / max(1, min(raw[hs])) - 1, 3),
                           fvn_spread_wide=round(max(fvn) / max(1, min(fvn)) - 1, 3),
                           raw_spread_wide=round(max(raw) / max(1, min(raw)) - 1, 3))
    return res


def ae_converged_from(recs):
    ok = [r["mean"] is not None and abs(r["mean"] - ae_fw.AE_TARGET) <= AE_TOL for r in recs]
    for k in range(len(recs)):
        if all(ok[k:]):
            return k
    return None


# ---------------------------------------------------------------------------
def write_csv(rows):
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    with open(os.path.join(ROOT, "reports", "af_convergence.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["scene", "seed", "subject_plane", "d_subject_m", "true_best", "start", "final", "error",
                    "frames", "reversals"])
        for r in rows:
            w.writerow([r["scene"], r["seed"], r["plane"], r["d_subj"], r["true_best"], r["start"], r["final"],
                        r["err"], r["frames"], r["reversals"]])


def study_gate(rows, heldout=None):
    n = len(rows)
    ok1 = sum(1 for r in rows if abs(r["err"]) <= 1 and r["done"])
    fr = [r["frames"] for r in rows]
    hist = {int(k): int(v) for k, v in zip(*np.unique(fr, return_counts=True))}
    errs = {int(k): int(v) for k, v in zip(*np.unique([r["err"] for r in rows], return_counts=True))}
    met = dict(scenes=n, within_1=ok1, rate=round(ok1 / n, 4), exact=sum(1 for r in rows if r["err"] == 0),
               error_histogram=errs, frames_histogram=hist, frames_mean=round(float(np.mean(fr)), 2),
               frames_median=float(np.median(fr)), frames_p95=float(np.percentile(fr, 95)), frames_max=max(fr),
               per_plane={p: sum(1 for r in rows if r["plane"] == p and abs(r["err"]) <= 1) for p in ("near", "mid", "far")},
               lens=dict(n_pos=L.N_POS, d_inf=L.D_INF, d_near=L.D_NEAR, k_blur_px_per_diopter=L.K_BLUR),
               failures=[{k: r[k] for k in ("scene", "plane", "d_subj", "true_best", "start", "final", "frames")}
                         for r in rows if abs(r["err"]) > 1][:10])
    note_h = ""
    if heldout is not None:
        h1 = sum(1 for r in heldout if abs(r["err"]) <= 1 and r["done"])
        met["heldout"] = dict(scenes=len(heldout), within_1=h1, rate=round(h1 / len(heldout), 4),
                              note="scene/start seeds disjoint from the tuning set (firmware constants fixed before)")
        note_h = f"; held-out set {h1}/{len(heldout)}"
    passed = n >= 50 and ok1 / n >= 0.95 and (heldout is None or met["heldout"]["rate"] >= 0.95)
    write_gate("af_converge", passed, met,
               f"AF hill climb within +-1 of the true best lens_pos on {ok1}/{n} synthetic scenes{note_h} "
               f"({met['exact']} exact); frames mean {met['frames_mean']}, median {met['frames_median']:.0f}, "
               f"p95 {met['frames_p95']:.0f}, max {met['frames_max']}")
    return passed, met


def check_3a(tw, hc, sc):
    conv = ae_converged_from(tw)
    fp = awb_fw.fixed_point(tw[-1]["stats"])
    g_end = tw[-1]["g_next"]
    awb_ok = fp is not None and abs(g_end[0] - fp[0]) <= 1 and abs(g_end[2] - fp[2]) <= 1
    tb = L.true_best(sc)
    af_ok = hc.done and abs(hc.pos - tb) <= 1
    ref, hc_ref = twin_3a(sc, freeze=(tw[-1]["exposure"], tw[-1]["gains"]))
    noint = abs(hc.pos - hc_ref.pos) <= 1
    norm = normalisation_check(sc, tw[-1]["exposure"], tw[-1]["gains"])
    norm_ok = norm[tb]["fvn_spread"] <= 0.25
    af_frames = next((r["frame"] for r in tw if r["af_state"] == "DONE"), None)
    waits = sum(1 for r in tw if not r["af_valid"] and (af_frames is None or r["frame"] <= af_frames))
    exp_during_af = [r["exposure"] for r in tw if af_frames is None or r["frame"] <= af_frames]
    met = dict(true_best=tb, af_final=hc.pos, af_done_frame=af_frames, af_ok=af_ok, af_wait_frames=waits,
               af_reference_final=hc_ref.pos, af_reference_frames=hc_ref.n_meas, af_non_interference=noint,
               exposure_range_during_af=[min(exp_during_af), max(exp_during_af)],
               ae_converged_frame=conv, ae_ok=conv is not None and conv <= A3["frames"] - 6,
               awb_final=g_end, awb_fixed_point=fp, awb_ok=awb_ok, normalisation=norm, normalisation_ok=norm_ok,
               lens_seq=[r["lens"] for r in tw], exposure_seq=[r["exposure"] for r in tw],
               mean_seq=[r["mean"] for r in tw], gain_seq=[r["gains"] for r in tw], fvn_seq=[r["fvn"] for r in tw])
    return met


def main():
    study_only = "--study-only" in sys.argv
    rows = study()
    write_csv(rows)
    held = study(150, seed0=77000, start0=88000, quiet=True)
    s_ok, smet = study_gate(rows, held)
    sc = scene_3a()
    tw, hc = twin_3a(sc)
    met = check_3a(tw, hc, sc)
    figures(rows, tw, sc)
    if study_only:
        return 0 if s_ok else 1
    # RTL dump re-check
    dpath, spath = os.path.join(WORK, "rtl_dump.npz"), os.path.join(WORK, "rtl_summary.json")
    bad = []
    n = 0
    summ = {}
    if not (os.path.exists(dpath) and os.path.exists(spath)):
        bad.append("no RTL dump (cocotb 3A-full loop did not run)")
    else:
        d = np.load(dpath)
        summ = json.load(open(spath))
        n = int(d["n_frames"])
        for k in range(n):
            r = tw[k]
            if (int(d["exposure"][k]), list(d["gains"][k]), int(d["lens"][k])) != (r["exposure"], r["gains"], r["lens"]):
                bad.append(f"frame {k}: E/gains/lens RTL {int(d['exposure'][k])}/{list(d['gains'][k])}/{int(d['lens'][k])}"
                           f" != twin {r['exposure']}/{r['gains']}/{r['lens']}")
            if list(d["af"][k]) != r["stats"]["AF_FV"] + r["stats"]["AF_YS"]:
                bad.append(f"frame {k}: AF zone statistics differ")
            if list(d["hist"][k]) != r["stats"]["HIST"]:
                bad.append(f"frame {k}: histogram differs")
            if not np.array_equal(d["tdata"][k], r["tdata"]):
                bad.append(f"frame {k}: {int((d['tdata'][k] != r['tdata']).sum())} output pixels differ")
    passed = (summ.get("test_passed", False) and n == A3["frames"] and not bad and met["af_ok"] and met["ae_ok"]
              and met["awb_ok"] and met["af_non_interference"] and met["normalisation_ok"])
    met.update(rtl_frames=n, rtl_mismatches=len(bad), first_bad=bad[:5], rtl_errors=summ.get("errors", [])[:10],
               cocotb_wall_s=summ.get("wall_s"), axil_reads=summ.get("axil_reads"), axil_writes=summ.get("axil_writes"))
    nt = met["normalisation"][met["true_best"]]
    write_gate("3a_full", passed, met,
               f"AE+AWB+AF closed simultaneously on the RTL (cocotb), {n}/{A3['frames']} frames RTL==twin; AF "
               f"{met['af_final']} (true {met['true_best']}, done at frame {met['af_done_frame']}, AE/AWB frozen "
               f"reference {met['af_reference_final']}); AE in +-{AE_TOL} from frame {met['ae_converged_frame']}; "
               f"AWB {met['awb_final']} vs {met['awb_fixed_point']}; FVn spread {nt['fvn_spread']:.0%} vs raw FV "
               f"{nt['raw_spread']:.0%} over +-1/2 stop in focus")
    return 0 if (passed and s_ok) else 1


# ---------------------------------------------------------------------------
def decode(td):
    import cv2
    td = np.asarray(td, np.int64)
    ycc = np.stack([td & 255, (td >> 16) & 255, (td >> 8) & 255], -1).astype(np.uint8)
    return cv2.cvtColor(ycc, cv2.COLOR_YCrCb2RGB)


def figures(rows, tw, sc3):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    os.makedirs(IMG, exist_ok=True)
    # FV vs lens_pos, one scene per plane
    fig, ax = plt.subplots(1, 1, figsize=(7.5, 4), dpi=120)
    cols = dict(near="#2a6fdb", mid="#e8743b", far="#19a979")
    for plane in ("near", "mid", "far"):
        r = next(x for x in rows if x["plane"] == plane)
        sc = L.make_scene(r["seed"], subj_plane=plane)
        cfg = isp_cfg(sc)
        curve = [measure(sc, p, 256, cfg, frame_rng(sc["seed"], 500 + p))[1] for p in range(L.N_POS)]
        ax.semilogy(range(L.N_POS), np.maximum(curve, 1), "o-", ms=3, color=cols[plane],
                    label=f"subject {plane} ({r['d_subj']:.2f} m)")
        ax.axvline(r["true_best"], color=cols[plane], ls="--", lw=1)
    ax.set_xlabel("lens_pos (0 = 10 m ... 32 = 0.29 m)")
    ax.set_ylabel("FVn (centre-weighted FV / luma sum, log)")
    ax.set_title("AF focus value vs lens position (twin == RTL statistics); dashed = true best", fontsize=10)
    ax.grid(alpha=0.3, which="both")
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(os.path.join(IMG, "af_curve.png"))
    plt.close(fig)
    # trajectories + frames histogram
    fig, ax = plt.subplots(1, 2, figsize=(12, 4), dpi=120)
    for r in rows[:9]:
        pos = [t[0] for t in r["trace"]] + [r["final"]]
        ax[0].plot(range(len(pos)), pos, "o-", ms=3, lw=1, color=cols[r["plane"]], alpha=0.8)
        ax[0].plot(len(pos) - 1, r["true_best"], "x", color="k", ms=7)
    ax[0].set_xlabel("frame")
    ax[0].set_ylabel("lens_pos")
    ax[0].set_title("AF search trajectories (9 scenes; x = true best; colour = subject plane)", fontsize=10)
    ax[0].grid(alpha=0.3)
    fr = [r["frames"] for r in rows]
    ax[1].hist(fr, bins=np.arange(min(fr) - 0.5, max(fr) + 1.5), color="#2a6fdb", edgecolor="white")
    ok = sum(1 for r in rows if abs(r["err"]) <= 1)
    ax[1].set_title(f"frames to finish, {len(rows)} scenes ({ok} within +-1 of the true best)", fontsize=10)
    ax[1].set_xlabel("frames")
    ax[1].set_ylabel("scenes")
    fig.tight_layout()
    fig.savefig(os.path.join(IMG, "af_trajectory.png"))
    plt.close(fig)
    # 3A loop plot
    k = np.arange(len(tw))
    fig, ax = plt.subplots(1, 3, figsize=(15, 3.8), dpi=120)
    ax[0].plot(k, [r["mean"] for r in tw], "o-", color="#2a6fdb", label="mean luma")
    ax[0].axhline(ae_fw.AE_TARGET, ls="--", color="#555", lw=1)
    a2 = ax[0].twinx()
    a2.plot(k, np.asarray([r["exposure"] for r in tw]) / 256, "s-", color="#e8743b", ms=3)
    a2.set_ylabel("exposure (x)")
    ax[0].set_title("AE", fontsize=10)
    ax[1].plot(k, [r["gains"][0] for r in tw], "o-", color="#d03a3a", label="R gain")
    ax[1].plot(k, [r["gains"][2] for r in tw], "o-", color="#2a6fdb", label="B gain")
    ax[1].legend(fontsize=8)
    ax[1].set_title("AWB (u4.8)", fontsize=10)
    ax[2].plot(k, [r["lens"] for r in tw], "o-", color="#19a979", label="lens_pos")
    ax[2].axhline(L.true_best(sc3), ls="--", color="#555", lw=1, label="true best")
    a3 = ax[2].twinx()
    a3.semilogy(k, np.maximum([r["fvn"] for r in tw], 1), ".", color="#888")
    a3.set_ylabel("FVn")
    ax[2].legend(fontsize=8, loc="center right")
    ax[2].set_title("AF", fontsize=10)
    for a in ax:
        a.set_xlabel("frame")
        a.grid(alpha=0.3)
    fig.suptitle("AE + AWB + AF closed simultaneously (start: 0.25x exposure, unity WB under 3200 K, lens at 10 m)",
                 fontsize=10)
    fig.tight_layout()
    fig.savefig(os.path.join(IMG, "af_3a.png"))
    plt.close(fig)
    # focus-pull GIF from the 3A loop
    try:
        import cv2
        import imageio.v2 as imageio
        frames = []
        for r in tw:
            rgb = decode(r["tdata"])
            rgb = cv2.resize(rgb, (rgb.shape[1] * 3, rgb.shape[0] * 3), interpolation=cv2.INTER_NEAREST)
            bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
            txt = f"f{r['frame']} lens {r['lens']:2d} {r['af_state']} E={r['exposure'] / 256:.2f}x"
            for th, c in ((2, (255, 255, 255)), (1, (0, 0, 0))):
                cv2.putText(bgr, txt, (6, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.5, c, th)
            frames.append(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
        imageio.mimsave(os.path.join(IMG, "af_focus_pull.gif"), frames, duration=0.35, loop=0)
    except Exception as ex:
        print("[af] GIF skipped:", ex)


if __name__ == "__main__":
    sys.exit(main())
