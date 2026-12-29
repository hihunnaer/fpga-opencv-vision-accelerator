"""COLS design-space sweep report (stretch goal 3): reports/cols_sweep.{md,json} + docs/img/cols_sweep.png.

Inputs are measured results only (nothing is estimated):
  * functional regression per COLS (Variant B): build/oneshot*_b[_cN]_rtl_result.json,
    build/prog_{m,w}_b[_cN]_rtl_result.json (+ _rtl_out.bin vs TFLite REF logits), bp_seed{2,3}
  * PERF_LAYER cycles per layer from the RTL run (== cycle model, checked here again)
  * synthesis stat of pnr_wrapper (reports/cols_sweep/synth_pnr_wrapper_cN.log) and nextpnr logs
    (reports/cols_sweep/nextpnr_cN_50MHz_seedS.log, last "Max frequency" line).

Run the measurements first (see `make sweep-run`), then `make sweep` (this script) regenerates the
table and the figure.
"""
import glob
import json
import os
import re
import statistics
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from compiler import cycle_model  # noqa: E402

B = os.path.join(ROOT, "build")
R = os.path.join(ROOT, "reports")
SW = os.path.join(R, "cols_sweep")
COLS_LIST = (4, 8, 16)
GATE_MHZ = 50


def sfx(c, variant="B"):
    base = "_b" if variant == "B" else ""
    return base if c == 8 else f"{base}_c{c}"


def load(p):
    return json.load(open(p)) if os.path.exists(p) else None


def regression(c, variant="B"):
    s = sfx(c, variant)
    r = {}
    os_ = load(os.path.join(B, f"oneshot{s}_rtl_result.json"))
    big = load(os.path.join(B, f"oneshot_big{s}_rtl_result.json"))
    r["oneshot"] = os_ and os_["oneshot"]
    r["oneshot_big"] = big and big["oneshot"]
    j = load(os.path.join(B, f"prog_m{s}_rtl_result.json"))
    progs = {}
    for net, key in (("m", "prog"), ("w", "prog2")):
        e = j and j.get(key)
        meta = load(os.path.join(B, f"prog_{net}{s}", "meta.json"))
        ent = dict(missing=e is None or meta is None)
        if e and meta:
            model = [L["cycles"]["total"] for L in meta["layers"]]
            # model recomputed here from the cycle model (not only the copy in meta.json)
            model2 = [cycle_model.layer_cycles(dict(op=L["op"], H=L["H"], W=L["W"], Cin=L["Cin"], Cout=L["Cout"],
                                                    pad=L["pad"], packed=L.get("packed", 0)), variant, c)["total"]
                      for L in meta["layers"]]
            ent.update(images=e["images"], class_mm=e["class_mismatch"], logit_mm=e["logit_mismatch"],
                       perf_mm=e["perf_mismatch"], perf_checks=e["perf_checks"],
                       readback_layers=e["readback_layers"], readback_mm=e["readback_mismatch"],
                       perf_layer=e["perf_layer"], perf_total=sum(e["perf_layer"]),
                       perf_eq_model=e["perf_layer"] == model == model2,
                       wsram_words=meta["wsram_words"], psram_entries=meta["psram_entries"])
            ref_p = os.path.join(B, "golden", f"net_{net}_ref.npy")
            out_p = os.path.join(B, f"prog_{net}{s}_rtl_out.bin")
            if os.path.exists(ref_p) and os.path.exists(out_p):
                ref = np.load(ref_p)
                out = np.fromfile(out_p, np.int8).reshape(meta["n_images"], -1).astype(np.int64)
                ent["ref_logit_mm"] = int(np.count_nonzero(out[:, 1:] != ref))
                ent["ref_class_mm"] = int(np.count_nonzero(out[:, 0] != ref.argmax(1)))
                ent["ref_images"] = int(ref.shape[0])
            t = load(os.path.join(B, f"prog_{net}{s}", "tiled_check.json"))
            ent["tiled_mm"] = t and (t["tiled_vs_intref_logit_mismatch"] + t["inter_mismatch"])
        progs[net] = ent
    r["prog"] = progs
    bps = {}
    for sd in (2, 3):
        b = load(os.path.join(B, f"bp_seed{sd}{s}.json"))
        bps[sd] = b and all(b[k]["class_mismatch"] == 0 and b[k]["logit_mismatch"] == 0 and b[k]["perf_mismatch"] == 0
                            for k in ("prog", "prog2")) and b["pass"]
    r["backpressure_seeds_pass"] = bps
    ok = (r["oneshot"] and r["oneshot"]["tests"] >= 280 and r["oneshot"]["data_fail"] == 0
          and r["oneshot"]["perf_fail"] == 0 and r["oneshot_big"] and r["oneshot_big"]["data_fail"] == 0
          and r["oneshot_big"]["perf_fail"] == 0 and all(bps.values()))
    for e in progs.values():
        ok = ok and not e["missing"] and e["images"] == 2000 and e["class_mm"] == 0 and e["logit_mm"] == 0 \
            and e["perf_mm"] == 0 and e["perf_eq_model"] and e["readback_mm"] == 0 \
            and e.get("ref_logit_mm") == 0 and e.get("ref_class_mm") == 0 and e.get("ref_images") == 2000 \
            and e.get("tiled_mm") == 0
    r["pass"] = bool(ok)
    return r


def synth_stat(c):
    p = os.path.join(SW, f"synth_pnr_wrapper_c{c}.log")
    if not os.path.exists(p):
        return None
    txt = open(p).read()
    blk = txt[txt.rfind("=== design hierarchy ==="):] if "=== design hierarchy ===" in txt else txt
    out = {}
    for cell in ("LUT4", "TRELLIS_FF", "MULT18X18D", "DP16KD", "CCU2C", "TRELLIS_DPR16X4"):
        m = re.findall(rf"^\s+{cell}\s+(\d+)\s*$", blk, re.M)
        out[cell] = int(m[-1]) if m else 0
    return out


def pnr(c):
    runs = {}
    for p in sorted(glob.glob(os.path.join(SW, f"nextpnr_c{c}_{GATE_MHZ}MHz_seed*.log"))):
        sd = int(re.search(r"seed(\d+)", p).group(1))
        txt = open(p).read()
        fm = re.findall(r"Max frequency for clock[^:]*:\s*([\d.]+) MHz", txt)
        rcp = os.path.join(SW, f"rc_c{c}_{GATE_MHZ}MHz_seed{sd}")
        rc = int(open(rcp).read().strip()) if os.path.exists(rcp) else None
        util = {}
        for cell in ("TRELLIS_COMB", "TRELLIS_FF", "MULT18X18D", "DP16KD"):
            m = re.findall(rf"{cell}:\s+(\d+)/\s*(\d+)", txt)
            if m:
                util[cell] = [int(m[-1][0]), int(m[-1][1])]
        runs[sd] = dict(fmax=float(fm[-1]) if fm else None, rc=rc, util=util,
                        pass_=bool(rc == 0 and fm and float(fm[-1]) >= GATE_MHZ))
    fm = [v["fmax"] for v in runs.values() if v["rc"] is not None and v["fmax"] is not None]
    return dict(runs=runs, median_fmax=statistics.median(fm) if fm else None,
                seeds_pass=sum(1 for v in runs.values() if v["pass_"]), seeds=len(runs))


def layer_points(c, meta, perf_layer):
    """Net-M per-layer roofline points: MACs (real channels) / activation bytes read from ASRAM.
    Activation bytes read = activation issues x 8 B (one HWC8 word per issue; the model's
    mac_active count, which equals the RTL issue count); MAC layers only."""
    pts = []
    for li, (L, cyc) in enumerate(zip(meta["layers"], perf_layer)):
        if L["op"] == "POOL":
            continue
        m = cycle_model.layer_cycles(dict(op=L["op"], H=L["H"], W=L["W"], Cin=L["Cin"], Cout=L["Cout"],
                                          pad=L["pad"], packed=L.get("packed", 0)), "B", c)
        assert m["total"] == cyc
        if L["op"] == "FC":
            macs = L["Cin"] * L["Cout"]
        elif L.get("packed"):
            macs = L["Ho"] * L["Wo"] * L["Cout"] * 9            # 9 real taps, Cin = 1
        else:
            macs = L["Ho"] * L["Wo"] * L["Cout"] * 9 * L["Cin"]
        bytes_rd = m["mac_active"] * 8
        pts.append(dict(layer=li, op=L["op"], macs=macs, act_bytes=bytes_rd, ai=macs / bytes_rd,
                        cycles=cyc, mac_per_cycle=macs / cyc))
    return pts


def main():
    res = dict(gate_mhz=GATE_MHZ, cols={})
    for c in COLS_LIST:
        reg = regression(c)
        syn = synth_stat(c)
        pr = pnr(c)
        e = dict(regression=reg, synth=syn, pnr=pr)
        pm = reg["prog"].get("m", {})
        if not pm.get("missing", True):
            cyc_m = pm["perf_total"]
            cyc_w = reg["prog"]["w"]["perf_total"]
            meta = load(os.path.join(B, f"prog_m{sfx(c)}", "meta.json"))
            e["cycles"] = dict(net_m=cyc_m, net_w=cyc_w, net_m_layers=pm["perf_layer"],
                               net_w_layers=reg["prog"]["w"]["perf_layer"])
            e["inf_per_s"] = dict(net_m_50mhz=GATE_MHZ * 1e6 / cyc_m, net_w_50mhz=GATE_MHZ * 1e6 / cyc_w)
            if pr["median_fmax"]:
                e["inf_per_s"]["net_m_fmax"] = pr["median_fmax"] * 1e6 / cyc_m
                e["inf_per_s"]["net_w_fmax"] = pr["median_fmax"] * 1e6 / cyc_w
            e["roofline_net_m"] = layer_points(c, meta, pm["perf_layer"])
        res["cols"][str(c)] = e
    # Variant A (broadcast) is parameterized as well: functional regression only (no P&R)
    res["variant_a"] = {str(c): regression(c, "A") for c in COLS_LIST}
    os.makedirs(R, exist_ok=True)
    json.dump(res, open(os.path.join(R, "cols_sweep.json"), "w"), indent=1)
    write_md(res)
    plot(res)
    print(open(os.path.join(R, "cols_sweep.md")).read())


def fmt(v, f="{:,}"):
    return "n/a" if v is None else f.format(v)


def write_md(res):
    L = ["# COLS design-space sweep (Variant B, ROWS = 8)", "",
         "Generated by `scripts/cols_sweep.py` from measured results only: RTL PERF_LAYER cycles "
         "(== cycle model, checked per layer), yosys `synth_ecp5` of `pnr_wrapper`, nextpnr-ecp5 "
         f"LFE5U-85F-6 CABGA381 at {GATE_MHZ} MHz without `--timing-allow-fail` (last \"Max frequency\" line). "
         "Inferences/s = f / PERF cycles per inference (layer cycles; image streaming not included). Median Fmax = median over the seeds whose routing finished.", "",
         "| COLS | MAC/cycle | Net-M cycles | Net-W cycles | LUT4 | FF | MULT18X18D | DP16KD | Fmax per seed (MHz) | median Fmax | Net-M inf/s @50 MHz | Net-M inf/s @median Fmax | regression |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for c in COLS_LIST:
        e = res["cols"][str(c)]
        s, p, cy, ip = e["synth"] or {}, e["pnr"], e.get("cycles", {}), e.get("inf_per_s", {})
        seeds = ", ".join(f"s{k}: " + ("routing not finished" if v["rc"] is None else
                                        f"{v['fmax']}" + ("" if v["pass_"] else f" (FAIL, rc {v['rc']})"))
                          for k, v in sorted(p["runs"].items())) or "not run"
        L.append(f"| {c} | {8 * c} | {fmt(cy.get('net_m'))} | {fmt(cy.get('net_w'))} | {fmt(s.get('LUT4'))} | "
                 f"{fmt(s.get('TRELLIS_FF'))} | {fmt(s.get('MULT18X18D'))} | {fmt(s.get('DP16KD'))} | {seeds} | "
                 f"{fmt(p['median_fmax'], '{:.1f}')} | {fmt(ip.get('net_m_50mhz'), '{:,.0f}')} | "
                 f"{fmt(ip.get('net_m_fmax'), '{:,.0f}')} | {'PASS' if e['regression']['pass'] else 'FAIL/missing'} |")
    L += ["", "## Functional regression per COLS", "",
          "| COLS | one-shot (tests / data fail / perf fail) | big one-shot | Net-M RTL vs int_ref / vs TFLite REF (logit mm) | Net-W RTL vs int_ref / vs TFLite REF | readback layers (mm) | PERF == model | back-pressure seeds 2, 3 |",
          "|---|---|---|---|---|---|---|---|"]
    for c in COLS_LIST:
        r = res["cols"][str(c)]["regression"]
        o, ob = r["oneshot"] or {}, r["oneshot_big"] or {}
        pm, pw = r["prog"].get("m", {}), r["prog"].get("w", {})
        L.append(f"| {c} | {o.get('tests')} / {o.get('data_fail')} / {o.get('perf_fail')} | "
                 f"{ob.get('tests')} / {ob.get('data_fail')} / {ob.get('perf_fail')} | "
                 f"{pm.get('images')} img: {pm.get('logit_mm')} / {pm.get('ref_logit_mm')} | "
                 f"{pw.get('images')} img: {pw.get('logit_mm')} / {pw.get('ref_logit_mm')} | "
                 f"{(pm.get('readback_layers') or 0) + (pw.get('readback_layers') or 0)} "
                 f"({(pm.get('readback_mm') or 0) + (pw.get('readback_mm') or 0)}) | "
                 f"{pm.get('perf_eq_model')} / {pw.get('perf_eq_model')} | "
                 f"{r['backpressure_seeds_pass'].get(2)} / {r['backpressure_seeds_pass'].get(3)} |")
    L += ["", "## Variant A (broadcast) per COLS: functional regression only (no P&R)", "",
          "| COLS | one-shot (tests / data / perf fail) | big | Net-M cycles | Net-W cycles | Net-M / Net-W logit mm vs int_ref | vs TFLite REF | PERF == model | pass |",
          "|---|---|---|---|---|---|---|---|---|"]
    for c in COLS_LIST:
        r = res["variant_a"][str(c)]
        o, ob = r["oneshot"] or {}, r["oneshot_big"] or {}
        pm, pw = r["prog"].get("m", {}), r["prog"].get("w", {})
        L.append(f"| {c} | {o.get('tests')} / {o.get('data_fail')} / {o.get('perf_fail')} | "
                 f"{ob.get('tests')} / {ob.get('data_fail')} / {ob.get('perf_fail')} | {fmt(pm.get('perf_total'))} | "
                 f"{fmt(pw.get('perf_total'))} | {pm.get('logit_mm')} / {pw.get('logit_mm')} | "
                 f"{pm.get('ref_logit_mm')} / {pw.get('ref_logit_mm')} | {pm.get('perf_eq_model')} / {pw.get('perf_eq_model')} | "
                 f"{'PASS' if r['pass'] else 'FAIL/missing'} |")
    L += ["", "## Net-M per-layer cycles (measured PERF_LAYER)", "",
          "| COLS | " + " | ".join(f"L{i}" for i in range(7)) + " |", "|---|" + "---|" * 7]
    for c in COLS_LIST:
        cy = res["cols"][str(c)].get("cycles", {})
        L.append(f"| {c} | " + " | ".join(fmt(v) for v in cy.get("net_m_layers", [None] * 7)) + " |")
    L += ["", "## Roofline points (Net-M MAC layers, 50 MHz)", "",
          "Arithmetic intensity = real MACs / activation bytes read from ASRAM (8 B per issue; each N-tile "
          "re-reads the input). Peak = 8 x COLS MAC/cycle; bandwidth bound = 8 B/cycle x AI.", "",
          "| COLS | layer | op | MACs | act. bytes | AI (MAC/B) | MAC/cycle achieved | bound (MAC/cycle) |",
          "|---|---|---|---|---|---|---|---|"]
    for c in COLS_LIST:
        for p in res["cols"][str(c)].get("roofline_net_m", []):
            L.append(f"| {c} | {p['layer']} | {p['op']} | {p['macs']:,} | {p['act_bytes']:,} | {p['ai']:.2f} | "
                     f"{p['mac_per_cycle']:.2f} | {min(8 * c, 8 * p['ai']):.1f} |")
    open(os.path.join(R, "cols_sweep.md"), "w").write("\n".join(L) + "\n")


def plot(res):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    col = {4: "#257de0", 8: "#f47230", 16: "#00b894"}   # validated categorical slots 1-3
    ink, ink2, grid = "#191919", "#666666", "#e6e6e6"
    fig, axs = plt.subplots(1, 3, figsize=(15, 4.6))
    for ax in axs:
        ax.set_facecolor("white")
        for sp in ("top", "right"):
            ax.spines[sp].set_visible(False)
        for sp in ("left", "bottom"):
            ax.spines[sp].set_color(ink2)
        ax.tick_params(colors=ink2)
        ax.grid(True, color=grid, lw=0.8)
        ax.set_axisbelow(True)
    for ax, key, xl in ((axs[0], "LUT4", "LUT4 (synth_ecp5, pnr_wrapper)"),
                        (axs[1], "MULT18X18D", "MULT18X18D")):
        for c in COLS_LIST:
            e = res["cols"][str(c)]
            s, ip = e["synth"], e.get("inf_per_s")
            if not s or not ip:
                continue
            x = s[key]
            ax.plot([x], [ip["net_m_50mhz"]], "o", ms=9, color=col[c], mec="white", mew=2,
                    label=f"COLS {c} @ 50 MHz")
            if "net_m_fmax" in ip:
                ax.plot([x], [ip["net_m_fmax"]], "D", ms=8, color=col[c], mfc="white", mew=2,
                        label=f"COLS {c} @ median Fmax {e['pnr']['median_fmax']:.1f} MHz")
                ax.plot([x, x], [ip["net_m_50mhz"], ip["net_m_fmax"]], color=col[c], lw=1, alpha=0.6)
            ax.annotate(f"COLS {c}", (x, ip["net_m_50mhz"]), textcoords="offset points", xytext=(8, -12),
                        color=ink, fontsize=9)
        ax.set_xlabel(xl, color=ink)
        ax.set_ylabel("Net-M inferences / s", color=ink)
    axs[1].axvline(156, color=ink2, ls="--", lw=1)
    axs[1].text(156, axs[1].get_ylim()[0], " 156 = LFE5U-85F", color=ink2, fontsize=8, va="bottom")
    axs[0].set_title("Throughput vs LUT4 (Net-M)", color=ink, fontsize=11, loc="left")
    axs[1].set_title("Throughput vs MULT18X18D (Net-M)", color=ink, fontsize=11, loc="left")
    h, lab = axs[0].get_legend_handles_labels()
    axs[0].legend(h, lab, fontsize=7, frameon=False, loc="upper left")
    # roofline, per cycle at 50 MHz (MAC/s)
    ax = axs[2]
    f = GATE_MHZ * 1e6
    ai = np.logspace(-0.5, 2, 200)
    for c in COLS_LIST:
        ax.plot(ai, np.minimum(8 * c * f, 8 * f * ai), color=col[c], lw=1.5, zorder=1,
                label=f"COLS {c}: peak {8 * c} MAC/cycle")
        pts = res["cols"][str(c)].get("roofline_net_m", [])
        if pts:
            ax.plot([p["ai"] for p in pts], [p["mac_per_cycle"] * f for p in pts], "o", ms=8, color=col[c],
                    mec="white", mew=1.5, ls="none", zorder=3)
            seen = {}
            for p in pts:   # one label per distinct point (L2 and L4 coincide)
                if c != 16:
                    continue
                k = (round(p["ai"], 2), p["op"])
                seen.setdefault(k, [p["mac_per_cycle"]]).append(f"L{p['layer']}")
            for (a_, op), v in seen.items():
                ax.annotate(f"{'/'.join(v[1:])} {op}", (a_, v[0] * f), textcoords="offset points",
                            xytext=(-8, 6), ha="right", fontsize=7, color=ink2)
    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xlabel("arithmetic intensity (MAC / activation byte read)", color=ink)
    ax.set_ylabel("MAC / s at 50 MHz", color=ink)
    ax.set_title("Roofline at 50 MHz, Net-M MAC layers", color=ink, fontsize=11, loc="left")
    ax.text(0.6, 8 * f * 0.6 * 0.4, "8 B/cycle ASRAM bound", rotation=33, fontsize=7, color=ink2)
    ax.legend(fontsize=7, frameon=False, loc="upper left")
    ax.set_ylim(1e8, 3e10)
    fig.tight_layout()
    os.makedirs(os.path.join(ROOT, "docs", "img"), exist_ok=True)
    fig.savefig(os.path.join(ROOT, "docs", "img", "cols_sweep.png"), dpi=130, facecolor="white")


if __name__ == "__main__":
    main()
