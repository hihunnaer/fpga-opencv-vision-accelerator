#!/usr/bin/env python3
"""CSI-2 figures (v2.0):
  docs/img/csi2_lanes.png  one long packet on 4 lanes as the receiver sees it: hs_active windows,
                           per-lane bit phase and skew (from golden/csi2.py), merged byte order
  docs/img/csi2_e2e.png    the real 1920x1080 RAW12 capture sent over 4 CSI-2 lanes through the RTL
                           receiver and ISP (cocotb-free Verilator run of the csi2_e2e gate), next
                           to RAW -> ISP twin, and their difference (all zero)
"""
from __future__ import annotations

import glob
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "golden"), os.path.join(ROOT, "scripts"), os.path.join(ROOT, "tb", "verilator"),
                os.path.join(ROOT, "tb", "csi2")]
import csi2 as C  # noqa: E402

IMG = os.path.join(ROOT, "docs", "img")


def lanes_figure():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    rng = np.random.default_rng(5)
    px = list(rng.integers(0, 4096, 8))
    pk = C.long_packet(0, C.DT_RAW12, C.pack_line(px, 12))
    data, hs, phases = C.build_stream([pk], 4, rng, skew_max=3, lp_gap=(3, 3))
    n = len(data)
    fig, ax = plt.subplots(1, 1, figsize=(12, 3.6), dpi=130)
    for l in range(4):
        y0 = 3 - l
        h = (hs >> l) & 1
        ax.fill_between(np.arange(n + 1), y0, y0 + 0.8 * np.r_[h, h[-1]], step="post", color="#2a6fdb", alpha=0.25)
        for t in range(n):
            if h[t]:
                ax.text(t + 0.5, y0 + 0.4, f"{(int(data[t]) >> (8 * l)) & 0xFF:02X}", ha="center", va="center",
                        fontsize=6.5, family="monospace")
        ax.text(-0.6, y0 + 0.4, f"lane {l}\nphase {phases[l]}", ha="right", va="center", fontsize=8)
    ax.set_xlim(-4, n)
    ax.set_ylim(-0.3, 4)
    ax.set_yticks([])
    ax.set_xlabel("byte clock")
    ax.set_title("One RAW12 long packet (16 B header+payload+CRC) on 4 lanes: deserializer words with random bit "
                 "phase and lane skew\n(shaded = hs_active; the aligner finds 0xB8 at any phase, the merger restores "
                 "the round-robin byte order)", fontsize=9)
    fig.tight_layout()
    fig.savefig(os.path.join(IMG, "csi2_lanes.png"))
    plt.close(fig)


def decode_tdata(td, cfg, h, w):
    import cv2
    td = np.asarray(td, np.int64).reshape(h, w)
    import isp_ref as R
    mode = R.csc_mode(cfg)
    if mode == 1:      # RGB: [7:0] G, [15:8] B, [23:16] R
        return np.stack([(td >> 16) & 255, td & 255, (td >> 8) & 255], -1).astype(np.uint8)
    ycc = np.stack([td & 255, (td >> 16) & 255, (td >> 8) & 255], -1).astype(np.uint8)
    return cv2.cvtColor(ycc, cv2.COLOR_YCrCb2RGB)


def e2e_figure():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import isp_ref as R
    import run_csi2 as T
    runs = sorted(glob.glob(os.path.join(ROOT, "build", "csi2", "runs", "real_*1920x1080*")))
    if not runs:
        print("[csi2_figures] no 1080p e2e run found; e2e figure skipped")
        return
    d = runs[0]
    real = {n[:24]: (n, raw, cfg) for n, raw, cfg in T.real_frames()}
    name = next(n for n in real if n in os.path.basename(d))
    js, raw, cfg = real[name]
    h, w = raw.shape
    isp = np.fromfile(os.path.join(d, "isp.bin"), np.uint32)[:h * w] & 0xFFFFFF
    exp = R.run_chain(raw, cfg)["tdata"].reshape(-1)
    a = decode_tdata(isp, cfg, h, w)
    b = decode_tdata(exp, cfg, h, w)
    diff = int((isp.astype(np.int64) != exp.astype(np.int64)).sum())
    fig, ax = plt.subplots(1, 2, figsize=(13, 4.2), dpi=120)
    ax[0].imshow(a)
    ax[0].set_title(f"{js}: 12-bit RAW -> CSI-2 TX model (4 lanes) -> RTL CSI-2 RX -> RTL ISP", fontsize=8)
    ax[1].imshow(b)
    ax[1].set_title(f"same RAW -> ISP twin directly ({diff} of {h * w} pixels differ)", fontsize=8)
    for x in ax:
        x.axis("off")
    fig.suptitle("v2.0: sensor byte stream to pixels, bit-exact (byte clock 100 MHz, ISP clock 74.25 MHz, simulated)",
                 fontsize=10)
    fig.tight_layout()
    fig.savefig(os.path.join(IMG, "csi2_e2e.png"))
    plt.close(fig)


def emb_figure():
    """v2.1: one frame's packet sequence with embedded-data lines, and the CSR window read back from
    the RTL after an e2e run next to the bytes the TX model sent."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import run_csi2 as T
    specs = {sp["name"]: sp for sp in T.e2e_specs() if sp.get("emb") and sp["emb"][-1]}
    runs = [n for n in sorted(specs) if os.path.exists(os.path.join(ROOT, "build", "csi2", "runs", n, "regs.txt"))]
    if not runs:
        print("[csi2_figures] no e2e run with embedded data; embedded figure skipped")
        return
    name = max(runs, key=lambda n: (len(specs[n]["emb"][-1]), len(specs[n]["emb"][-1][0])))
    sp = specs[name]
    regs = dict(l.split() for l in open(os.path.join(ROOT, "build", "csi2", "runs", name, "regs.txt")))
    words = [int(regs[f"emb_d{i}"]) for i in range(8)]
    got = [(w >> (8 * j)) & 0xFF for w in words for j in range(4)]
    tx = (list(sp["emb"][-1][0]) + [0] * 32)[:32]
    info = int(regs["emb_info"])
    H, W = sp["frames"][-1].shape
    fig = plt.figure(figsize=(13, 5.2), dpi=120)
    ax = fig.add_axes([0.04, 0.62, 0.92, 0.28])
    seq = [("FS", "#888")] + [(f"EMB {len(e)} B", "#d98c1f") for e in sp["emb"][-1]] + \
          [(f"line {y}", "#2a6fdb") for y in range(min(H, 6))] + ([("...", "#fff")] if H > 6 else []) + [("FE", "#888")]
    x = 0
    for k, (lab, col) in enumerate(seq):
        w = 1.6 if lab.startswith(("EMB", "line")) else 0.8
        ax.add_patch(plt.Rectangle((x, 0), w, 1, color=col, alpha=0.85 if col != "#fff" else 0))
        ax.text(x + w / 2, 0.5, lab, ha="center", va="center", fontsize=8, color="white" if col != "#fff" else "k")
        if k == 1 and lab.startswith("EMB"):
            ax.annotate("captured (first after FS)", (x + w / 2, 1.0), (x + w / 2 + 1.5, 1.6), fontsize=8,
                        arrowprops=dict(arrowstyle="->"))
        x += w + 0.25
    ax.set_xlim(-0.2, x)
    ax.set_ylim(-0.2, 2.0)
    ax.axis("off")
    ax.set_title(f"{name}: last frame as sent (one HS burst per packet); embedded data never reaches the ISP",
                 fontsize=9)
    ax2 = fig.add_axes([0.12, 0.1, 0.85, 0.4])
    arr = np.array([tx, got])
    ax2.imshow(arr, cmap="viridis", aspect="auto", vmin=0, vmax=255)
    for r in range(2):
        for c in range(32):
            ax2.text(c, r, f"{arr[r, c]:02X}", ha="center", va="center", fontsize=6.5,
                     color="white" if arr[r, c] < 140 else "black", family="monospace")
    ax2.set_yticks([0, 1])
    ax2.set_yticklabels(["TX model payload", "RTL CSR EMB_DATA"], fontsize=8)
    ax2.set_xticks(range(0, 32, 4))
    ax2.set_xlabel("byte", fontsize=8)
    same = tx == got
    ax2.set_title(f"CSR window after the run: {'identical' if same else 'DIFFERENT'} (32 bytes); EMB_INFO: WC "
                  f"{info & 0xFFFF}, CRC ok {(info >> 16) & 1}, truncated {(info >> 17) & 1}, valid {(info >> 18) & 1}",
                  fontsize=9)
    fig.suptitle("v2.1: CSI-2 embedded data (DT 0x12) captured into the CSR, RTL simulation", fontsize=10)
    fig.savefig(os.path.join(IMG, "csi2_embedded.png"))
    plt.close(fig)


def yuv_figure():
    """v2.2: a realistic YUV422 frame (a real capture's YCbCr 4:2:2 from the ISP twin) sent as CSI-2
    YUV422 8-bit over 4 lanes; the RTL output bytes decoded with OpenCV (COLOR_YUV2RGB_UYVY)."""
    import cv2
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import run_csi2 as T
    runs = sorted(glob.glob(os.path.join(ROOT, "build", "csi2", "runs", "yuvreal_*")))
    if not runs:
        print("[csi2_figures] no YUV422 real run; YUV figure skipped")
        return
    d = runs[0]
    spec = next(sp for sp in T.e2e_specs() if sp["name"] == os.path.basename(d))
    src = spec["frames"][0]
    h, w = src.shape
    out = np.fromfile(os.path.join(d, "isp.bin"), np.uint32)[:h * w]
    got = (out & 0xFFFF).astype(np.int64).reshape(h, w)
    def uyvy(px):
        b = np.zeros((h, 2 * w), np.uint8)
        b[:, 0::2] = (px >> 8) & 0xFF
        b[:, 1::2] = px & 0xFF
        return b
    sb, gb = uyvy(src), uyvy(got)
    nbad = int((sb != gb).sum())
    # full-range BT.601 (the ISP's own CSC = cv2.COLOR_RGB2YCrCb); chroma repeated over the pixel pair
    yy = gb[:, 1::2]
    cb = np.repeat(gb[:, 0::4], 2, axis=1)
    cr = np.repeat(gb[:, 2::4], 2, axis=1)
    rgb = cv2.cvtColor(np.stack([yy, cr, cb], -1), cv2.COLOR_YCrCb2RGB)
    fig, ax = plt.subplots(1, 3, figsize=(15, 4.4), dpi=110, gridspec_kw=dict(width_ratios=[1, 1, 0.6]))
    ax[0].imshow(rgb)
    ax[0].set_title("RTL m_axis bytes (U Y V Y) decoded, full-range BT.601 (colour = that capture's fixed WB)",
                    fontsize=8)
    ax[1].imshow(gb[:, 0::2][:, ::1], cmap="gray")
    ax[1].set_title("chroma bytes as received (Cb / Cr interleaved)", fontsize=8)
    for x in ax[:2]:
        x.axis("off")
    ax[2].axis("off")
    ax[2].text(0, 0.95, "CSI-2 YUV422 8-bit (DT 0x1E)", fontsize=10, weight="bold", va="top")
    ax[2].text(0, 0.8, f"{w}x{h}, 4 lanes, byte clk 100 MHz,\nISP clk 74.25 MHz, 70 % TREADY\n\n"
               f"wire order U0 Y0 V0 Y1 (V4L2 UYVY)\noutput beat {{8'h00, C, Y}} = ISP 4:2:2 format\n"
               f"(Bayer ISP bypassed)\n\nsource bytes: {sb.size:,}\nbytes differing: {nbad}", fontsize=9, va="top",
               family="monospace")
    fig.suptitle("v2.2: YUV422 through the RTL CSI-2 receiver, byte-exact (source: a real capture's YCbCr 4:2:2 "
                 "from the ISP twin)", fontsize=10)
    fig.tight_layout()
    fig.savefig(os.path.join(IMG, "csi2_yuv.png"))
    plt.close(fig)


# v2.5: the first coverage measurement of the receiver (e2e + 1000 error seeds, before the lane_ce,
# CSR read-back and write-1-to-clear tests were added), per file: hit / total line points
COV_FIRST = {"csi2_afifo.sv": (16, 16), "csi2_aligner.sv": (15, 16), "csi2_crc.sv": (10, 10), "csi2_ecc.sv": (6, 6),
             "csi2_gcnt.sv": (9, 9), "csi2_merge.sv": (36, 36), "csi2_packet.sv": (66, 68), "csi2_rx.sv": (99, 112),
             "csi2_unpack.sv": (35, 36)}


def coverage_figure():
    """v2.5: CSI-2 receiver line coverage per file, first measurement vs. after the tests it prompted."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    p = os.path.join(ROOT, "reports", "coverage", "csi2_line_coverage.json")
    if not os.path.exists(p):
        print("[csi2_figures] no csi2 coverage report; coverage figure skipped")
        return
    cov = json.load(open(p))
    names = list(COV_FIRST)
    now = {os.path.basename(k): v for k, v in cov["files"].items()}
    first = [100.0 * h / t for h, t in COV_FIRST.values()]
    final = [now.get(n, {}).get("pct", 0.0) for n in names]
    tot_first = 100.0 * sum(h for h, _ in COV_FIRST.values()) / sum(t for _, t in COV_FIRST.values())
    ink, ink2, grid = "#191919", "#666666", "#e5e5e5"
    fig, ax = plt.subplots(figsize=(9.5, 5.2), dpi=130)
    y = np.arange(len(names))
    h = 0.36
    ax.barh(y - h / 2 - 0.01, first, height=h, color="#257de0", label=f"first measurement ({tot_first:.2f} %)")
    ax.barh(y + h / 2 + 0.01, final, height=h, color="#f47230", label=f"after the new tests ({cov['pct']:.2f} %)")
    ax.axvline(95, color=ink2, lw=1, ls="--")
    ax.text(94.8, -0.75, "target 95 %", color=ink2, fontsize=8, ha="right", va="center")
    for i, (a, b) in enumerate(zip(first, final)):
        if a < 100:
            ax.text(a - 0.3, i - h / 2, f"{a:.1f}", va="center", ha="right", fontsize=7.5, color="white")
        if b < 100:
            ax.text(b - 0.3, i + h / 2, f"{b:.1f}", va="center", ha="right", fontsize=7.5, color="white")
    ax.set_yticks(y)
    ax.set_yticklabels([n.replace(".sv", "") for n in names], fontsize=9, color=ink)
    ax.invert_yaxis()
    ax.set_xlim(80, 100.5)
    ax.set_xlabel("line-coverage points hit (%)", fontsize=9, color=ink2)
    ax.tick_params(colors=ink2, labelsize=8)
    ax.grid(axis="x", color=grid, lw=0.8)
    ax.set_axisbelow(True)
    for s in ("top", "right", "left"):
        ax.spines[s].set_visible(False)
    ax.spines["bottom"].set_color(grid)
    ax.set_ylim(len(names) - 0.4, -1.1)
    ax.legend(loc="lower left", bbox_to_anchor=(0.0, 1.0), ncol=2, fontsize=8.5, frameon=False)
    fig.suptitle(f"v2.5: CSI-2 receiver line coverage over {cov['runs']} RTL runs ({cov['hit']}/{cov['total']} "
                 f"points); the gaps were lane_ce, CSR read-back and STATUS clear", fontsize=9.5, color=ink, x=0.02,
                 ha="left")
    fig.tight_layout()
    fig.savefig(os.path.join(IMG, "csi2_coverage.png"), facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    os.makedirs(IMG, exist_ok=True)
    lanes_figure()
    e2e_figure()
    emb_figure()
    yuv_figure()
    coverage_figure()
    print("[csi2_figures] done")
