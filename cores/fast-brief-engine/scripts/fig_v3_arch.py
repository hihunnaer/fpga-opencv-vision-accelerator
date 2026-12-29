#!/usr/bin/env python3
"""docs/img/v3_arch.png: block diagram of fbe_top_v3 (v3.0) = fbe_top_v2 (unchanged ORB front end)
+ fbe_v3_adapter + fbe_bfm (cv2.BFMatcher-exact brute-force Hamming matcher).
Same drawing style as the v1 architecture figure in scripts/make_figures.py. No inputs; run:
    python3 scripts/fig_v3_arch.py [--out docs/img/v3_arch.png]"""
import argparse
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyBboxPatch  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
C_ORANGE = "#f47230"
INK, INK2 = "#191919", "#666666"
F_IO, F_V2, F_BFM, F_CTL, F_GLUE = "#eef4fc", "#e6f7f2", "#fdeee6", "#f2f2f2", "#ffffff"
LINE = 1.45      # height of one 7.6 pt text line in data units
TITLE = 1.9      # height of the bold title line


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "docs", "img", "v3_arch.png"))
    a = ap.parse_args()

    fig, ax = plt.subplots(figsize=(17, 7.8), dpi=110)
    ax.set_xlim(0, 171)
    ax.set_ylim(-1, 75)
    ax.axis("off")

    def box(x, y, w, h, title, sub="", fc="#ffffff", ec=INK2, lw=1.1):
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.25,rounding_size=1.2",
                                    fc=fc, ec=ec, lw=lw))
        cy = y + h / 2
        n = sub.count("\n") + 1 if sub else 0
        total = TITLE + (0.7 + n * LINE if n else 0)
        ax.text(x + w / 2, cy + total / 2 - TITLE / 2, title, ha="center", va="center",
                fontsize=9.5, weight="bold", color=INK)
        if sub:
            ax.text(x + w / 2, cy - total / 2 + n * LINE / 2, sub, ha="center", va="center",
                    fontsize=7.4, color=INK2, linespacing=1.15)

    def arrow(p, q, label="", color=INK2, ls="-", dx=0.0, dy=1.2, ha="center"):
        ax.annotate("", xy=q, xytext=p, arrowprops=dict(arrowstyle="-|>", color=color, lw=1.2,
                                                        ls=ls, shrinkA=0, shrinkB=0))
        if label:
            ax.text((p[0] + q[0]) / 2 + dx, (p[1] + q[1]) / 2 + dy, label, ha=ha, va="center",
                    fontsize=7.4, color=color)

    ax.text(83, 73, "fbe_top_v3 (v3.0): image -> v2 ORB front end -> cv2.BFMatcher-exact matcher -> matches",
            ha="center", fontsize=11.5, weight="bold", color=INK)
    ax.text(83, 70, "sequence mode: frame k-1 = train set, frame k = query set; "
            "frame k is loaded at the same time as the train set for frame k+1",
            ha="center", fontsize=8.6, color=INK2)

    # ---- top row: video in -> v2 front end -> output mux -> AXIS out
    yT, hT = 50, 14
    box(1, yT, 15, hT, "image in", "AXIS 8-bit gray\ntuser = SOF\ntlast = EOL", F_IO)
    box(20, yT, 33, hT, "fbe_top_v2  (v2, unchanged)",
        "pyramid (NLEV = 2), FAST/NMS per level,\nORB orientation, steered BRIEF-256;\n"
        "record {level, x, y, score, valid, bin, desc}", F_V2)
    arrow((16.5, yT + hT / 2), (19.5, yT + hT / 2))
    box(128, yT, 20, hT, "output mux", "registered-ready skids;\nstate V2: v2 beats\nstate M: match FIFO", F_GLUE)
    box(152, yT, 18, hT, "AXIS out", "64-bit, per frame:\nv2 records, NLEV footers,\nmatch records,\n"
        "matcher footer (TLAST)", F_IO)
    arrow((148.5, yT + hT / 2), (151.5, yT + hT / 2))
    arrow((53.5, yT + hT / 2 + 2), (127.5, yT + hT / 2 + 2),
          "v2 beats forwarded unchanged (TLAST cleared), so the host knows (level, x, y) of every index i / j",
          dy=1.6)

    # ---- adapter
    box(20, 24, 33, 18, "fbe_v3_adapter",
        "keeps VALID records only;\ni / j = rank in stream order;\nthe 4 descriptor words go to BOTH\n"
        "matcher inputs in lockstep;\nframe end -> terminator beat", F_GLUE)
    arrow((36.5, yT - 0.5), (36.5, 42.5), "fork", dx=1.0, dy=0, ha="left")

    # ---- fbe_bfm enclosure: three columns
    bx, by, bw, bh = 57, 1, 67, 45
    ax.add_patch(FancyBboxPatch((bx, by), bw, bh, boxstyle="round,pad=0.3,rounding_size=1.6",
                                fc="#fffaf6", ec=C_ORANGE, lw=1.4, ls="--"))
    ax.text(bx + bw / 2, by + bh - 2.3, "fbe_bfm   (P = LANES: 4 inside fbe_top_v3, 16 standalone)",
            ha="center", va="center", fontsize=9.5, weight="bold", color=C_ORANGE)
    cA, cB, cC, cw = 59.5, 81.5, 103.5, 18.5
    r1, r2, r3, ch = 30, 17, 3, 10.5
    box(cA, r1, cw, ch, "query in", "4 beats -> 256-bit query,\nheld max(4, ceil(M/P)) clk", F_BFM)
    box(cA, r2, cw, ch, "train store", "2 BRAM banks (ping-pong),\ntrain j in lane j % P", F_BFM)
    box(cB, r2, cw, r1 + ch - r2, "XOR + popcount", "P (query, train) pairs\nper clock;\n"
        "4-stage adder tree:\n64 nibble counts\n-> 16 -> 4 -> 1", F_BFM)
    box(cC, r2, cw, r1 + ch - r2, "top-2 tree", "log2(P) levels of\n(d, j) compares,\nstrict <: lower index\n"
        "wins ties; then a running\ntop-2 over groups", F_BFM)
    box(cB, r3, cw, ch, "crossCheck table", "bq[j] = (d, i), strict <;\nreplay: keep i iff\nbq[f(i)].idx == i",
        F_BFM)
    box(cC, r3, cw, ch, "records + footer", "ratio: den*d1 < num*d2;\nmatch / knn2 / crossCheck;\n"
        "16-entry FIFO, credits", F_BFM)
    arrow((cA + cw + 0.4, r1 + ch / 2), (cB - 0.4, r1 + ch / 2))
    arrow((cA + cw + 0.4, r2 + ch / 2), (cB - 0.4, r2 + ch / 2), "P rows", dy=1.3)
    arrow((cB + cw + 0.4, (r2 + r1 + ch) / 2), (cC - 0.4, (r2 + r1 + ch) / 2), "P d", dy=1.3)
    arrow((cB + cw / 2, r2 - 0.4), (cB + cw / 2, r3 + ch + 0.4), "per-pair d", dx=1.0, dy=0, ha="left")
    arrow((cC + cw / 2, r2 - 0.4), (cC + cw / 2, r3 + ch + 0.4), "f(i), d1, d2", dx=1.0, dy=0, ha="left")
    arrow((cB + cw + 0.4, r3 + ch / 2), (cC - 0.4, r3 + ch / 2), "replay", dy=1.3)

    # adapter -> engine inputs
    arrow((53.5, 37), (cA - 0.4, r1 + ch / 2), "query", dy=1.6)
    arrow((53.5, 29), (cA - 0.4, r2 + ch / 2), "train", dy=-1.9)

    # match FIFO
    box(128, 20, 20, 14, "match FIFO", "1024 x 65 (fbe_v3_fifo),\ndrained after the\nframe's v2 TLAST", F_GLUE)
    arrow((cC + cw + 0.4, r3 + ch / 2), (127.6, 23))
    arrow((138, 34.5), (138, yT - 0.5))

    # CSR
    box(1, 2, 51, 15, "AXI4-Lite  (fbe_v3_regs)",
        "0x00..0x7F -> fbe_v2_regs (unchanged); 0x80.. V3_ID,\nMCTRL (mode, ratio_en, RESTART, ABORT_FLUSH),\n"
        "RATIO num/den, MINFO, MFTR, MFRAMES, MSTAT;\nmatcher config captured per frame at SOF", F_CTL)
    arrow((52.5, 9), (bx - 0.6, 9), "cfg", ls=":", dy=1.4)
    ax.text(149, 9, "green = v2 front end (v2.0)\norange = v3 matcher engine\nwhite = v3 glue logic",
            ha="center", va="center", fontsize=7.6, color=INK2, linespacing=1.4)

    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    fig.savefig(a.out, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    print("[fig_v3_arch]", a.out)


if __name__ == "__main__":
    main()
