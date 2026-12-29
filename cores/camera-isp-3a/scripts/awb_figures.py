"""Figures of the AWB firmware loop (called by scripts/awb_loop_twin.py).

  convergence_png : gains vs frame (RTL), one panel per scene, fixed points dashed,
                    illuminant step marked.
  loop_gif        : RTL output frames of the indoor1 scene (decoded YCbCr -> RGB),
                    x3, frame index + gains overlaid, ~3 fps.
"""
from __future__ import annotations

import numpy as np

# reference palette (dataviz skill, light mode): slot 1 blue, slot 2 orange
C_R, C_B = "#257de0", "#f47230"
TXT, TXT2, GRID, SURF = "#191919", "#666666", "#e5e5e5", "#ffffff"
TITLES = dict(synthetic="Synthetic ColorChecker, 3200 K to 6500 K",
              indoor1="Indoor1 crop, raw R x0.8 and B x1.5")


def convergence_png(fig, path, step):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    names = [n for n in ("synthetic", "indoor1") if fig.get(n) and fig[n]["g"]]
    f, axs = plt.subplots(1, len(names), figsize=(6.2 * len(names), 4.2), dpi=150, sharey=False,
                          facecolor=SURF)
    axs = np.atleast_1d(axs)
    for ax, n in zip(axs, names):
        g = np.asarray(fig[n]["g"])
        k = np.arange(len(g))
        fp, fpp = fig[n]["fp"], fig[n]["fp_pre"]
        ax.set_facecolor(SURF)
        ax.axvspan(-0.5, step - 0.5, color="#f3f3f3", lw=0, zorder=0)
        ax.axvline(step - 0.5, color=TXT2, lw=1, zorder=1)
        for c, i, lab in ((C_R, 0, "R gain"), (C_B, 2, "B gain")):
            ax.hlines(fpp[i], -0.5, step - 0.5, colors=c, linestyles=(0, (4, 3)), lw=1.2, alpha=0.8, zorder=2)
            ax.hlines(fp[i], step - 0.5, len(g) - 0.5, colors=c, linestyles=(0, (4, 3)), lw=1.2, alpha=0.8, zorder=2)
            ax.plot(k, g[:, i], color=c, lw=2, marker="o", ms=4.5, mec=SURF, mew=1.2, zorder=3, label=lab)
            above = g[-1, i] >= g[-1, 2 - i]
            ax.annotate(f"{lab} {g[-1, i]} (fixed pt {fp[i]})", (k[-1], g[-1, i]), xytext=(0, 8 if above else -14),
                        textcoords="offset points", ha="right", fontsize=8, color=TXT)
        cv = fig[n].get("conv")
        if cv is not None:
            ax.axvline(cv, color=TXT2, lw=0.8, ls=":", zorder=1)
            ax.text(cv + 0.1, 0.10, f" converged: frame {cv}\n (+{cv - step} after step)",
                    transform=ax.get_xaxis_transform(), fontsize=8, color=TXT2)
        ax.text(step - 0.4, 0.02, " illuminant step", transform=ax.get_xaxis_transform(), fontsize=8, color=TXT2)
        ax.set_title(TITLES.get(n, n), fontsize=10, color=TXT, loc="left")
        ax.set_xlabel("frame", fontsize=9, color=TXT2)
        ax.set_ylabel("gain (u4.8, 256 = 1.0)", fontsize=9, color=TXT2)
        ax.set_xlim(-0.5, len(g) - 0.5)
        ax.set_xticks(k)
        ax.grid(axis="y", color=GRID, lw=0.8)
        ax.tick_params(colors=TXT2, labelsize=8)
        for s in ("top", "right"):
            ax.spines[s].set_visible(False)
        for s in ("left", "bottom"):
            ax.spines[s].set_color(GRID)
    h, l = axs[0].get_legend_handles_labels()
    from matplotlib.lines import Line2D
    h.append(Line2D([], [], color=TXT2, ls=(0, (4, 3)), lw=1.2))
    l.append("gray-world fixed point (pre / post step)")
    f.legend(h, l, loc="upper center", ncol=3, frameon=False, fontsize=8.5, labelcolor=TXT,
             bbox_to_anchor=(0.5, 0.95))
    f.suptitle("AWB firmware loop on the RTL (cocotb/Icarus): WB gains per frame, G fixed at 256",
               fontsize=11, color=TXT, y=0.995)
    f.tight_layout(rect=(0, 0, 1, 0.90))
    f.savefig(path, facecolor=SURF, bbox_inches="tight")
    plt.close(f)
    print(f"  wrote {path}")


def loop_gif(d, path, step, decode, scale=3, fps=3):
    import cv2
    from PIL import Image
    frames = []
    for k in range(len(d["g"])):
        rgb = decode(d["tdata"][k])
        big = cv2.resize(rgb, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)
        bar = np.full((44, big.shape[1], 3), 255, np.uint8)
        g = d["g"][k]
        state = "before step" if k < step else "after step (R x0.8, B x1.5)"
        cv2.putText(bar, f"frame {k:2d}  {state}", (8, 17), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (25, 25, 25), 1, cv2.LINE_AA)
        cv2.putText(bar, f"gains R {g[0]}  G {g[1]}  B {g[2]}   (RTL output)", (8, 37),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (25, 25, 25), 1, cv2.LINE_AA)
        frames.append(Image.fromarray(np.concatenate([bar, big], 0)))
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=int(1000 / fps), loop=0, optimize=True)
    print(f"  wrote {path} ({len(frames)} frames)")
