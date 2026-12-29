"""v2.0: per-op cycle breakdown and MAC-array utilization, Net-ViT vs the CNN programs.

Cycles are PERF_LAYER as measured by the Verilator run when build/*_rtl_result.json holds the program
(the gates require PERF == model on every layer), otherwise the cycle model in meta.json.
Writes docs/img/vit_vs_cnn.png and reports/vit_perf.md / .json.
"""
import json
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
B = os.path.join(ROOT, "build")
SFX = "_b" if os.environ.get("NPU_VARIANT", "B") == "B" else ""
CATS = ["CONV / FC / 1x1 (MAC array)", "depthwise (MAC array)", "max-pool", "attention Q·Kᵀ, A·V (WCOPY + MAC)",
        "softmax (VPU)", "LayerNorm, residual, GELU (VPU)"]
COL = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17"]


def measured(name):
    import glob
    for p in sorted(glob.glob(os.path.join(B, "*_rtl_result.json"))):
        j = json.load(open(p))
        for k in ("prog", "prog2", "prog3", "prog4"):
            if isinstance(j.get(k), dict) and j[k].get("name") == name and j[k].get("perf_layer"):
                return j[k]["perf_layer"]
    return None


def cat_cnn(L):
    return {"CONV": 0, "PW": 0, "FC": 0, "DW": 1, "POOL": 2, "ADD": 5}[L["op"]]


def cat_vit(L):
    k = L["kind"]
    if k in ("PW", "FC"):
        return 0
    if k in ("WCOPY", "MM"):
        return 3
    if k == "SMAX":
        return 4
    return 5


def main():
    progs = [("Net-M", f"prog_m{SFX}", cat_cnn), ("Net-DS", f"prog_ds{SFX}", cat_cnn), ("Net-ViT", f"prog_vit{SFX}", cat_vit)]
    rows, util = [], []
    out = {}
    for label, name, cf in progs:
        meta = json.load(open(os.path.join(B, name, "meta.json")))
        meas = measured(name)
        cyc = meas or [L["cycles"]["total"] for L in meta["layers"]]
        per = [0] * len(CATS)
        for L, c in zip(meta["layers"], cyc):
            per[cf(L)] += c
        rows.append((label, per, sum(cyc), meas is not None))
        out[label] = dict(total=sum(cyc), measured=meas is not None, per_category=dict(zip(CATS, per)))
        if label == "Net-ViT":
            groups = {}
            for L, c in zip(meta["layers"], cyc):
                if L["kind"] == "PW" and L["Cin"] == 56:
                    g = "ViT patch embed"
                elif L["kind"] in ("PW", "FC"):
                    g = "ViT FC (per token)"
                elif L["kind"] in ("WCOPY", "MM"):
                    g = "ViT Q·Kᵀ + A·V"
                else:
                    continue
                a = groups.setdefault(g, [0, 0])
                a[0] += L["useful_macs"]
                a[1] += c
            for g, (m, c) in groups.items():
                util.append((g, m / (64.0 * c)))
            out[label]["groups"] = {g: dict(useful_macs=m, cycles=c, utilization=m / (64.0 * c))
                                    for g, (m, c) in groups.items()}
            mm = [(L, c) for L, c in zip(meta["layers"], cyc) if L["kind"] == "MM"]
            out[label]["qk_head"] = dict(cycles=mm[0][1], useful_macs=mm[0][0]["useful_macs"],
                                         utilization=mm[0][0]["useful_macs"] / (64.0 * mm[0][1]))
        else:
            macs = cyc_mac = 0
            for L, c in zip(meta["layers"], cyc):
                if L["op"] in ("CONV", "PW", "FC"):
                    if L["op"] == "FC":
                        m = L["Cin"] * L["Cout"]
                    elif L.get("packed") and L["op"] == "CONV":
                        m = L["Ho"] * L["Wo"] * 9 * L["Cout"]
                    elif L["op"] == "PW":
                        m = L["Ho"] * L["Wo"] * L["Cin"] * L["Cout"]
                    else:
                        m = L["Ho"] * L["Wo"] * 9 * L["Cin"] * L["Cout"]
                    macs += m
                    cyc_mac += c
            util.append((f"{label} CONV/FC", macs / (64.0 * cyc_mac)))
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(13, 4.2), gridspec_kw=dict(width_ratios=[1.6, 1]))
    for i, (label, per, tot, _) in enumerate(rows):
        left = 0
        for k, v in enumerate(per):
            if v:
                a1.barh(i, v - 40 if v > 80 else v, left=left, color=COL[k], height=0.55,
                        label=CATS[k] if i == len(rows) - 1 or label != "Net-ViT" else None)
            left += v
        a1.text(left + 300, i, f"{tot:,} cycles", va="center", fontsize=9, color="#333")
    h, lab = a1.get_legend_handles_labels()
    seen = {}
    for hh, ll in zip(h, lab):
        seen.setdefault(ll, hh)
    a1.legend([seen[c] for c in CATS if c in seen], [c for c in CATS if c in seen], fontsize=8, loc="lower right",
              frameon=False)
    a1.set_yticks(range(len(rows)))
    a1.set_yticklabels([r[0] for r in rows])
    a1.set_xlabel("cycles per inference (PERF_LAYER, same bitstream)")
    a1.set_title("Where the cycles go", fontsize=11, loc="left")
    a1.set_xlim(0, max(r[2] for r in rows) * 1.25)
    for s in ("top", "right"):
        a1.spines[s].set_visible(False)
    a1.grid(axis="x", color="#e5e5e5")
    a1.set_axisbelow(True)
    names = [u[0] for u in util]
    vals = [100 * u[1] for u in util]
    a2.barh(range(len(util)), vals, color="#257de0", height=0.55)
    for i, v in enumerate(vals):
        a2.text(v + 1, i, f"{v:.1f}%", va="center", fontsize=9, color="#333")
    a2.set_yticks(range(len(util)))
    a2.set_yticklabels(names, fontsize=9)
    a2.invert_yaxis()
    a2.set_xlim(0, 100)
    a2.set_xlabel("useful MACs / (64 × layer cycles)")
    a2.set_title("8x8 array utilization of the MAC layers", fontsize=11, loc="left")
    for s in ("top", "right"):
        a2.spines[s].set_visible(False)
    a2.grid(axis="x", color="#e5e5e5")
    a2.set_axisbelow(True)
    fig.tight_layout()
    os.makedirs(os.path.join(ROOT, "docs", "img"), exist_ok=True)
    fig.savefig(os.path.join(ROOT, "docs", "img", "vit_vs_cnn.png"), dpi=130)
    json.dump(out, open(os.path.join(ROOT, "reports", "vit_perf.json"), "w"), indent=1)
    with open(os.path.join(ROOT, "reports", "vit_perf.md"), "w") as f:
        f.write("# Net-ViT vs CNN programs: cycles and array utilization (Variant B, same bitstream)\n\n")
        f.write("| program | cycles / inference | source | " + " | ".join(CATS) + " |\n|---|---|---|" + "---|" * len(CATS) + "\n")
        for label, per, tot, ms in rows:
            f.write(f"| {label} | {tot:,} | {'RTL PERF_LAYER' if ms else 'cycle model'} | " +
                    " | ".join(f"{v:,}" for v in per) + " |\n")
        f.write("\n| MAC layer group | utilization |\n|---|---|\n")
        for n, u in util:
            f.write(f"| {n} | {100 * u:.1f}% |\n")
        q = out["Net-ViT"]["qk_head"]
        f.write(f"\nQ·Kᵀ of one head (16x24x16 = {q['useful_macs']:,} MACs): {q['cycles']} cycles -> "
                f"{100 * q['utilization']:.1f}% of 64 x cycles (the WCOPY copy is a separate layer).\n")
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
