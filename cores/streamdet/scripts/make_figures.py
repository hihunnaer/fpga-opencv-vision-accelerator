"""README figures (documentation only; no gate depends on them).

  python3 scripts/make_figures.py            -> docs/img/arch.png + arch.svg, docs/img/latency_lines.png

* arch: block diagram of the generated top; per-layer SIMD / PE / fold / interval and FIFO depths
  are read from rtl/generated/F{16,4}/params.json, so the figure follows `make gen`.
* latency_lines: per-detection latency (input lines) vs cell row, from the `stream128` runs of the
  Verilator regression (build/regress/F*_stream128 logs, computed with the regression's own
  tb/verilator/run_regress.latency()). Needs `make test-sys` to have run; skipped otherwise.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "img"
C16, C4 = "#257de0", "#f47230"        # categorical slots 1, 2 (F=16, F=4)
INK, INK2, GRID = "#191919", "#666666", "#d9d9d9"
plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 9, "axes.edgecolor": INK2,
                     "axes.labelcolor": INK, "xtick.color": INK2, "ytick.color": INK2})


def params(F):
    return json.loads((ROOT / f"rtl/generated/F{F}/params.json").read_text())


# ----------------------------------------------------------------------------- architecture
def arch():
    p16, p4 = params(16), params(4)
    L16 = {l["name"]: l for l in p16["layers"]}
    L4 = {l["name"]: l for l in p4["layers"]}
    fig, ax = plt.subplots(figsize=(16.5, 6.4))
    ax.set_xlim(0, 165); ax.set_ylim(0, 64); ax.axis("off")

    FILL = {"io": "#eeeeee", "conv": "#dbe9fa", "pool": "#f3f3f3", "fifo": "#fff4dc", "post": "#e3f5ee",
            "csr": "#efeafc"}

    def box(x, y, w, h, title, sub="", kind="conv", tsize=9.5):
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.25,rounding_size=1.2",
                                    fc=FILL[kind], ec=INK2, lw=1))
        ax.text(x + w / 2, y + h - 2.2, title, ha="center", va="top", fontsize=tsize, weight="bold", color=INK)
        if sub:
            ax.text(x + w / 2, y + h - 5.6, sub, ha="center", va="top", fontsize=7.6, color=INK2, linespacing=1.35)
        return (x, y, w, h)

    def arrow(a, b, txt="", dy=0.0, style="-|>", ls="-", col=INK, rad=0.0):
        ar = FancyArrowPatch(a, b, arrowstyle=style, mutation_scale=11, lw=1.1, color=col, ls=ls,
                             connectionstyle=f"arc3,rad={rad}")
        ax.add_patch(ar)
        if txt:
            ax.text((a[0] + b[0]) / 2, (a[1] + b[1]) / 2 + 1.0 + dy, txt, ha="center", va="bottom",
                    fontsize=7, color=INK2)

    def conv_sub(n, k):
        a, b = L16[n], L4[n]
        f = lambda l, c: f"F={c}: SIMD {l['simd']} x PE {l['pe']}\nfold {l['fold']} / T {l['interval']}"
        return f(a, 16) + "\n" + f(b, 4)

    def fifo_sub(name):
        return f"depth {p16['fifos'][name]['depth']} / {p4['fifos'][name]['depth']}\n(F=16 / F=4)"

    convs = {"L1": "1->8", "L2": "8->16", "L3": "16->32", "L4": "32->32", "L5": "32->14"}
    H = 17
    # ---- row 1
    y1 = 40
    blocks1 = []
    x = 1
    blocks1.append(box(x, y1 + 2, 11, H - 4, "s_axis", "8-bit pixel\nSOF / EOL", "io")); x += 14
    blocks1.append(box(x, y1, 14, H, "sd_in_stage", "registered TREADY\nprotocol check\nzero-fill on error", "io")); x += 17
    for n, nxt in (("L1", "L1->L2"), ("L2", "L2->L3")):
        blocks1.append(box(x, y1, 21, H, f"{n} conv3x3 {convs[n]}", "3-slot line buffer\n" + conv_sub(n, None)))
        x += 23.5
        blocks1.append(box(x, y1 + 2, 9, H - 4, "pool", "2x2 max\nW/2 line buf", "pool")); x += 11.5
        blocks1.append(box(x, y1 + 2, 10, H - 4, "FIFO", fifo_sub(nxt), "fifo")); x += 12.5
    for a, b in zip(blocks1, blocks1[1:]):
        arrow((a[0] + a[2] + 0.3, y1 + H / 2), (b[0] - 0.3, y1 + H / 2))
    # ---- row 2
    y2 = 12
    blocks2 = []
    x = 1
    blocks2.append(box(x, y2, 21, H, f"L3 conv3x3 {convs['L3']}", "3-slot line buffer\n" + conv_sub("L3", None)))
    x += 23.5
    blocks2.append(box(x, y2 + 2, 9, H - 4, "pool", "2x2 max\nW/2 line buf", "pool")); x += 11.5
    blocks2.append(box(x, y2 + 2, 10, H - 4, "FIFO", fifo_sub("L3->L4"), "fifo")); x += 12.5
    blocks2.append(box(x, y2, 21, H, f"L4 conv3x3 {convs['L4']}", "3-slot line buffer\n" + conv_sub("L4", None)))
    x += 23.5
    blocks2.append(box(x, y2 + 2, 10, H - 4, "FIFO", fifo_sub("L4->L5"), "fifo")); x += 12.5
    blocks2.append(box(x, y2, 21, H, f"L5 conv1x1 {convs['L5']}", "head: 10 logits + w, h (int16)\n"
                       + conv_sub("L5", None)))
    x += 23.5
    blocks2.append(box(x, y2, 16, H, "sd_peak", "argmax + 3x3 NMS\n2-row cell buffer\nscore > THRESH", "post"))
    x += 18.5
    blocks2.append(box(x, y2, 16, H, "sd_det_fmt", "64-bit packets\nfooter + DROPPED\nout FIFO 16", "post"))
    for a, b in zip(blocks2, blocks2[1:]):
        arrow((a[0] + a[2] + 0.3, y2 + H / 2), (b[0] - 0.3, y2 + H / 2))
    # wrap arrow row1 last FIFO -> L3
    last = blocks1[-1]
    xa, xb, ym = last[0] + last[2] / 2, blocks2[0][0] + blocks2[0][2] / 2, (y1 + y2 + H) / 2
    ax.plot([xa, xa, xb], [y1 + 1.6, ym, ym], color=INK, lw=1.1)
    arrow((xb, ym), (xb, y2 + H + 0.4))
    fmt = blocks2[-1]
    ax.text(fmt[0] + fmt[2] / 2, y2 - 1.5, "m_axis_det  (64 b, TLAST = footer)", ha="center", va="top",
            fontsize=8, color=INK, weight="bold")
    arrow((fmt[0] + fmt[2] / 2, y2 - 0.3), (fmt[0] + fmt[2] / 2, y2 - 1.3), style="-")
    # CSR
    csr = box(134, y1 + 1, 29, H - 2, "sd_axil_csr (AXI4-Lite)",
              "IMG_W / IMG_H: SLVERR if busy/illegal\nTHRESH, STATUS, FRAME/DET/ERR/DROP,\nIN_STALL, FOOTER counters", "csr",
              tsize=8.5)
    arrow((csr[0] + 4, csr[1] - 0.3), (blocks2[-2][0] + 10, y2 + H + 0.3), "THRESH", ls="--", col=INK2)
    arrow((csr[0] + 18, csr[1] - 0.3), (blocks2[-1][0] + 10, y2 + H + 0.3), "", ls="--", col=INK2)
    ax.text(csr[0] + 14.5, csr[1] + csr[3] + 1.0, "cfg W, H -> every block\n(own row/col counters)",
            ha="center", fontsize=7, color=INK2)
    # frame-info
    ax.text(82, 62.2, "frame-info FIFO (DROPPED flag, 1 b x 8): sd_in_stage -> sd_det_fmt",
            ha="center", fontsize=7.5, color=INK2, style="italic")
    tot = f"MAC/clk: F=16 {p16['total_macs_per_clk']}, F=4 {p4['total_macs_per_clk']}   |   " \
          "T = input-pixel interval of the layer (F, 4F, 16F, 64F, 64F)   |   no frame buffer"
    ax.text(82, 2.0, tot, ha="center", fontsize=8, color=INK)
    fig.savefig(OUT / "arch.png", dpi=110, bbox_inches="tight", facecolor="white")
    fig.savefig(OUT / "arch.svg", bbox_inches="tight", facecolor="white")
    plt.close(fig)
    print("wrote docs/img/arch.png, arch.svg")


# ----------------------------------------------------------------------------- latency
def latency_fig():
    sys.path.insert(0, str(ROOT / "tb" / "verilator"))
    try:
        import run_regress  # noqa: E402  (read-only reuse of the regression's latency definition)
        meta = json.loads((ROOT / "build/vec/stream/meta.json").read_text())
        lat = {F: run_regress.latency(F, meta) for F in (16, 4)}
    except Exception as e:  # logs absent on a fresh checkout
        print(f"latency figure skipped ({e}); run `make test-sys` first")
        return
    fig, ax = plt.subplots(figsize=(8.2, 4.2))
    H = 128
    rows = np.arange(16)
    # frame-at-a-time reference: lines until the end of the frame (capture only, compute excluded)
    ax.plot(rows, H - (8 * rows + 8), color=GRID, lw=2, zorder=1)
    ax.text(1.2, H - 16 - 2, "frame-buffered design: wait until the frame ends\n"
            "(lower bound, compute time excluded)", color=INK2, fontsize=8, va="top")
    ax.axhline(40, color=INK, ls="--", lw=1)
    ax.text(15.4, 41.5, "gate: 40 lines", ha="right", fontsize=8, color=INK)
    ax.axhline(23, color=INK2, ls=":", lw=1)
    ax.text(15.4, 19.0, "data-dependency floor: 23 lines\n(3x3 NMS needs head row r+1)", ha="right", fontsize=8,
            color=INK2, va="top")
    for F, col, off in ((16, C16, -0.13), (4, C4, 0.13)):
        r = lat[F]
        cy = np.array([d["cell_y"] for d in r]); lt = np.array([d["lines_time"] for d in r])
        ax.scatter(cy + off, lt, s=16, color=col, alpha=0.75, lw=0, label=f"F={F}  ({len(r)} detections, "
                   f"max {lt.max():.1f})", zorder=3)
    ax.set_xlim(-0.5, 15.5); ax.set_ylim(0, 125)
    ax.set_xticks(range(16))
    ax.set_xlabel("cell row  (cell_y, 8 input lines each)")
    ax.set_ylabel("latency [input lines]\nlast input row of the cell -> m_axis beat")
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="y", color="#eeeeee", lw=0.6)
    ax.legend(frameon=False, loc="upper right", fontsize=8)
    ax.set_title("Detection latency, RTL (Verilator stream128: 32 frames 128x128, 1 px / F clk)",
                 fontsize=9.5, color=INK, loc="left")
    fig.tight_layout()
    fig.savefig(OUT / "latency_lines.png", dpi=120, facecolor="white")
    plt.close(fig)
    print("wrote docs/img/latency_lines.png")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    arch()
    latency_fig()
