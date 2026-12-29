"""make docs: figures and tables from RTL outputs and perf counters.

* docs/img/confusion_{m,w}.png — confusion matrices computed from the RTL outputs
* docs/img/waterfall.png + reports/cycles_per_layer.csv — measured vs modelled cycles
* docs/img/inter_diff.png — per-layer intermediate-tensor diff (RTL readback vs int_ref)
* docs/img/pe_activity.gif — from the harness PE-activity dump (if present)
"""
import csv
import glob
import json
import os
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VARIANT = os.environ.get("NPU_VARIANT", "B")
SFX = "_b" if VARIANT == "B" else ""
B = os.path.join(ROOT, "build")
IMG = os.path.join(ROOT, "docs", "img")
os.makedirs(IMG, exist_ok=True)
NAMES = {"m": ("Net-M (MNIST)", [str(i) for i in range(10)]),
         "w": ("Net-W (synthetic wafer)", ["none", "center", "donut", "edge-loc", "edge-ring", "loc",
                                          "near-full", "random", "scratch"])}
INK, MUTED = "#1f2328", "#59636e"
plt.rcParams.update({"font.size": 9, "axes.edgecolor": MUTED, "axes.labelcolor": INK,
                     "xtick.color": MUTED, "ytick.color": MUTED, "axes.spines.top": False,
                     "axes.spines.right": False})


def rtl_json(net):
    """Find the harness result entry for program prog_<net> (it may be the --prog2 of a run)."""
    for p in sorted(glob.glob(os.path.join(B, "*_rtl_result.json"))):
        j = json.load(open(p))
        for key in ("prog", "prog2"):
            if isinstance(j.get(key), dict) and j[key].get("name") == f"prog_{net}{SFX}":
                return j[key]
    return None


def confusion(net):
    title, labels = NAMES[net]
    meta = json.load(open(os.path.join(B, f"prog_{net}{SFX}", "meta.json")))
    n, k = meta["n_images"], meta["n_classes"]
    p = os.path.join(B, f"prog_{net}{SFX}_rtl_out.bin")
    if not os.path.exists(p):
        print("no RTL output for", net)
        return None
    out = np.fromfile(p, np.int8).reshape(n, 1 + k)
    y = np.fromfile(os.path.join(B, f"prog_{net}{SFX}", "labels.bin"), np.int32)
    cm = np.zeros((k, k), int)
    for t, pr in zip(y, out[:, 0]):
        cm[t, pr] += 1
    fig, ax = plt.subplots(figsize=(4.6, 4.2), dpi=150)
    ax.imshow(cm / cm.sum(1, keepdims=True), cmap="Blues", vmin=0, vmax=1)
    for i in range(k):
        for j in range(k):
            if cm[i, j]:
                ax.text(j, i, cm[i, j], ha="center", va="center", fontsize=7,
                        color="white" if cm[i, j] > 0.5 * cm[i].sum() else INK)
    ax.set_xticks(range(k), labels, rotation=45 if net == "w" else 0, ha="right" if net == "w" else "center")
    ax.set_yticks(range(k), labels)
    ax.set_xlabel("RTL prediction")
    ax.set_ylabel("label")
    acc = np.trace(cm) / cm.sum()
    ax.set_title(f"{title}: RTL top-1 {100 * acc:.2f}% ({np.trace(cm)}/{cm.sum()})", fontsize=9, color=INK)
    fig.tight_layout()
    fig.savefig(os.path.join(IMG, f"confusion_{net}.png"))
    plt.close(fig)
    np.savetxt(os.path.join(ROOT, "reports", f"confusion_{net}.csv"), cm, fmt="%d", delimiter=",")
    return cm


def waterfall():
    rows = []
    for net in ("m", "w"):
        meta = json.load(open(os.path.join(B, f"prog_{net}{SFX}", "meta.json")))
        r = rtl_json(net)
        meas = (r or {}).get("perf_layer") or [None] * len(meta["layers"])
        for i, L in enumerate(meta["layers"]):
            c = L["cycles"] or {}
            rows.append(dict(program=f"Net-{net.upper()}", layer=i, op=L["op"],
                             shape=f"{L['H']}x{L['W']}x{L['Cin']}->{L['Ho']}x{L['Wo']}x{L['Cout']}",
                             model_total=c.get("total"), measured_total=meas[i] if i < len(meas) else None,
                             mac_active=c.get("mac_active"), wload_stall=c.get("wload_stall"),
                             ppu=c.get("ppu"), pool=c.get("pool")))
    with open(os.path.join(ROOT, "reports", "cycles_per_layer.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    fig, axes = plt.subplots(1, 2, figsize=(9, 3.4), dpi=150, gridspec_kw=dict(width_ratios=[7, 5]))
    cols = {"mac_active": "#2f6fb0", "wload_stall": "#d08a2e", "ppu": "#3a9a6a", "pool": "#8a63b8"}
    lab = {"mac_active": "MAC active (K-tiles < last)", "wload_stall": "weight load / bubbles", "ppu": "last K-tile (MAC + fused PPU drain)", "pool": "pool"}
    for ax, net in zip(axes, ("M", "W")):
        rr = [r for r in rows if r["program"] == f"Net-{net}"]
        x = np.arange(len(rr))
        bottom = np.zeros(len(rr))
        for k in cols:
            v = np.array([r[k] or 0 for r in rr], float)
            if k == "mac_active":  # the last K-tile's issue cycles are counted as both MAC and PPU drain
                v = v - np.array([r["ppu"] or 0 for r in rr], float)
            ax.bar(x, v, bottom=bottom, color=cols[k], width=0.62, label=lab[k] if net == "M" else None)
            bottom += v
        tot = np.array([r["model_total"] or 0 for r in rr], float)
        other = tot - bottom
        ax.bar(x, other, bottom=bottom, color="#c9ced6", width=0.62, label="setup / pipeline fill" if net == "M" else None)
        meas = [r["measured_total"] for r in rr]
        ax.scatter(x, [m if m is not None else np.nan for m in meas], marker="_", s=260, color=INK, zorder=5,
                   label="RTL counter" if net == "M" else None)
        for xi, t, m in zip(x, tot, meas):
            ax.text(xi, t * 1.02 + 30, f"{int(t)}", ha="center", va="bottom", fontsize=7, color=INK)
        ax.set_xticks(x, [f"L{r['layer']}\n{r['op']}" for r in rr], fontsize=7)
        ax.set_title(f"Net-{net} per-layer cycles (model bars, RTL ticks)", fontsize=9, color=INK)
        ax.set_ylabel("cycles")
    fig.legend(loc="lower center", ncol=6, frameon=False, fontsize=7)
    fig.tight_layout(rect=(0, 0.08, 1, 1))
    fig.savefig(os.path.join(IMG, "waterfall.png"))
    plt.close(fig)
    return rows


def inter_diff():
    fig, ax = plt.subplots(figsize=(6, 2.6), dpi=150)
    ok = False
    for net, mk in (("m", "o"), ("w", "s")):
        r = rtl_json(net)
        if not r or "readback_per_layer" not in r:
            continue
        ok = True
        d = r["readback_per_layer"]
        ls = sorted(d, key=int)
        ax.plot([int(k) for k in ls], [d[k]["mismatch"] for k in ls], marker=mk,
                label=f"Net-{net.upper()}: {sum(d[k]['compared'] for k in ls):,} bytes compared")
    if not ok:
        plt.close(fig)
        return
    ax.set_ylim(-0.5, 5)
    ax.set_xlabel("layer")
    ax.set_ylabel("mismatching bytes")
    ax.set_title("Intermediate tensors read back from ASRAM vs int_ref (first 50 images)", fontsize=9, color=INK)
    ax.legend(frameon=False, fontsize=7)
    fig.tight_layout()
    fig.savefig(os.path.join(IMG, "inter_diff.png"))
    plt.close(fig)


def pe_gif():
    p = os.path.join(B, "pe_dump" + SFX + ".txt")
    if not os.path.exists(p):
        return
    import imageio.v2 as imageio
    frames = []
    lines = [ln.split() for ln in open(p) if ln.strip() and not ln.startswith("#")]
    for t, (cyc, hexv) in enumerate([(ln[0], ln[-1]) for ln in lines][:36]):
        v = int(hexv, 16)
        bm = np.array([[(v >> (r * 8 + c)) & 1 for c in range(8)] for r in range(8)])
        fig, ax = plt.subplots(figsize=(2.6, 2.8), dpi=80)
        ax.imshow(bm, cmap="Blues", vmin=0, vmax=1.3)
        ax.set_xticks(range(8))
        ax.set_yticks(range(8))
        ax.set_xlabel("column (output channel)", fontsize=7)
        ax.set_ylabel("row (input lane)", fontsize=7)
        ax.set_title(f"cycle {cyc}: {bm.sum()} / 64 PEs", fontsize=8)
        fig.tight_layout()
        fig.canvas.draw()
        frames.append(np.asarray(fig.canvas.buffer_rgba())[..., :3].copy())
        plt.close(fig)
    imageio.mimsave(os.path.join(IMG, "pe_activity.gif"), frames, duration=0.12, loop=0)


def utilization(rows):
    lines = ["# MAC-array utilization (8x8 = 64 MAC/cycle)\n",
             "| program | layer | op | shape | useful MACs | cycles (RTL) | MAC utilization | lane use (Cin/8-padded) |",
             "|---|---|---|---|---|---|---|---|"]
    for net in ("m", "w"):
        meta = json.load(open(os.path.join(B, f"prog_{net}{SFX}", "meta.json")))
        r = rtl_json(net) or {}
        meas = r.get("perf_layer") or [L["cycles"]["total"] for L in meta["layers"]]
        tot_mac, tot_cyc = 0, 0
        for i, L in enumerate(meta["layers"]):
            cyc = meas[i]
            tot_cyc += cyc
            if L["op"] == "POOL":
                lines.append(f"| Net-{net.upper()} | {i} | POOL | {L['H']}x{L['W']}x{L['Cin']} | - | {cyc} | - | - |")
                continue
            # packed conv1: Cin field = 9 taps of a 1-channel 3x3 conv (already includes the 9)
            taps = 1 if (L["op"] != "CONV" or L.get("packed")) else 9
            macs = L["Ho"] * L["Wo"] * L["Cout"] * L["Cin"] * taps
            tot_mac += macs
            lane = L["Cin"] / (8 * ((L["Cin"] + 7) // 8))  # packed conv1: 9 of 16 lanes
            lines.append(f"| Net-{net.upper()} | {i} | {L['op']} | {L['H']}x{L['W']}x{L['Cin']}->{L['Cout']} | {macs:,} | {cyc} | "
                         f"{100 * macs / (64 * cyc):.1f}% | {100 * lane:.0f}% |")
        lines.append(f"| Net-{net.upper()} | all | | | {tot_mac:,} | {tot_cyc} | {100 * tot_mac / (64 * tot_cyc):.1f}% | |")
        lines.append(f"| Net-{net.upper()} | | | | | | {50e6 / tot_cyc:,.0f} inferences/s @ 50 MHz | |")
    open(os.path.join(ROOT, "reports", "utilization.md"), "w").write("\n".join(lines) + "\n")


if __name__ == "__main__":
    for net in ("m", "w"):
        confusion(net)
    rows = waterfall()
    utilization(rows)
    inter_diff()
    pe_gif()
    print("figures written to", IMG)
