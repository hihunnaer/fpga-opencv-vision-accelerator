#!/usr/bin/env python3
"""AWB firmware-in-the-loop: scenes, Python twin, RTL-vs-twin comparison,
reports, gate and figures.

Two 16-frame 160x120 scenes, illuminant step at frame 4:
  * synthetic: ColorChecker-only scene (golden/raw_synth.py, RAW10 RGGB, BL 64,
    sensor CCM), 3200K for frames 0-3, 6500K from frame 4; Poisson-Gaussian
    noise re-seeded per frame (no defects, so every frame sees the same sensor).
  * indoor1: real Infinite-ISP Indoor1 crop (build/data icarus_real_indoor1_160x120
    _RGGB_x1800_y300, RAW12, BL 200, Infinite-ISP CCM) - a near-neutral wall.
    From frame 4 raw R x0.8 and raw B x1.5 above black:
    raw' = BL + round((raw - BL) * f) for raw > BL, clipped to 4095.

The SAME firmware (golden/awb_fw.awb_update) closes the loop here (on twin
statistics) and in the cocotb test tb/cocotb/test_awb_loop.py (on statistics
read from the RTL over AXI4-Lite).  Frame k is processed with gains g_k;
g_{k+1} = awb_update(stats_k, g_k); g_0 = (256, 256, 256).

  awb_loop_twin.py            twin + compare with build/awb_loop/<scene>/rtl_dump.npz,
                              write reports/awb_convergence.csv, gate awb_loop, figures
  awb_loop_twin.py --twin-only   print the twin loop only
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (os.path.join(ROOT, "golden"), os.path.join(ROOT, "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import awb_fw  # noqa: E402
import isp_ref as R  # noqa: E402
import raw_synth as S  # noqa: E402

W, H = 160, 120
N_FRAMES = 16
STEP = 4                      # first frame under the new illuminant
CONV_LIMIT = 12               # gate: converged within 12 frames after the step
G0 = [256, 256, 256]
SCENES = ("synthetic", "indoor1")
DATA = os.path.join(ROOT, "build", "data")
WORK = os.path.join(ROOT, "build", "awb_loop")
REAL_CROP = "icarus_real_indoor1_160x120_RGGB_x1800_y300"
REAL_STEP_F = (0.8, 1.0, 1.5)  # raw R, G, B factors above black from frame STEP
SYN_ILLUM = ("3200K", "6500K")
SYN_SEED = 7100
GRAY_PATCHES = range(18, 24)   # ColorChecker neutral row


# --------------------------------------------------------------------------
# scenes
# --------------------------------------------------------------------------
def active_scenes():
    """Scenes the gate runs: indoor1 needs the real crop; it may only be skipped when make data
    declared the run synthetic-only (build/data/SYNTHETIC_ONLY), never silently (review F3)."""
    from gate import synthetic_only
    return ("synthetic",) if synthetic_only() else SCENES


def _assert_g_largest(raw, cfg, what):
    st = R.stage_awb_stats(R.stage_dpc(R.stage_blc(raw, cfg), cfg), cfg)
    m = [s / n for s, n in zip(st["SUM"], st["CNT"])]
    assert m[1] >= m[0] and m[1] >= m[2], f"{what}: raw G mean must be >= R, B (got {m})"


def build_scene(name):
    """Returns dict(name, cfg (WB_GAIN to be set by the loop), frames [16 x (H,W) int64],
    illum [16 labels], meta)."""
    if name == "synthetic":
        img, patches = S.colorchecker(W, H, gap_frac=0.0)
        frames, illum = [], []
        cfg = gt = None
        ideal = {}
        for k in range(N_FRAMES):
            il = SYN_ILLUM[0] if k < STEP else SYN_ILLUM[1]
            raw, gt, c = S.synthesize(img, phase=0, raw_bits=10, illum=il, seed=SYN_SEED + k,
                                      noise=True, defects=False)
            ideal[il] = list(c["WB_GAIN"])
            raw = raw.astype(np.int64)
            if cfg is None:
                cfg = c
            _assert_g_largest(raw, cfg, f"synthetic frame {k}")
            frames.append(raw)
            illum.append(il)
        cfg = dict(cfg)
        cfg["WB_GAIN"] = list(G0)
        meta = dict(source="procedural ColorChecker-only 160x120 (raw_synth), RAW10 RGGB BL 64, "
                           "sensor CCM; noise seeded per frame (seed %d+k), no defects" % SYN_SEED,
                    patches=patches, gt_srgb=gt["srgb"], ideal_gains=ideal,
                    illum_desc="3200K -> 6500K")
        return dict(name=name, cfg=cfg, frames=frames, illum=illum, meta=meta)
    if name == "indoor1":
        js = os.path.join(DATA, REAL_CROP + ".json")
        raw0, cfg, rec, _ = S.load_frame(js)
        bl = int(cfg["BL"][0])
        assert cfg["BL"] == [bl] * 4 and cfg["RAW_BITS"] == 12
        col = R.colour_map(H, W, cfg["CFA_PHASE"])
        f = np.asarray(REAL_STEP_F)[col]
        stepped = raw0.copy()
        above = raw0 > bl
        stepped[above] = bl + np.floor((raw0[above] - bl) * f[above] + 0.5).astype(np.int64)
        stepped = np.minimum(stepped, 4095).astype(np.int64)
        frames, illum = [], []
        for k in range(N_FRAMES):
            fr = raw0 if k < STEP else stepped
            _assert_g_largest(fr, cfg, f"indoor1 frame {k}")
            frames.append(fr.copy())
            illum.append("orig" if k < STEP else "R0.8_B1.5")
        cfg = dict(cfg)
        cfg["WB_GAIN"] = list(G0)
        meta = dict(source=f"{REAL_CROP} (Infinite-ISP Indoor1, {rec['capture']}, commit "
                           f"{rec.get('infinite_isp_commit', '?')[:10]}), RAW12 BL {bl}, Infinite-ISP CCM; "
                           "static (no added noise)",
                    neutral_mask=neutral_mask(raw0), illum_desc="orig -> R x0.8, B x1.5")
        return dict(name=name, cfg=cfg, frames=frames, illum=illum, meta=meta)
    raise KeyError(name)


def neutral_mask(raw):
    """Near-neutral wall region of the indoor1 crop: interior (4 px border removed)
    minus a 9-px neighbourhood of the specular highlight (raw >= 3000)."""
    import cv2
    hot = (raw >= 3000).astype(np.uint8)
    hot = cv2.dilate(hot, np.ones((19, 19), np.uint8)) > 0
    m = np.zeros(raw.shape, bool)
    m[4:-4, 4:-4] = True
    return m & ~hot


# --------------------------------------------------------------------------
# twin loop
# --------------------------------------------------------------------------
def twin_loop(scene):
    """Closed loop on the golden chain.  Returns a list of per-frame dicts."""
    g = list(G0)
    out = []
    for k, raw in enumerate(scene["frames"]):
        cfg = dict(scene["cfg"])
        cfg["WB_GAIN"] = list(g)
        t = R.run_chain(raw, cfg)
        st = t["stats"]
        g_next = awb_fw.awb_update(st, g)
        out.append(dict(frame=k, gains=list(g), stats=st, targets=awb_fw.targets(st), next=g_next,
                        tdata=t["tdata"].astype(np.int64), ccm=t["ccm"], gamma=t["gamma"]))
        g = g_next
    return out


def post_step_fixed_point(recs):
    """Gray-world fixed point of the post-step statistics (aggregated over frames
    STEP..N-1, i.e. of the mean statistics; == per-frame value for a static scene)."""
    s = [sum(r["stats"]["SUM"][i] for r in recs[STEP:]) for i in range(3)]
    n = [sum(r["stats"]["CNT"][i] for r in recs[STEP:]) for i in range(3)]
    return awb_fw.fixed_point(dict(SUM=s, CNT=n))


def pre_step_fixed_point(recs):
    s = [sum(r["stats"]["SUM"][i] for r in recs[:STEP]) for i in range(3)]
    n = [sum(r["stats"]["CNT"][i] for r in recs[:STEP]) for i in range(3)]
    return awb_fw.fixed_point(dict(SUM=s, CNT=n))


def convergence_frame(gains, fp):
    """First frame k >= STEP whose applied gains (R and B) are within 1 LSB of fp
    and stay there for every later frame.  None if never."""
    ok = [abs(g[0] - fp[0]) <= 1 and abs(g[2] - fp[2]) <= 1 for g in gains]
    for k in range(STEP, len(gains)):
        if all(ok[k:]):
            return k
    return None


# --------------------------------------------------------------------------
# quality metric (not gated)
# --------------------------------------------------------------------------
def decode_rgb8(tdata):
    """m_axis TDATA (YCbCr 4:4:4, [7:0]=Y [15:8]=Cb [23:16]=Cr) -> uint8 RGB via OpenCV."""
    import cv2
    td = np.asarray(tdata, dtype=np.int64)
    ycrcb = np.stack([td & 255, (td >> 16) & 255, (td >> 8) & 255], -1).astype(np.uint8)
    return cv2.cvtColor(ycrcb, cv2.COLOR_YCrCb2RGB)


def gray_metric(scene, ccm, rgb8):
    """Returns dict(gray_rg, gray_bg, gray_err_pct [, gray_de00]).
    ccm: (3,H,W) linear CCM output (u12); rgb8: decoded output frame."""
    if scene["name"] == "synthetic":
        from awb_analysis import gray_ratios, inner_box
        from quality import de2000, patch_means
        pats = [scene["meta"]["patches"][i] for i in GRAY_PATCHES]
        rr = gray_ratios(ccm, [inner_box(p["box"]) for p in pats[:-1]])   # skip black 2 (noise-dominated ratio)
        rg, bg = float(rr[:, 0].mean()), float(rr[:, 1].mean())
        de = de2000(patch_means(rgb8, pats), patch_means(scene["meta"]["gt_srgb"], pats))
        return dict(gray_rg=rg, gray_bg=bg, gray_err_pct=100 * max(abs(1 - rg), abs(1 - bg)),
                    gray_de00=float(de.mean()))
    m = scene["meta"]["neutral_mask"]
    mean = [ccm[i][m].astype(np.float64).mean() for i in range(3)]
    rg, bg = mean[0] / mean[1], mean[2] / mean[1]
    return dict(gray_rg=rg, gray_bg=bg, gray_err_pct=100 * max(abs(1 - rg), abs(1 - bg)), gray_de00=None)


# --------------------------------------------------------------------------
# comparison with the RTL dump
# --------------------------------------------------------------------------
def load_rtl(name):
    p = os.path.join(WORK, name, "rtl_dump.npz")
    if not os.path.exists(p):
        return None
    z = np.load(p)
    d = {k: z[k] for k in z.files}
    js = os.path.join(WORK, name, "rtl_summary.json")
    d["summary"] = json.load(open(js)) if os.path.exists(js) else {}
    return d


def compare(scene, recs, rtl):
    """Per-frame flags + totals."""
    rows, mism = [], dict(stats=0, gains=0, frames=0, beats=0, framing=0, status=0, counters=0)
    W_ = scene["cfg"]["WIDTH"]
    idx = np.arange(W * H)
    sof_exp = (idx == 0).astype(np.int64)
    eol_exp = (idx % W_ == W_ - 1).astype(np.int64)
    n_rtl = 0 if rtl is None else int(rtl["n_frames"])
    for r in recs:
        k = r["frame"]
        f = dict(stats_eq=0, gains_eq=0, frame_eq=0, status_ok=0, counters_ok=0, beat_mismatch=W * H)
        if k < n_rtl:
            st = [int(v) for v in rtl["stats"][k]]
            f["stats_eq"] = int(st == r["stats"]["SUM"] + r["stats"]["CNT"])
            f["gains_eq"] = int([int(v) for v in rtl["gains"][k]] == r["gains"]
                                and [int(v) for v in rtl["gains_next"][k]] == r["next"])
            td = rtl["tdata"][k].astype(np.int64).reshape(-1)
            bad = (td != r["tdata"].reshape(-1)) | (rtl["tuser"][k].reshape(-1) != sof_exp) | \
                  (rtl["tlast"][k].reshape(-1) != eol_exp)
            f["beat_mismatch"] = int(bad.sum()) + int(W * H - int(rtl["n_beats"][k]))
            f["frame_eq"] = int(f["beat_mismatch"] == 0)
            f["framing_ok"] = int(((rtl["tuser"][k].reshape(-1) == sof_exp) &
                                   (rtl["tlast"][k].reshape(-1) == eol_exp)).all())
            f["status_ok"] = int(rtl["status_ok"][k])
            f["counters_ok"] = int(rtl["counters_ok"][k])
        else:
            f["framing_ok"] = 0
        mism["stats"] += 1 - f["stats_eq"]
        mism["gains"] += 1 - f["gains_eq"]
        mism["frames"] += 1 - f["frame_eq"]
        mism["beats"] += f["beat_mismatch"]
        mism["framing"] += 1 - f["framing_ok"]
        mism["status"] += 1 - f["status_ok"]
        mism["counters"] += 1 - f["counters_ok"]
        rows.append(f)
    return rows, mism


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--twin-only", action="store_true")
    ap.add_argument("--no-figures", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    from gate import write_gate

    results, csv_rows, fig = {}, [], {}
    passed = True
    skipped = [s for s in SCENES if s not in active_scenes()]
    for name in active_scenes():
        try:
            sc = build_scene(name)
        except (OSError, FileNotFoundError, KeyError) as e:
            print(f"== {name}: FAIL - scene data missing ({e!r}); run make data")
            results[name] = dict(passed=False, error=f"scene data missing: {e!r}")
            passed = False
            continue
        recs = twin_loop(sc)
        fp = post_step_fixed_point(recs)
        fp_pre = pre_step_fixed_point(recs)
        g_twin = [r["gains"] for r in recs]
        conv_twin = convergence_frame(g_twin, fp)
        if a.twin_only:
            print(f"== {name}: pre-step fp {fp_pre}, post-step fp {fp}, twin convergence frame {conv_twin}")
            for r in recs:
                print(f"  {r['frame']:2d} {sc['illum'][r['frame']]:>10s} g={r['gains']} t={r['targets']} "
                      f"stats={r['stats']['SUM']}/{r['stats']['CNT']}")
            continue
        rtl = load_rtl(name)
        rows, mism = compare(sc, recs, rtl)
        n_rtl = 0 if rtl is None else int(rtl["n_frames"])
        g_rtl = [list(map(int, rtl["gains"][k])) for k in range(n_rtl)] if rtl is not None else []
        conv_rtl = convergence_frame(g_rtl, fp) if n_rtl == N_FRAMES else None
        q_final = None
        for r, f in zip(recs, rows):
            k = r["frame"]
            src = rtl["tdata"][k] if k < n_rtl else r["tdata"]
            q = gray_metric(sc, r["ccm"], decode_rgb8(src))
            q_final = q
            s, n, t = r["stats"]["SUM"], r["stats"]["CNT"], r["targets"] or [None] * 3
            st_rtl = [int(v) for v in rtl["stats"][k]] if k < n_rtl else [None] * 6
            g = g_rtl[k] if k < n_rtl else [None] * 3
            csv_rows.append(dict(
                scene=name, frame=k, illuminant=sc["illum"][k],
                SumR=st_rtl[0], SumG=st_rtl[1], SumB=st_rtl[2], NR=st_rtl[3], NG=st_rtl[4], NB=st_rtl[5],
                gR=g[0], gG=g[1], gB=g[2], target_R=t[0], target_B=t[2],
                fp_post_R=fp[0], fp_post_B=fp[2],
                twin_gR=r["gains"][0], twin_gG=r["gains"][1], twin_gB=r["gains"][2],
                stats_eq=f["stats_eq"], gains_eq=f["gains_eq"], frame_eq=f["frame_eq"],
                beat_mismatch=f["beat_mismatch"], status_ok=f["status_ok"], counters_ok=f["counters_ok"],
                gray_RG=round(q["gray_rg"], 4), gray_BG=round(q["gray_bg"], 4),
                gray_err_pct=round(q["gray_err_pct"], 2),
                gray_dE00=None if q["gray_de00"] is None else round(q["gray_de00"], 2)))
        summ = rtl["summary"] if rtl is not None else {}
        ok = (n_rtl == N_FRAMES and all(v == 0 for v in mism.values()) and conv_rtl is not None
              and conv_rtl - STEP <= CONV_LIMIT and conv_rtl == conv_twin and summ.get("test_passed", False))
        passed &= ok
        results[name] = dict(
            passed=ok, frames_checked=n_rtl, beats_checked=n_rtl * W * H,
            mismatches=mism, convergence_frame=conv_rtl,
            frames_after_step=None if conv_rtl is None else conv_rtl - STEP,
            twin_convergence_frame=conv_twin,
            fixed_point_pre=fp_pre, fixed_point_post=fp,
            final_gains=g_rtl[-1] if g_rtl else None,
            final_next_gains=[int(v) for v in rtl["gains_next"][-1]] if n_rtl else None,
            gray_err_pct_final=round(q_final["gray_err_pct"], 2),
            gray_rg_bg_final=[round(q_final["gray_rg"], 4), round(q_final["gray_bg"], 4)],
            gray_de00_final=None if q_final["gray_de00"] is None else round(q_final["gray_de00"], 2),
            sim_cycles=summ.get("cycles"), sim_wall_s=summ.get("wall_s"),
            stream=summ.get("stream"), source=sc["meta"]["source"], illuminant=sc["meta"]["illum_desc"])
        if sc["name"] == "synthetic":
            results[name]["ideal_gains"] = sc["meta"]["ideal_gains"]
        fig[name] = dict(g=g_rtl, fp=fp, conv=conv_rtl, fp_pre=fp_pre, illum=sc["meta"]["illum_desc"],
                         tdata=rtl["tdata"] if rtl is not None else None)
        print(f"== {name}: frames {n_rtl}/{N_FRAMES}, mismatches {mism}, convergence frame {conv_rtl} "
              f"(twin {conv_twin}), fp post {fp}, final {results[name]['final_gains']} -> "
              f"{'PASS' if ok else 'FAIL'}")
    if a.twin_only:
        return 0

    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    with open(os.path.join(ROOT, "reports", "awb_convergence.csv"), "w", newline="") as fcsv:
        wr = csv.DictWriter(fcsv, fieldnames=list(csv_rows[0].keys()))
        wr.writeheader()
        wr.writerows(csv_rows)
    axil = {}
    p = os.path.join(WORK, "axil_regs", "summary.json")
    if os.path.exists(p):
        axil = json.load(open(p))
    axil_ok = bool(axil.get("test_passed", False))
    passed &= axil_ok
    metrics = dict(scenes=results, n_frames=N_FRAMES, step_frame=STEP, conv_limit_frames=CONV_LIMIT,
                   frame_size=[W, H], start_gains=G0, axil_regs_unit=axil or None,
                   skipped_scenes=skipped,
                   substantive_checks="RTL == twin on every frame: AWB statistics (sums+counts), firmware gain "
                                      "sequence, every output beat (TDATA/TUSER/TLAST), STATUS/irq and frame "
                                      "counters; AXI-Lite register-bank unit test",
                   convergence_check="structurally guaranteed by pre-WB statistics + damped update "
                                     "(|gap|<4096 halves to <=1 LSB in <=12 steps); kept as a regression "
                                     "check, not evidence of closed-loop behaviour",
                   criterion="converged = first frame k >= 4 whose applied gains (R,B) are within 1 LSB of "
                             "awb_fw.fixed_point(post-step statistics) and stay so to frame 15")
    if not a.no_figures:
        figures(fig)
    metrics["post_runtime_s"] = round(time.time() - t0, 1)
    note = (f"cocotb/Icarus AWB firmware loop on isp_top, {len(active_scenes())} scenes x 16 frames 160x120: "
            "RTL == twin on stats, gains and every frame; convergence <= 12 frames is structurally guaranteed "
            "by pre-WB statistics + damped update (|gap|<4096 halves to <=1 LSB in <=12 steps)")
    if skipped:
        note += f"; synthetic-only: {', '.join(skipped)} skipped (build/data/SYNTHETIC_ONLY)"
    write_gate("awb_loop", passed, metrics, note)
    return 0 if passed else 1


# --------------------------------------------------------------------------
# figures
# --------------------------------------------------------------------------
def figures(fig):
    import awb_figures
    awb_figures.convergence_png(fig, os.path.join(ROOT, "docs", "img", "awb_convergence.png"), STEP)
    if fig.get("indoor1", {}).get("tdata") is not None:
        awb_figures.loop_gif(fig["indoor1"], os.path.join(ROOT, "docs", "img", "awb_loop.gif"), STEP,
                             decode_rgb8)


if __name__ == "__main__":
    sys.exit(main())
