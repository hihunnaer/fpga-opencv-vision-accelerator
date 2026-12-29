"""DPC evaluation on the golden twin.

1. Recall / false-correction rate on the 0.05 % injected defects of the
   synthetic frames (logged positions) for several DPC_T.
2. Fire count vs DPC_T on the full-frame real ColorChecker captures (clean,
   100 DPs ISO100, ISO2500) after BLC (BL 200, 12 bit).  2592 wide exceeds the
   RTL MAX_W = 2048 but the golden model is size-agnostic.
Writes reports/dpc_sweep.csv, reports/dpc_eval.md, docs/img/dpc_sweep.png,
docs/img/dpc_before_after.png and gate 'dpc_eval'.
"""
from __future__ import annotations

import csv
import json
import os
import sys
import time

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

import isp_ref as R  # noqa: E402
import raw_synth as S  # noqa: E402
from data_common import DATA, IMG, RAW_BL, REPORTS, have_ext, load_capture, frames  # noqa: E402
from gate import write_gate  # noqa: E402

T_SYN = [64, 128, 256, 512, 1024]
T_SWEEP = [32, 48, 64, 96, 128, 192, 256, 384, 512, 768, 1024]
CAPS = [("cc_clean", "ColorChecker clean"), ("cc_100dps_iso100", "ColorChecker ISO100 + 100 DPs"),
        ("cc_iso2500", "ColorChecker ISO2500")]
COLORS = ["#257de0", "#f47230", "#00b894"]   # reference categorical slots 1-3
TXT, TXT2 = "#191919", "#666666"


def exceedance(img):
    """e = max(c - max8, min8 - c): the pixel fires iff e > DPC_T."""
    w = R.Win5(img)
    nb = np.stack([w(dy, dx) for dy, dx in R.SAME_COLOUR_8])
    return np.maximum(img - nb.max(0), nb.min(0) - img)


def synthetic_recall(L):
    rows = []
    agg = {t: dict(tp=0, fp=0, nd=0, nn=0, tp_hot=0, nd_hot=0, tp_dead=0, nd_dead=0, fp_nzp=0, nn_nzp=0) for t in T_SYN}
    for j in frames():
        if j.endswith("manifest.json"):
            continue
        rec = json.load(open(j))
        if rec.get("kind") != "synthetic" or rec.get("clean"):
            continue
        raw, cfg, rec, gt = S.load_frame(j)
        blc = R.stage_blc(raw, cfg)
        e = exceedance(blc)
        dm = gt["defect_map"]
        for t in T_SYN:
            f = e > t
            a = agg[t]
            a["tp"] += int((f & (dm > 0)).sum())
            a["fp"] += int((f & (dm == 0)).sum())
            a["nd"] += int((dm > 0).sum())
            a["nn"] += int((dm == 0).sum())
            a["tp_hot"] += int((f & (dm == 1)).sum())
            a["nd_hot"] += int((dm == 1).sum())
            a["tp_dead"] += int((f & (dm == 2)).sum())
            a["nd_dead"] += int((dm == 2).sum())
            if "zoneplate" not in rec["name"]:
                a["fp_nzp"] += int((f & (dm == 0)).sum())
                a["nn_nzp"] += int((dm == 0).sum())
        # consistency with stage_dpc at the frame's own threshold
        _, fire = R.stage_dpc(blc, cfg, return_fire=True)
        assert np.array_equal(fire, e > cfg["DPC_T"])
        rows.append(rec["name"])
    L += ["## Recall on injected synthetic defects", "",
          f"{len(rows)} noisy synthetic frames, {agg[256]['nd']} injected defects (0.05 %, half hot = "
          "0.8-1.0 x full scale, half dead = 0..BL, positions from the frame's `_gt.npz`). "
          "False-correction rate = fires on non-defect pixels / non-defect pixels.", "",
          "| DPC_T | recall (all) | recall hot | recall dead | false corrections | false-correction rate | "
          "rate excl. zone plates |",
          "|---|---|---|---|---|---|---|"]
    out = {}
    for t in T_SYN:
        a = agg[t]
        rc = a["tp"] / a["nd"]
        out[t] = dict(recall=rc, fcr=a["fp"] / a["nn"], fp=a["fp"],
                      recall_hot=a["tp_hot"] / max(1, a["nd_hot"]), recall_dead=a["tp_dead"] / max(1, a["nd_dead"]))
        L.append(f"| {t} | {rc:.4f} | {out[t]['recall_hot']:.4f} | {out[t]['recall_dead']:.4f} | {a['fp']} | "
                 f"{out[t]['fcr']:.2e} | {a['fp_nzp'] / a['nn_nzp']:.2e} |")
        out[t]["fcr_excl_zp"] = a["fp_nzp"] / a["nn_nzp"]
    L += ["", "Dead pixels are only detectable where the scene is brighter than DPC_T above the "
          "surrounding same-colour minimum: a dead pixel in a dark region (or a low-gain R/B site) is "
          "indistinguishable from the scene, so dead recall is structurally lower than hot recall. Most "
          "false corrections at low T are genuine scene detail (edges, zone-plate rings, noise) that the "
          "same-colour max/min test cannot tell from a defect; the zone plates (4.8 % of pixels fire at "
          "T=256, near-Nyquist rings alias on the 2-pixel same-colour grid) dominate the total. Flat "
          "scenes (ColorChecker, ramps, slanted edge) have zero false corrections at T=256.", ""]
    return out


def real_sweep(L):
    counts, exc, blcs = {}, {}, {}
    for key, _ in CAPS:
        a = load_capture(key).astype(np.int64)
        h, w = a.shape
        cfg = R.default_cfg(w, h)
        cfg.update(RAW_BITS=12, BL=[RAW_BL] * 4)
        blc = R.stage_blc(a, cfg)
        e = exceedance(blc)
        counts[key] = [int((e > t).sum()) for t in T_SWEEP]
        cfg["DPC_T"] = 256
        _, fire = R.stage_dpc(blc, cfg, return_fire=True)
        assert int(fire.sum()) == counts[key][T_SWEEP.index(256)]
        exc[key], blcs[key] = e, blc
    with open(os.path.join(REPORTS, "dpc_sweep.csv"), "w", newline="") as f:
        wr = csv.writer(f)
        wr.writerow(["DPC_T"] + [k for k, _ in CAPS])
        for i, t in enumerate(T_SWEEP):
            wr.writerow([t] + [counts[k][i] for k, _ in CAPS])
    hold = [counts["cc_100dps_iso100"][i] > counts["cc_clean"][i] and
            counts["cc_iso2500"][i] > counts["cc_100dps_iso100"][i] for i in range(len(T_SWEEP))]
    L += ["## Fire count vs DPC_T on real full-frame captures (2592x1536, BLC 200)", "",
          "| DPC_T | " + " | ".join(n for _, n in CAPS) + " |", "|---|---|---|---|"]
    for i, t in enumerate(T_SWEEP):
        L.append(f"| {t} | " + " | ".join(str(counts[k][i]) for k, _ in CAPS) + " |")
    L += ["", f"Ordering clean < ISO100-100DPs < ISO2500 holds at {sum(hold)}/{len(T_SWEEP)} thresholds "
          f"(T = {[t for t, h in zip(T_SWEEP, hold) if h]}). Above T=384 the ISO2500 noise tail drops "
          "below the 60-90 real defects of the '100 DPs' capture, so the ordering inverts there, as expected.",
          "",
          "Note on the T=256 '100 DPs' count: an earlier probe saw ~101 fires because it ran DPC on the "
          "raw value minus 200 *without* the BLC clamp. With the spec's `max(x - BL, 0)`, the 49 pixels "
          "below black (dead pixels at 1..199) become 0, and 9 of them no longer exceed min8 - T; the "
          "golden gives 92 (101 reproduced exactly without the clamp).", ""]
    return counts, hold, exc, blcs


def plot_sweep(counts):
    fig, ax = plt.subplots(figsize=(7.5, 4.6), dpi=130)
    for (key, name), col in zip(CAPS, COLORS):
        y = np.array(counts[key], float)
        y[y == 0] = np.nan                     # zero fires cannot be drawn on a log axis
        ax.plot(T_SWEEP, y, "-o", color=col, lw=2, ms=6, markeredgecolor="white", markeredgewidth=1.5)
        last = int(np.flatnonzero(~np.isnan(y))[-1])
        lab = name + ("" if last == len(T_SWEEP) - 1 else f" (0 for T >= {T_SWEEP[last + 1]})")
        ax.annotate(lab, (T_SWEEP[last], y[last]), xytext=(8, 0), textcoords="offset points",
                    va="center", color=TXT, fontsize=9)
    ax.set_xscale("log", base=2)
    ax.set_yscale("log")
    ax.set_xticks(T_SWEEP)
    ax.set_xticklabels([str(t) for t in T_SWEEP], fontsize=8)
    ax.axvline(256, color=TXT2, lw=1, ls=":")
    ax.text(256, ax.get_ylim()[1], " reset DPC_T = 256", color=TXT2, fontsize=8, va="top")
    ax.set_xlabel("DPC threshold DPC_T (12-bit codes, log scale)", color=TXT)
    ax.set_ylabel("pixels corrected per frame (log scale)", color=TXT)
    ax.set_title("DPC fire count vs threshold, real 2592x1536 ColorChecker captures", color=TXT, fontsize=11)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    ax.grid(True, which="major", color="#e6e6e6", lw=0.8)
    ax.set_xlim(28, 2600)
    ax.legend([plt.Line2D([], [], color=c, lw=2, marker="o") for c in COLORS], [n for _, n in CAPS],
              frameon=False, fontsize=8, loc="lower left")
    fig.tight_layout()
    fig.savefig(os.path.join(IMG, "dpc_sweep.png"))
    plt.close(fig)


def plot_before_after(exc, blcs, key="cc_100dps_iso100", t=256, n=4, r=7):
    e, blc = exc[key], blcs[key]
    h, w = blc.shape
    cfg = R.default_cfg(w, h)
    cfg.update(RAW_BITS=12, BL=[RAW_BL] * 4, DPC_T=t)
    after = R.stage_dpc(blc, cfg)
    w5 = R.Win5(blc)
    mx8 = np.stack([w5(dy, dx) for dy, dx in R.SAME_COLOUR_8]).max(0)
    picks = []
    for want_hot in (True, True, False, False):        # two hot, two dead examples
        sel = (e > t) & ((blc > mx8) if want_hot else (blc <= mx8))
        ys, xs = np.nonzero(sel)
        for i in np.argsort(-e[ys, xs]):
            y, x = int(ys[i]), int(xs[i])
            if r <= y < h - r and r <= x < w - r and all(abs(y - py) > 100 or abs(x - px) > 100 for py, px in picks):
                picks.append((y, x))
                break
    n = len(picks)
    fig, axs = plt.subplots(2, n, figsize=(2.4 * n, 6.0), dpi=130, squeeze=False,
                            gridspec_kw=dict(hspace=0.22, wspace=0.08, top=0.84, bottom=0.05, left=0.02, right=0.98))
    for k, (y, x) in enumerate(picks):
        b = blc[y - r:y + r + 1, x - r:x + r + 1]
        a = after[y - r:y + r + 1, x - r:x + r + 1]
        vmax = max(int(a.max()) * 1.3, 16)             # scale to the corrected neighbourhood
        for row, img, lab in ((0, b, "before"), (1, a, "after")):
            ax = axs[row, k]
            ax.imshow(img, cmap="gray", vmin=0, vmax=vmax, interpolation="nearest")
            ax.plot(r, r, marker="s", ms=13, mfc="none", mec="#f47230", mew=1.2)
            ax.set_xticks([])
            ax.set_yticks([])
            ax.set_title(f"{lab}: centre = {int(img[r, r])}", fontsize=8, color=TXT, pad=3)
        axs[1, k].set_xlabel(f"x={x}, y={y}", fontsize=7, color=TXT2)
    fig.suptitle(f"DPC before/after (golden, DPC_T={t}) on the ISO100 '100 DPs' capture, 15x15 RAW "
                 "crops after BLC.\nOrange box = fired pixel (2 hot, 2 dead); grey scale per column, 0 to 1.3x the "
                 "corrected crop's max (hot pixels saturate white)",
                 fontsize=9, color=TXT)
    fig.savefig(os.path.join(IMG, "dpc_before_after.png"))
    plt.close(fig)
    return picks


def main():
    t0 = time.time()
    os.makedirs(IMG, exist_ok=True)
    L = ["# DPC evaluation (golden twin)", ""]
    syn = synthetic_recall(L)
    metrics = {f"recall_T{t}": round(v["recall"], 4) for t, v in syn.items()}
    metrics.update({f"false_corr_rate_T{t}": float(f"{v['fcr']:.3e}") for t, v in syn.items()})
    metrics["false_corr_rate_T256_excl_zoneplate"] = float(f"{syn[256]['fcr_excl_zp']:.3e}")
    ok = True
    if have_ext():
        counts, hold, exc, blcs = real_sweep(L)
        plot_sweep(counts)
        picks = plot_before_after(exc, blcs)
        i = T_SWEEP.index(256)
        for k, _ in CAPS:
            metrics[f"fires_T256_{k}"] = counts[k][i]
        metrics["ordering_holds_at_n_thresholds"] = f"{sum(hold)}/{len(T_SWEEP)}"
        ok = hold[i]
        L += [f"Before/after figure: `docs/img/dpc_before_after.png` (pixels {picks}).", ""]
        note = (f"T=256 fires clean/100DPs/ISO2500 = {counts['cc_clean'][i]}/{counts['cc_100dps_iso100'][i]}/"
                f"{counts['cc_iso2500'][i]}; recall@256 {syn[256]['recall']:.3f}")
    else:
        from gate import synthetic_only
        ok = synthetic_only()       # real data missing is a failure unless make data declared synthetic-only
        metrics["synthetic_only"] = ok
        note = ("synthetic-only: real fire-count sweep skipped (build/data/SYNTHETIC_ONLY); recall reported" if ok else
                "FAIL: data/ext captures missing but build/data/SYNTHETIC_ONLY absent - real sweep not run")
        L += ["_Real sweep skipped: data/ext missing._", ""]
    L += [f"_Runtime: {time.time() - t0:.1f} s_", ""]
    open(os.path.join(REPORTS, "dpc_eval.md"), "w").write("\n".join(L))
    print("\n".join(L))
    write_gate("dpc_eval", ok, metrics, note)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
