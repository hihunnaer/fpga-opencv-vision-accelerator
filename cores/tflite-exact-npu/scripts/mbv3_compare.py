"""v2.2 G4 figure: MobileNetV3-Small vs MobileNetV2 on the same NPU (cycle numbers == RTL PERF_LAYER).

usage: python scripts/mbv3_compare.py PROG_MBV2 PROG_MBV3   (program dirs written by compiler/build_mbv2.py)
Left: per-layer roofline points of both models (arithmetic intensity = MACs / DRAM bytes vs achieved MAC/cycle).
Right: cycles per inference stacked by layer kind. Writes docs/img/mbv3_vs_mbv2.png and reports/mbv3_vs_mbv2.json.
"""
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

PEAK = 64


def label(L):
    if L["kind"] == "DW":
        return "depthwise 5x5" if L.get("k") == 5 else "depthwise 3x3"
    if L["kind"] == "LUT":
        return "HARD_SWISH / tables"
    if L["kind"] == "SEMUL":
        return "SE scale MUL"
    return {"PW": "1x1", "CONV3": "stem 3x3", "ADD": "ADD", "MEAN": "MEAN", "FC": "classifier"}.get(L["kind"], L["kind"])


def main():
    progs = {"MobileNetV2-0.35": sys.argv[1], "MobileNetV3-Small-0.75": sys.argv[2]}
    data = {}
    for name, d in progs.items():
        meta = json.load(open(os.path.join(d, "meta.json")))
        per = meta["model_layers"]
        by = {}
        for L in per:
            by[label(L)] = by.get(label(L), 0) + L["cycles"]
        macs = sum(L["macs"] for L in per)
        data[name] = dict(total=meta["total_cycles"], macs=macs, util=macs / (PEAK * meta["total_cycles"]),
                          dram=sum(L["dram_rd_bytes"] + L["dram_wr_bytes"] for L in per), by_kind=by,
                          descriptors=meta["num_layers"], dma=meta["n_dma"], layers=len(per),
                          points=[(L["ai"], L["macs"] / L["cycles"], label(L)) for L in per
                                  if L["macs"] and L["ai"] > 0])
    json.dump({k: {kk: vv for kk, vv in v.items() if kk != "points"} for k, v in data.items()},
              open(os.path.join(ROOT, "reports", "mbv3_vs_mbv2.json"), "w"), indent=1)
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(13.5, 4.8), dpi=150, gridspec_kw=dict(width_ratios=[1.15, 1]))
    ai = np.logspace(-1, 2.5, 200)
    a1.plot(ai, np.minimum(PEAK, 8 * ai), color="#444", lw=1.5, label="roof: 64 MAC/cyc, 8 B/cyc")
    marks = {"MobileNetV2-0.35": "o", "MobileNetV3-Small-0.75": "^"}
    colors = {"1x1": "#00798c", "depthwise 3x3": "#edae49", "depthwise 5x5": "#b5651d", "stem 3x3": "#d1495b",
              "classifier": "#30638e"}
    for name, v in data.items():
        for lab, c in colors.items():
            pts = [(x, y) for x, y, l in v["points"] if l == lab]
            if pts:
                a1.scatter([p[0] for p in pts], [p[1] for p in pts], s=20, marker=marks[name], color=c, alpha=0.85,
                           label=f"{name.split('-')[0]} {lab}")
    a1.set_xscale("log")
    a1.set_yscale("log")
    a1.set_ylim(0.3, 100)
    a1.set_xlabel("arithmetic intensity (MAC / DRAM byte)")
    a1.set_ylabel("achieved MAC / cycle")
    a1.grid(True, which="both", alpha=0.25)
    a1.legend(fontsize=6, loc="lower right", ncol=2)
    a1.set_title("per-layer roofline (o MobileNetV2, ^ MobileNetV3)", fontsize=9)
    kinds = ["1x1", "depthwise 3x3", "depthwise 5x5", "stem 3x3", "HARD_SWISH / tables", "SE scale MUL", "MEAN", "ADD",
             "classifier"]
    pal = ["#00798c", "#edae49", "#b5651d", "#d1495b", "#8d6a9f", "#6a994e", "#999999", "#c9c9c9", "#30638e"]
    names = list(data)
    bottom = np.zeros(len(names))
    for k, c in zip(kinds, pal):
        vals = np.array([data[n]["by_kind"].get(k, 0) for n in names]) / 1000.0
        if vals.any():
            a2.bar(names, vals, bottom=bottom, color=c, label=k, width=0.55)
            bottom += vals
    for i, n in enumerate(names):
        a2.text(i, bottom[i] * 1.01, f"{data[n]['total']:,} cycles\n{100 * data[n]['util']:.0f}% MAC util",
                ha="center", va="bottom", fontsize=8)
    a2.set_ylabel("k cycles / inference (measured == model)")
    a2.set_ylim(0, bottom.max() * 1.18)
    a2.legend(fontsize=7, loc="upper left", bbox_to_anchor=(1.01, 1.0), frameon=False)
    a2.set_title("where the cycles go (DRAM latency 20, 8 B/cycle)", fontsize=9)
    fig.tight_layout()
    fig.savefig(os.path.join(ROOT, "docs", "img", "mbv3_vs_mbv2.png"))
    print(json.dumps({k: dict(total=v["total"], util=round(v["util"], 4), dram=v["dram"]) for k, v in data.items()}))


if __name__ == "__main__":
    main()
