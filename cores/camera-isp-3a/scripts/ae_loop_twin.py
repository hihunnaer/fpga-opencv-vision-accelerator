#!/usr/bin/env python3
"""3A closed loop (AE + AWB) twin, RTL re-check, report, gate, figures.

Scene: a static scene signal s (RAW units above black at exposure 1.0) seen
through golden/ae_fw.sensor(): the firmware's exposure E (Q8) changes the
*next* RAW frame.  Default scene: the real Infinite-ISP Indoor1 crop
(icarus_real_indoor1_160x120_RGGB_x1800_y300, s = raw - 200); synthetic-only
runs use the synthetic ColorChecker crop instead.
Frames 0..STEP-1: start under-exposed (E0 = 48 = 0.19x); at frame STEP the
light dims to 0.3x and changes colour (raw R x0.8, B x1.5).  Both AE
(exposure from the 64-bin luma histogram) and AWB (gains from the R/G/B
statistics) are updated by firmware after every frame.

  twin_loop(scene)  -> per-frame records (used live by tb/cocotb/test_3a_loop.py)
  main()            -> re-checks the RTL dump(s) in build/ae_loop/, writes
                       reports/ae_convergence.csv, gate 'ae_loop',
                       docs/img/ae_convergence.png, docs/img/ae_loop.gif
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
import awb_fw  # noqa: E402
import isp_ref as R  # noqa: E402
import raw_synth as S  # noqa: E402
from gate import synthetic_only, write_gate  # noqa: E402

DATA = os.path.join(ROOT, "build", "data")
WORK = os.path.join(ROOT, "build", "ae_loop")
N_FRAMES, STEP, E0 = 20, 8, 48
DIM, STEP_F = 0.3, (0.8, 1.0, 1.5)
REAL_CROP = "icarus_real_indoor1_160x120_RGGB_x1800_y300"
SYN_CROP = "icarus_cconly_160x120_RGGB_r10_6500K"
AE_TOL = 6                      # |mean luma - target| after convergence (luma codes)


def build_scene():
    if not synthetic_only():
        raw0, cfg, rec, _ = S.load_frame(os.path.join(DATA, REAL_CROP + ".json"))
        bl = int(cfg["BL"][0])
        s0 = np.maximum(raw0.astype(np.int64) - bl, 0)
        src = f"{REAL_CROP} (Infinite-ISP Indoor1 real 12-bit capture), s = raw - {bl}"
    else:
        raw0, cfg, rec, _ = S.load_frame(os.path.join(DATA, SYN_CROP + ".json"))
        s0 = np.maximum(raw0.astype(np.int64) - 64, 0) * 4      # RAW10 -> 12-bit units
        cfg = dict(cfg)
        cfg["RAW_BITS"], cfg["BL"] = 12, [256] * 4
        bl = 256
        src = f"{SYN_CROP} (synthetic, synthetic-only run), s = (raw - 64) * 4"
    H, W = s0.shape
    col = R.colour_map(H, W, cfg["CFA_PHASE"])
    f = np.asarray(STEP_F)[col] * DIM
    s1 = np.floor(s0 * f + 0.5).astype(np.int64)
    cfg = dict(cfg)
    cfg["WB_GAIN"] = [256, 256, 256]
    return dict(cfg=cfg, bl=bl, s=[s0 if k < STEP else s1 for k in range(N_FRAMES)],
                light=["bright" if k < STEP else "dim0.3_R0.8_B1.5" for k in range(N_FRAMES)], source=src)


def twin_loop(sc):
    e, g = E0, [256, 256, 256]
    out = []
    for k in range(N_FRAMES):
        raw = ae_fw.sensor(sc["s"][k], e, sc["bl"])
        cfg = dict(sc["cfg"])
        cfg["WB_GAIN"] = list(g)
        t = R.run_chain(raw, cfg)
        st = t["stats"]
        e_n = ae_fw.ae_update(st["HIST"], e)
        g_n = awb_fw.awb_update(st, g)
        out.append(dict(frame=k, exposure=e, gains=list(g), stats=st, mean=ae_fw.ae_mean(st["HIST"]),
                        e_next=e_n, g_next=g_n, raw=raw, tdata=t["tdata"].astype(np.int64)))
        e, g = e_n, g_n
    return out


def ae_converged(recs):
    """First frame >= STEP from which the mean luma stays within AE_TOL of the target."""
    ok = [abs(r["mean"] - ae_fw.AE_TARGET) <= AE_TOL for r in recs]
    for k in range(STEP, len(recs)):
        if all(ok[k:]):
            return k
    return None


def decode(td):
    import cv2
    td = np.asarray(td, np.int64)
    ycc = np.stack([td & 255, (td >> 16) & 255, (td >> 8) & 255], -1).astype(np.uint8)   # Y, Cr, Cb
    return cv2.cvtColor(ycc, cv2.COLOR_YCrCb2RGB)


def main():
    sc = build_scene()
    tw = twin_loop(sc)
    dpath = os.path.join(WORK, "rtl_dump.npz")
    spath = os.path.join(WORK, "rtl_summary.json")
    if not (os.path.exists(dpath) and os.path.exists(spath)):
        write_gate("ae_loop", False, {}, "no RTL dump (cocotb 3A loop did not run)")
        return 1
    d = np.load(dpath)
    summ = json.load(open(spath))
    n = int(d["n_frames"])
    bad = []
    for k in range(n):
        r = tw[k]
        if int(d["exposure"][k]) != r["exposure"] or list(d["gains"][k]) != r["gains"]:
            bad.append(f"frame {k}: exposure/gains RTL {int(d['exposure'][k])}/{list(d['gains'][k])} "
                       f"!= twin {r['exposure']}/{r['gains']}")
        if list(d["hist"][k]) != r["stats"]["HIST"]:
            bad.append(f"frame {k}: histogram differs")
        if list(d["stats"][k]) != r["stats"]["SUM"] + r["stats"]["CNT"]:
            bad.append(f"frame {k}: AWB statistics differ")
        if not np.array_equal(d["tdata"][k], r["tdata"]):
            bad.append(f"frame {k}: {int((d['tdata'][k] != r['tdata']).sum())} output pixels differ")
    conv = ae_converged(tw)
    fp = awb_fw.fixed_point(tw[-1]["stats"])
    g_end = tw[-1]["g_next"]
    awb_ok = fp is not None and abs(g_end[0] - fp[0]) <= 1 and abs(g_end[2] - fp[2]) <= 1
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    with open(os.path.join(ROOT, "reports", "ae_convergence.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["frame", "light", "exposure_q8", "mean_luma", "target", "gR", "gG", "gB",
                    "exposure_next", "rtl_eq_twin"])
        for k, r in enumerate(tw):
            w.writerow([k, sc["light"][k], r["exposure"], r["mean"], ae_fw.AE_TARGET, *r["gains"], r["e_next"],
                        int(k < n and not any(b.startswith(f"frame {k}:") for b in bad))])
    passed = (summ.get("test_passed") and n == N_FRAMES and not bad and conv is not None
              and conv - STEP <= 12 and awb_ok)
    write_gate("ae_loop", passed, dict(
        frames=n, mismatches=len(bad), scene=sc["source"], ae_target=ae_fw.AE_TARGET, ae_tol=AE_TOL,
        exposure_seq=[r["exposure"] for r in tw], mean_seq=[r["mean"] for r in tw],
        ae_converged_frame=conv, ae_frames_after_step=None if conv is None else conv - STEP,
        awb_final=g_end, awb_fixed_point=fp, rtl_errors=summ.get("errors", [])[:10], first_bad=bad[:5],
        cocotb_wall_s=summ.get("wall_s"), cycles=summ.get("cycles")),
        f"3A loop (AE+AWB) RTL==twin on {n}/{N_FRAMES} frames ({len(bad)} mismatches); AE within "
        f"{AE_TOL} of target from frame {conv} (step at {STEP}); AWB final {g_end} vs fixed point {fp}")
    figures(sc, tw, d, n, conv)
    return 0 if passed else 1


def figures(sc, tw, d, n, conv):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import imageio.v2 as imageio
    img = os.path.join(ROOT, "docs", "img")
    os.makedirs(img, exist_ok=True)
    k = np.arange(len(tw))
    fig, ax = plt.subplots(1, 2, figsize=(12, 3.8), dpi=120)
    ax[0].plot(k, [r["mean"] for r in tw], "o-", color="#2a6fdb", label="mean luma (from RTL histogram)")
    ax[0].axhline(ae_fw.AE_TARGET, ls="--", color="#555", lw=1, label=f"target {ae_fw.AE_TARGET}")
    ax2 = ax[0].twinx()
    ax2.plot(k, np.asarray([r["exposure"] for r in tw]) / 256, "s-", color="#e8743b", ms=4, label="exposure")
    ax2.set_ylabel("exposure (x)")
    ax[0].set_ylabel("mean luma (8-bit)")
    ax[0].set_title("AE: exposure loop through the sensor model")
    ax[1].plot(k, [r["gains"][0] for r in tw], "o-", color="#2a6fdb", label="R gain")
    ax[1].plot(k, [r["gains"][2] for r in tw], "o-", color="#e8743b", label="B gain")
    ax[1].set_title("AWB: WB gains (u4.8), G fixed at 256")
    ax[1].set_ylabel("gain")
    for a in ax:
        a.axvline(STEP - 0.5, color="#888", lw=1)
        a.set_xlabel("frame")
        a.grid(alpha=0.3)
    ax[0].legend(loc="lower right", fontsize=8)
    ax2.legend(loc="center right", fontsize=8)
    ax[1].legend(fontsize=8)
    fig.suptitle("3A firmware-in-the-loop on the RTL (cocotb/Icarus): light dims 0.3x and turns bluish at frame "
                 f"{STEP}; every frame bit-exact to the twin", fontsize=10)
    fig.tight_layout()
    fig.savefig(os.path.join(img, "ae_convergence.png"))
    plt.close(fig)
    try:
        import cv2
        frames = []
        for i in range(n):
            rgb = decode(d["tdata"][i])
            rgb = cv2.resize(rgb, (rgb.shape[1] * 3, rgb.shape[0] * 3), interpolation=cv2.INTER_NEAREST)
            bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
            txt = f"f{i} E={tw[i]['exposure'] / 256:.2f}x Y={tw[i]['mean']} g={tw[i]['gains'][0]},{tw[i]['gains'][2]}"
            cv2.putText(bgr, txt, (6, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 2)
            cv2.putText(bgr, txt, (6, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1)
            frames.append(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
        imageio.mimsave(os.path.join(img, "ae_loop.gif"), frames, duration=0.4, loop=0)
    except Exception as ex:   # figure only
        print("[ae_loop] GIF skipped:", ex)


if __name__ == "__main__":
    sys.exit(main())
