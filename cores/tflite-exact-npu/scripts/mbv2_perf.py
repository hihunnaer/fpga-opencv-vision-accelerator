"""v2.1 MobileNetV2 performance report: per-layer table, roofline, double-buffering and DRAM sweeps.

usage: python scripts/mbv2_perf.py PROGDIR [MODEL.tflite] [TAG]   (TAG mbv2 = MobileNetV2, mbv3 = MobileNetV3-Small)
Reads PROGDIR/meta.json (compiler/build_mbv2.py; cycles verified == RTL PERF_LAYER by the Verilator run) and
re-times the same compiled program with compiler/mbv2_compile.program_timing (the cycle model that the RTL
matches exactly) for other DRAM configurations, with and without double buffering (prefetch).
Writes reports/TAG_perf.md, reports/TAG_perf.json and docs/img/TAG_roofline.png. For a model with
squeeze-and-excite blocks (v2.2) the DRAM traffic and cycles of the SE path (MEAN -> 1x1 -> 1x1 -> scalar MUL ->
broadcast MUL) and of the HARD_SWISH layers are reported separately.
"""
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from compiler.mbv2_compile import compile_mbv2, program_timing  # noqa: E402
from compiler.tflite_graph import parse_graph  # noqa: E402

PEAK = 64          # MACs / cycle (8x8 array)
LATS = (20, 100)
IVALS = (1, 2, 4)  # one 8-byte beat every ival cycles -> 8 / ival bytes per cycle


def fmax_mhz():
    p = os.path.join(ROOT, "reports", "pnr", "pnr.json")
    try:
        j = json.load(open(p))
        return min(float(r["fmax"]) for r in j["runs"][str(j["gate_mhz"])].values())
    except Exception:  # noqa: BLE001
        return None


def main():
    progdir = sys.argv[1]
    model = sys.argv[2] if len(sys.argv) > 2 else os.path.join(ROOT, "models", "net_mbv2.tflite")
    tag = sys.argv[3] if len(sys.argv) > 3 else "mbv2"
    title = {"mbv2": "MobileNetV2-0.35 96x96", "mbv3": "MobileNetV3-Small-0.75 96x96"}.get(tag, tag)
    meta = json.load(open(os.path.join(progdir, "meta.json")))
    per = meta["model_layers"]
    for L in per:   # report label: 3x3 / 5x5 depthwise, HARD_SWISH vs other tables
        L["label"] = ("DW5" if L.get("k") == 5 else "DW3") if L["kind"] == "DW" else (
            ("HSWISH" if L.get("tflite_name") == "HARD_SWISH" else "LUT") if L["kind"] == "LUT" else L["kind"])
    # squeeze-and-excite: a MEAN followed (before the next MEAN / FC) by a broadcast MUL, and everything between
    se = set()
    for i, L in enumerate(per):
        if L["kind"] == "MEAN":
            for j in range(i + 1, len(per)):
                if per[j]["kind"] in ("MEAN", "FC"):
                    break
                if per[j]["kind"] == "SEMUL":
                    se.update(range(i, j + 1))
                    break
    for i, L in enumerate(per):
        L["se"] = i in se
    total = meta["total_cycles"]
    macs = sum(L["macs"] for L in per)
    G = parse_graph(open(model, "rb").read(), v21=True)
    progs = {True: compile_mbv2(G, db=True), False: compile_mbv2(G, db=False)}
    sweep = []
    for db in (True, False):
        for lat in LATS:
            for iv in IVALS:
                cyc, _ = program_timing(progs[db], lat, iv)
                sweep.append(dict(db=db, lat=lat, ival=iv, bytes_per_cycle=8.0 / iv, cycles=int(sum(cyc))))
    base = next(s for s in sweep if s["db"] and s["lat"] == meta["dram_lat"] and s["ival"] == meta["dram_ival"])
    assert base["cycles"] == total, (base, total)       # re-timing reproduces the verified program
    nodb = next(s for s in sweep if not s["db"] and s["lat"] == meta["dram_lat"] and s["ival"] == meta["dram_ival"])
    f = fmax_mhz()
    rd = sum(L["dram_rd_bytes"] for L in per)
    wr = sum(L["dram_wr_bytes"] for L in per)
    kinds = {}
    for L in per:
        k = kinds.setdefault(L["label"], dict(cycles=0, macs=0, stall=0, n=0))
        k["cycles"] += L["cycles"]
        k["macs"] += L["macs"]
        k["stall"] += L["stall"]
        k["n"] += 1
    top = sorted(range(len(per)), key=lambda i: -per[i]["cycles"])[:5]
    res = dict(total_cycles=total, macs=macs, util=macs / (PEAK * total), dram_rd_bytes=rd, dram_wr_bytes=wr,
               fmax_mhz=f, inf_per_s=(f * 1e6 / total) if f else None, dram_lat=meta["dram_lat"],
               dram_ival=meta["dram_ival"], n_desc=meta["num_layers"], n_dma=meta["n_dma"], by_kind=kinds,
               bottleneck_layers=top, db_off_cycles=nodb["cycles"], db_speedup=nodb["cycles"] / total,
               stall_cycles=sum(L["stall"] for L in per), sweep=sweep, cfg=meta["cfg"], tag=tag,
               se_blocks=sum(1 for L in per if L["se"] and L["kind"] == "SEMUL"),
               se_cycles=sum(L["cycles"] for L in per if L["se"]),
               se_dram_bytes=sum(L["dram_rd_bytes"] + L["dram_wr_bytes"] for L in per if L["se"]),
               hswish_cycles=sum(L["cycles"] for L in per if L["label"] == "HSWISH"),
               hswish_dram_bytes=sum(L["dram_rd_bytes"] + L["dram_wr_bytes"] for L in per if L["label"] == "HSWISH"))
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    json.dump(res, open(os.path.join(ROOT, "reports", f"{tag}_perf.json"), "w"), indent=1)

    # ---------------------------------------------------------------- markdown
    o = [f"# {title} performance", "",
         f"Model `{os.path.relpath(model, ROOT)}`; {meta['num_layers']} descriptors ({meta['n_dma']} DMA). "
         f"DRAM model: latency {meta['dram_lat']} cycles, {8 / meta['dram_ival']:.0f} B/cycle; double buffering on. "
         "Cycle numbers are the compiler model, which equals the RTL PERF_LAYER counters on every descriptor "
         "(Verilator `make sim`, result JSON `build/prog_m_b_rtl_result.json`).", "",
         f"* cycles / inference: **{total:,}**; MACs: {macs:,}; MAC utilization {100 * res['util']:.1f}% of 64 MAC/cycle",
         f"* inferences/s at the slowest P&R seed's Fmax ({f:.1f} MHz): **{res['inf_per_s']:.1f}**" if f else
         "* inferences/s: P&R not run",
         f"* DRAM traffic / inference: read {rd:,} B, write {wr:,} B "
         f"(weights + activations; every activation tensor goes through DRAM)",
         f"* cycles spent waiting for DMA (stall): {res['stall_cycles']:,} ({100 * res['stall_cycles'] / total:.1f}%)",
         f"* double buffering off (same program, no prefetch): {nodb['cycles']:,} cycles -> on: {total:,} "
         f"(**{nodb['cycles'] / total:.2f}x**)", "",
         "## By layer kind", "", "| kind | layers | cycles | share | MAC util | stall |", "|---|---|---|---|---|---|"]
    for k, v in sorted(kinds.items(), key=lambda kv: -kv[1]["cycles"]):
        o.append(f"| {k} | {v['n']} | {v['cycles']:,} | {100 * v['cycles'] / total:.1f}% | "
                 f"{100 * v['macs'] / (PEAK * v['cycles']):.1f}% | {v['stall']:,} |")
    o += ["", "## DRAM sweep (cycles / inference)", "",
          "| B/cycle | lat 20, DB on | lat 20, DB off | lat 100, DB on | lat 100, DB off |", "|---|---|---|---|---|"]
    for iv in IVALS:
        row = [f"{8 / iv:.0f}"]
        for lat in LATS:
            for db in (True, False):
                row.append(f"{next(s for s in sweep if s['db'] == db and s['lat'] == lat and s['ival'] == iv)['cycles']:,}")
        o.append("| " + " | ".join(row) + " |")
    o += ["", "## Per layer", "",
          "| # | kind | in HxWxC | out HxWxC | cycles | compute | stall | MAC util | DRAM rd B | DRAM wr B | MAC/B |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    for i, L in enumerate(per):
        o.append(f"| {i} | {L['kind']} | {L['H']}x{L['W']}x{L['Cin']} | {L['Ho']}x{L['Wo']}x{L['Cout']} | "
                 f"{L['cycles']:,} | {L['compute_cycles']:,} | {L['stall']:,} | {100 * L['util']:.1f}% | "
                 f"{L['dram_rd_bytes']:,} | {L['dram_wr_bytes']:,} | {L['ai']:.1f} |")
    if res["se_blocks"]:
        o.insert(o.index("## By layer kind"), f"* squeeze-and-excite ({res['se_blocks']} blocks: MEAN, two 1x1 on a 1x1 map, "
                 f"scalar MUL, broadcast MUL): {res['se_cycles']:,} cycles ({100 * res['se_cycles'] / total:.1f}%), "
                 f"{res['se_dram_bytes']:,} B of DRAM traffic ({100 * res['se_dram_bytes'] / (rd + wr):.1f}%)")
        o.insert(o.index("## By layer kind"), f"* HARD_SWISH as separate table layers: {res['hswish_cycles']:,} cycles "
                 f"({100 * res['hswish_cycles'] / total:.1f}%), {res['hswish_dram_bytes']:,} B of DRAM traffic "
                 f"({100 * res['hswish_dram_bytes'] / (rd + wr):.1f}%)\n")
    open(os.path.join(ROOT, "reports", f"{tag}_perf.md"), "w").write("\n".join(o) + "\n")

    # ---------------------------------------------------------------- roofline
    bw = 8.0 / meta["dram_ival"]
    fig, ax = plt.subplots(figsize=(7.5, 4.8), dpi=150)
    ai = np.logspace(-1, 2.5, 200)
    ax.plot(ai, np.minimum(PEAK, bw * ai), color="#444", lw=1.6, label=f"roof: min(64 MAC/cyc, {bw:.0f} B/cyc x AI)")
    ax.plot(ai, np.minimum(PEAK, 4 * ai), color="#999", lw=1.0, ls="--", label="roof at 4 B/cyc")
    colors = {"CONV3": "#d1495b", "DW": "#edae49", "PW": "#00798c", "FC": "#30638e", "ADD": "#8d6a9f",
              "MEAN": "#8d6a9f"}
    colors.update(DW3="#edae49", DW5="#b5651d")
    for k in ("PW", "DW3", "DW5", "CONV3", "FC"):
        pts = [(L["ai"], L["macs"] / L["cycles"]) for L in per if L["label"] == k and L["macs"] and L["ai"] > 0]
        if pts:
            ax.scatter([p[0] for p in pts], [p[1] for p in pts], s=22, color=colors[k], label=k, zorder=3)
    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xlabel("arithmetic intensity (MAC / DRAM byte)")
    ax.set_ylabel("achieved MAC / cycle")
    ax.set_ylim(0.5, 100)
    ax.set_title(f"{title} on the NPU: {total:,} cycles/inference, "
                 f"{100 * res['util']:.0f}% MAC utilization", fontsize=9)
    ax.grid(True, which="both", alpha=0.25)
    ax.legend(fontsize=7, loc="lower right")
    fig.tight_layout()
    os.makedirs(os.path.join(ROOT, "docs", "img"), exist_ok=True)
    fig.savefig(os.path.join(ROOT, "docs", "img", f"{tag}_roofline.png"))
    print(json.dumps({k: v for k, v in res.items() if k not in ("sweep", "by_kind", "cfg")}))


if __name__ == "__main__":
    main()
