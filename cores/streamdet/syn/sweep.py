"""Folding sweep (stretch 2): collect F in {2,4,8,16} into reports/sweep.{md,csv} + reports/pareto.png.

usage (repo root): python3 syn/sweep.py [F ...]          (default 2 4 8 16)
Inputs (all produced by `make sweep` / the existing flows):
  build/syn/F<F>/{result.json, syn.json, mem_account.json}   syn/synth_ecp5.sh + syn/mem_account.py
  build/syn/F<F>/pnr_s<seed>.log                            every seed (syn/pnr_seeds.sh); the row uses seed 1
  rtl/generated/F<F>/params.json                            gen_rtl.py
  reports/regression.json + reports/latency.md              F=16/F=4 (full regression, `make test-sys`)
  reports/sweep_verif/regression.json + latency.md          F=2/F=8 (run_regress.py --sweep)
Optional exploratory P&R (lower target, --timing-allow-fail): build/syn/F<F>_explore/result.json.

LUT attribution: the flattened, mapped yosys netlist (syn.json) names every LUT4/CCU2C/FF after the
net it drives, which keeps the RTL hierarchy (u_top.u_l3.u_core.g_lane[0].u_dot...). Cells are
binned by that prefix. This is approximate (a LUT is charged to the block owning its output net)
but consistent across F.

F = 1 is not supported (fold = 1 in L1, rejected by gen_rtl.py and by sd_conv_core elaboration);
an *estimate* is derived per category (see estimate_f1) and drawn as a hollow, labelled point.
"""
from __future__ import annotations

import csv
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
from streamdet import golden, romfmt  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pnr_gate  # noqa: E402

REP = ROOT / "reports"
PIX = 128 * 128
COMB_TOTAL = 83640

CATS = ["MAC lanes (int4x8 mult + adder tree + acc)", "requant + q-param ROM (per lane)",
        "SIMD-group select mux", "3x3 window / column queue / fetch", "conv control, weight ROM, gather, out FIFO",
        "line buffers", "max-pool", "inter-layer + frame-info FIFOs", "periphery (input, CSR, peak, formatter)"]


def category(name: str) -> str:
    m = re.match(r"u_top\.u_l(\d)\.(.*)", name)
    if m:
        rest = m.group(2)
        if rest.startswith("u_core.g_lane"):
            return CATS[0] if ".u_dot." in rest else CATS[1]
        if rest.startswith("u_core.act_sel"):
            return CATS[2]
        if rest.startswith("u_core."):
            return CATS[4]
        if rest.startswith("u_slot"):
            return CATS[5]
        return CATS[3]
    if name.startswith("u_top.u_p"):
        return CATS[6]
    if name.startswith("u_top.u_f_") or name.startswith("u_top.u_fi"):
        return CATS[7]
    return CATS[8]


def breakdown(F):
    d = json.loads((ROOT / f"build/syn/F{F}/syn.json").read_text())
    cells = d["modules"]["streamdet_syn_top"]["cells"]
    out = defaultdict(lambda: defaultdict(int))
    per_layer = defaultdict(lambda: defaultdict(int))
    for n, c in cells.items():
        t = c["type"]
        if t not in ("LUT4", "CCU2C", "TRELLIS_FF", "TRELLIS_DPR16X4"):
            continue
        k = category(n)
        out[k][t] += 1
        m = re.match(r"u_top\.u_l(\d)\.", n)
        if m:
            per_layer[f"L{m.group(1)}"][t] += 1
    return out, per_layer


def lut_eq(d):
    """LUT4 slots used by logic: LUT4 + 2 per CCU2C (TRELLIS_COMB counts LUT-RAM separately)."""
    return d.get("LUT4", 0) + 2 * d.get("CCU2C", 0)


def latency_row(md_path: Path, F):
    if not md_path.exists():
        return None
    for line in md_path.read_text().splitlines():
        c = [x.strip() for x in line.strip("|").split("|")]
        if len(c) >= 7 and c[0] == str(F) and "/" in c[2]:
            return dict(detections=int(c[1]), lines=c[2], lines_time=c[3], cycles_max=int(c[5]), gate=c[6])
    return None


def verif(F):
    """status from the full regression (F=16/4) or the sweep subset (F=2/8)."""
    for src, md, kind in ((REP / "sweep_verif_full/regression.json", REP / "sweep_verif_full/latency.md",
                           "full regression matrix"),
                          (REP / "sweep_verif/regression.json", REP / "sweep_verif/latency.md", "sweep subset"),
                          (REP / "regression.json", REP / "latency.md", "full regression")):
        if not src.exists():
            continue
        js = json.loads(src.read_text())
        runs = [r for r in js["runs"] if r["F"] == F]
        if not runs:
            continue
        by = {r["name"]: r for r in runs}
        real = by.get("real200", {})
        st = by.get("stream128", {})
        return dict(
            kind=kind, src=str(src.relative_to(ROOT)), n_runs=len(runs), n_pass=sum(r["ok"] for r in runs),
            frames_bitexact=200 if real.get("ok") else 0,
            head_cells=sum(r.get("head_cells", 0) for r in runs), beats=sum(r.get("out_beats", 0) for r in runs),
            mismatches=sum((r.get("out_mismatch") or 0) + (r.get("head_mismatch") or 0) for r in runs),
            stall_stream=st.get("in_stall_cycles"), stall_sizes=by.get("sizes_periodic", {}).get("in_stall_cycles"),
            clk_per_px=real.get("clk_per_accepted_px"),
            latency=latency_row(md, F), all_ok=all(r["ok"] for r in runs))
    return None


# ----------------------------------------------------------------------------- F = 1 estimate
def estimate_f1(rows, bds):
    """Per-category extrapolation to F = 1 (fold = 1 needs RTL changes that are NOT counted:
    deeper column queue, 1x1 hold bypass). Rules, each from the measured configurations:
      MAC lanes            ~ MAC/clk                (LUT-eq per MAC: mean of F=2 and F=4)
      requant + q-ROM      ~ number of PE lanes     (per lane: mean of F=2 and F=4)
      SIMD-group select    ~ sum over layers with NSG > 1 of CIN*KK*8 input bits (coefficient fitted
                             on all measured F)
      everything else      = F=2 value (window, column queues, line buffers, FIFOs, periphery do not
                             depend on F; conv control slightly; weight ROMs: shallower, wider)
    FF: same rules. DSP = 2 per lane + the measured non-lane DSPs. EBR: F=2 value (weight ROM bits
    are F-independent; the shallower L4 ROM may become LUT-ROM, so this is an upper estimate)."""
    def lanes(F):
        return sum(L["pe"] for L in json.loads((ROOT / f"rtl/generated/F{F}/params.json").read_text())["layers"])

    def sel_bits(t):
        return sum(L["cin"] * L["k"] ** 2 * 8 for L in t if L["cin"] // L["simd"] > 1)

    def table(F):
        out = []
        for i, (name, cin, cout, k, pool, kind) in enumerate(golden.LAYERS):
            simd, pe, fold = romfmt.fold_params(cin, cout, romfmt.layer_intervals(F)[i])
            out.append(dict(name=name, cin=cin, cout=cout, k=k, simd=simd, pe=pe, fold=fold))
        return out

    meas = {r["F"]: r for r in rows}
    ref = [F for F in (2, 4) if F in bds]
    if not ref:
        return None
    t1 = table(1)
    mac1 = sum(L["pe"] * L["simd"] * L["k"] ** 2 for L in t1)
    lanes1 = sum(L["pe"] for L in t1)
    est = {}
    for unit in ("LUTEQ", "TRELLIS_FF"):
        def val(F, c):
            d = bds[F][c]
            return lut_eq(d) if unit == "LUTEQ" else d.get("TRELLIS_FF", 0)
        mac_per = sum(val(F, CATS[0]) / meas[F]["macs_per_clk"] for F in ref) / len(ref)
        rq_per = sum(val(F, CATS[1]) / lanes(F) for F in ref) / len(ref)
        pts = [(sel_bits(table(F)), val(F, CATS[2])) for F in bds]
        num = sum(x * y for x, y in pts)
        den = sum(x * x for x, y in pts) or 1
        sel_k = num / den
        rest = sum(val(2 if 2 in bds else ref[0], c) for c in CATS[3:])
        est[unit] = dict(mac=mac_per * mac1, rq=rq_per * lanes1, sel=sel_k * sel_bits(t1), rest=rest)
    lut_parts = est["LUTEQ"]
    r2 = meas[2 if 2 in meas else ref[0]]
    lutram_slots = r2["pnr_comb"] - (r2["lut4"] + 2 * r2["ccu2c"]) if r2.get("pnr_comb") else 0
    comb = sum(lut_parts.values()) + lutram_slots
    dsp_nonlane = r2["dsp_mult18"] - 2 * lanes(r2["F"])
    return dict(
        F=1, macs_per_clk=mac1, lanes=lanes1, layers=t1,
        lut_eq=round(sum(lut_parts.values())), parts={k: round(v) for k, v in lut_parts.items()},
        ff=round(sum(est["TRELLIS_FF"].values())), pnr_comb_est=round(comb),
        dsp=2 * lanes1 + dsp_nonlane, ebr=r2["ebr_dp16kd"], fits=comb <= COMB_TOTAL,
        fps_at_50mhz=round(50e6 / PIX, 1))


def seeds_str(r, sep=", "):
    """'s1 65.16 PASS, s2 54.27 PASS, ...' for every nextpnr seed run on the row's netlist."""
    return sep.join(f"s{s} {f} {'PASS' if ok else 'FAIL'}" for s, (f, ok) in r.get("seeds", {}).items()) or None


# ----------------------------------------------------------------------------- main
def main():
    Fs = [int(x) for x in sys.argv[1:]] or [2, 4, 8, 16]
    rows, bds, layer_bds = [], {}, {}
    for F in Fs:
        rf = ROOT / f"build/syn/F{F}/result.json"
        p = json.loads((ROOT / f"rtl/generated/F{F}/params.json").read_text())
        row = dict(F=F, macs_per_clk=p["total_macs_per_clk"],
                   simd_pe=" ".join(f"{L['simd']}x{L['pe']}" for L in p["layers"]))
        if rf.exists():
            r = json.loads(rf.read_text())
            y, u = r["yosys_cells"], r.get("pnr_util", {})
            fmax, ok, seed = r.get("fmax_mhz"), r["ok"], r["seed"]
            # v2.4: every nextpnr seed run on this netlist (syn/synth_ecp5.sh + syn/pnr_seeds.sh). The table row
            # is seed 1 for every F (pass or fail, as logged); the other seeds are listed next to it.
            seeds = {}
            for p in sorted((ROOT / f"build/syn/F{F}").glob("pnr_s*.log")):
                s = int(re.search(r"pnr_s(\d+)\.log$", p.name).group(1))
                seeds[s] = pnr_gate.parse_log(p)
            if 1 in seeds and seeds[1]["fmax_mhz"] is not None:
                fmax, ok, seed = seeds[1]["fmax_mhz"], seeds[1]["passed"], 1
                u = seeds[1]["util"] or u
            row.update(lut4=y.get("LUT4", 0), ccu2c=y.get("CCU2C", 0), ff=y.get("TRELLIS_FF", 0),
                       lutram_dpr16x4=y.get("TRELLIS_DPR16X4", 0), ebr_dp16kd=y.get("DP16KD", 0),
                       dsp_mult18=y.get("MULT18X18D", 0), pnr_comb=u.get("TRELLIS_COMB", [None])[0],
                       fmax_mhz=fmax, timing_met_50=ok, seed=seed,
                       seeds={s: (v["fmax_mhz"], v["passed"]) for s, v in sorted(seeds.items())
                              if v["fmax_mhz"] is not None},
                       crit=(seeds.get(1) or {}).get("critical"),
                       fps_at_fmax=round(fmax * 1e6 / (F * PIX), 1) if fmax else None)
            ex = ROOT / f"build/syn/F{F}_explore/result.json"
            if ex.exists():
                e = json.loads(ex.read_text())
                row["explore"] = dict(target=e["target_mhz"], fmax=e.get("fmax_mhz"), seed=e.get("seed"))
            if (ROOT / f"build/syn/F{F}/syn.json").exists():
                bds[F], layer_bds[F] = breakdown(F)
        row["fps_at_50mhz"] = round(50e6 / (F * PIX), 1)
        v = verif(F)
        row["verif"] = v
        rows.append(row)
    rows.sort(key=lambda r: r["F"])
    have = [r for r in rows if r.get("fmax_mhz")]
    est = estimate_f1(have, bds) if have else None

    # ------------------------------------------------------------------ csv
    REP.mkdir(exist_ok=True)
    fields = ["F", "kind", "macs_per_clk", "simd_x_pe_L1_L5", "lut4", "ccu2c", "ff", "lutram_dpr16x4", "ebr_dp16kd",
              "dsp_mult18", "pnr_trellis_comb", "seed", "fmax_mhz", "timing_met_50mhz", "fmax_all_seeds_mhz",
              "fps_at_fmax", "fps_at_50mhz", "latency_lines_time_max", "verification"]
    with open(REP / "sweep.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            v = r["verif"]
            w.writerow(dict(F=r["F"], kind="measured", macs_per_clk=r["macs_per_clk"], simd_x_pe_L1_L5=r["simd_pe"],
                            lut4=r.get("lut4"), ccu2c=r.get("ccu2c"), ff=r.get("ff"),
                            lutram_dpr16x4=r.get("lutram_dpr16x4"), ebr_dp16kd=r.get("ebr_dp16kd"),
                            dsp_mult18=r.get("dsp_mult18"), pnr_trellis_comb=r.get("pnr_comb"),
                            seed=r.get("seed"), fmax_mhz=r.get("fmax_mhz"), timing_met_50mhz=r.get("timing_met_50"),
                            fmax_all_seeds_mhz=seeds_str(r, "; "),
                            fps_at_fmax=r.get("fps_at_fmax"), fps_at_50mhz=r["fps_at_50mhz"],
                            latency_lines_time_max=(v["latency"]["lines_time"].split("/")[-1].strip()
                                                    if v and v["latency"] else None),
                            verification=(f"{v['n_pass']}/{v['n_runs']} runs PASS ({v['kind']})" if v else "not run")))
        if est:
            w.writerow(dict(F=1, kind="ESTIMATE (unsupported, fold=1)", macs_per_clk=est["macs_per_clk"],
                            simd_x_pe_L1_L5=" ".join(f"{L['simd']}x{L['pe']}" for L in est["layers"]),
                            lut4=None, ccu2c=None, ff=est["ff"], ebr_dp16kd=est["ebr"], dsp_mult18=est["dsp"],
                            pnr_trellis_comb=est["pnr_comb_est"], fps_at_50mhz=est["fps_at_50mhz"],
                            verification="none (not implementable without RTL changes)"))

    # ------------------------------------------------------------------ plot
    plot(rows, est)

    # ------------------------------------------------------------------ markdown
    md = ["# Folding sweep: resources vs throughput (stretch 2)", "",
          "Same network, same trained model (`model/streamdet_int.npz`), same RTL; only the folding factor",
          "F (clocks per input pixel) changes, and with it each layer's SIMD x PE (contract §5).",
          "Target: Lattice ECP5 LFE5U-85F CABGA381, `syn/synth_ecp5.sh <F>` (Yosys 0.33 `synth_ecp5`,",
          "nextpnr-ecp5 `--freq 50` **without** `--timing-allow-fail`).",
          "Run `syn/pnr_seeds.sh build/syn/F<F> 1 2 3` for the full seed set. The table row is **seed 1** for every F, as logged (pass or",
          "fail); every seed run on the same netlist is listed in the last Fmax column.",
          "Collected by `syn/sweep.py` (also `reports/sweep.csv`, `reports/pareto.png`).", "",
          "## Results", "",
          "| F | MAC/clk | SIMD x PE (L1..L5) | LUT4 | FF | CCU2C | LUT-RAM (DPR16X4) | EBR | DSP | P&R TRELLIS_COMB | Fmax [MHz] | timing @50 MHz | all seeds (Fmax MHz, 50 MHz) | fps @Fmax | fps @50 MHz | latency 128x128 (lines, time max) |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        v = r["verif"]
        lat = v["latency"] if v else None
        md.append(f"| {r['F']} | {r['macs_per_clk']} | {r['simd_pe']} | {r.get('lut4', '-')} | {r.get('ff', '-')} | "
                  f"{r.get('ccu2c', '-')} | {r.get('lutram_dpr16x4', '-')} | {r.get('ebr_dp16kd', '-')} / 208 | "
                  f"{r.get('dsp_mult18', '-')} / 156 | {r.get('pnr_comb', '-')} / {COMB_TOTAL} "
                  f"({100 * (r.get('pnr_comb') or 0) / COMB_TOTAL:.0f} %) | {r.get('fmax_mhz', '-')} | "
                  f"{'met' if r.get('timing_met_50') else '**FAILED**'} (seed {r.get('seed')}) | "
                  f"{seeds_str(r) or '-'} | {r.get('fps_at_fmax', '-')} | {r['fps_at_50mhz']} | "
                  f"{lat['lines_time'].split('/')[-1].strip() if lat else '-'} |")
    if est:
        md.append(f"| *1 (estimate)* | *{est['macs_per_clk']}* | *{' '.join(f'{L[chr(115)+chr(105)+chr(109)+chr(100)]}x{L[chr(112)+chr(101)]}' for L in est['layers'])}* | "
                  f"*~{est['lut_eq']} LUT-eq* | *~{est['ff']}* | *(in LUT-eq)* | *as F=2* | *~{est['ebr']}* | *~{est['dsp']}* | "
                  f"*~{est['pnr_comb_est']} ({100 * est['pnr_comb_est'] / COMB_TOTAL:.0f} %)* | *?* | *not implementable* | *-* | *-* | "
                  f"*{est['fps_at_50mhz']}* | *-* |")
    for r in rows:
        if r.get("explore"):
            e = r["explore"]
            md.append("")
            md.append(f"Exploratory (F={r['F']}, `--timing-allow-fail`, target {e['target']} MHz): "
                      f"Fmax {e['fmax']} MHz (seed {e['seed']}). Not a sign-off number.")
    md += ["", "fps = clock / (F * 128 * 128). LUT4/FF/CCU2C/LUT-RAM/EBR/DSP are Yosys cell counts of the mapped",
           "netlist; TRELLIS_COMB is the nextpnr placement count (LUT4 + 2 per CCU2C + LUT-RAM slots).", "",
           "## Verification per F", "",
           "| F | source | runs PASS | 200-frame bit-exact (every head logit + every m_axis beat) | head cells / beats compared | mismatches | zero-stall periodic: stream128 (32 frames) / sizes 16..128 | always-valid clk/px | latency 128x128 lines min/mean/max (time) |",
           "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        v = r["verif"]
        if not v:
            md.append(f"| {r['F']} | not run | | | | | | | |")
            continue
        lat = v["latency"]
        md.append(f"| {r['F']} | {v['kind']} (`{v['src']}`) | {v['n_pass']}/{v['n_runs']} | "
                  f"{'PASS' if v['frames_bitexact'] else 'FAIL'} | {v['head_cells']} / {v['beats']} | {v['mismatches']} | "
                  f"{v['stall_stream']} / {v['stall_sizes']} stall clk | {v['clk_per_px']:.4f} | "
                  f"{lat['lines_time'] if lat else '-'} ({lat['gate'] if lat else '-'}) |")
    v28 = [r["verif"] for r in rows if r["F"] in (2, 8) and r["verif"] and r["verif"]["kind"] == "full regression matrix"]
    md += ["", "F=2/F=8 rows: the full 31-run matrix of the F=4/F=16 regression (`tb/verilator/run_regress.py",
           f"--F 2,8 --report-dir reports/sweep_verif_full`; check the report date and RTL revision before comparing: "
           f"{sum(v['n_pass'] for v in v28)}/{sum(v['n_runs'] for v in v28)} runs PASS). `make sweep`",
           "itself runs the quicker subset (`--sweep`, report `reports/sweep_verif/`), which uses the",
           "same harness and golden model: `real200` (200 real 128x128 frames,",
           "always-valid input), `stream128` (32 real frames back-to-back, input exactly 1 px / F clocks,",
           "TREADY = 1, stall must be 0, latency), `sizes_periodic` (16x16 ... 128x128 incl. 128x16 / 16x128,",
           "zero stall), `bp_s1` (random valid / random tready, seeded; includes 64 16x16 frames),",
           "`errors_rand` (protocol errors, zero fill), `lat16` (16x256 latency) and `sva_fuzz` (SVA bind",
           "checkers on the error fuzz vectors). The conv engines of every F in {16, 8, 4, 2} are",
           "additionally covered by the cocotb unit matrix (docs/conv_engine.md §4).", ""]
    # ---------------------------------------------------------------- breakdown
    if bds:
        Fb = sorted(bds)
        md += ["## Where the LUTs go", "",
               "LUT-eq = LUT4 + 2 x CCU2C (logic slots), binned by the RTL hierarchy encoded in the mapped",
               "netlist's cell names (approximate: each cell is charged to the block owning the net it drives).", "",
               "| block | " + " | ".join(f"F={F}" for F in Fb) + " |", "|---|" + "---|" * len(Fb)]
        for c in CATS:
            md.append(f"| {c} | " + " | ".join(f"{lut_eq(bds[F][c])} ({100 * lut_eq(bds[F][c]) / max(1, sum(lut_eq(x) for x in bds[F].values())):.0f} %)" for F in Fb) + " |")
        md.append("| **total** | " + " | ".join(f"**{sum(lut_eq(x) for x in bds[F].values())}**" for F in Fb) + " |")
        md += ["", "| per MAC/clk | " + " | ".join(f"F={F}" for F in Fb) + " |", "|---|" + "---|" * len(Fb)]
        macs = {r["F"]: r["macs_per_clk"] for r in rows}
        md.append("| MAC-lane LUT-eq per MAC | " + " | ".join(f"{lut_eq(bds[F][CATS[0]]) / macs[F]:.1f}" for F in Fb) + " |")
        md.append("| total LUT-eq per MAC | " + " | ".join(f"{sum(lut_eq(x) for x in bds[F].values()) / macs[F]:.1f}" for F in Fb) + " |")
        md.append("| FF (all) | " + " | ".join(f"{sum(x.get('TRELLIS_FF', 0) for x in bds[F].values())}" for F in Fb) + " |")
        md += ["", "Per conv layer (LUT-eq, all blocks of that layer):", "",
               "| layer | " + " | ".join(f"F={F}" for F in Fb) + " |", "|---|" + "---|" * len(Fb)]
        for L in ("L1", "L2", "L3", "L4", "L5"):
            md.append(f"| {L} | " + " | ".join(f"{lut_eq(layer_bds[F][L])}" for F in Fb) + " |")
        md.append("")
    if est:
        md += ["## F = 1 (estimate only)", "",
               "F = 1 would need fold = 1 in L1 (8 output channels in one clock per pixel). The conv engines do",
               "not support fold = 1 (docs/conv_engine.md §5: the column queue's fetch-to-use time is 2 clocks,",
               "the 1x1 hold register needs a bypass). Both tools reject it cleanly:", "",
               "* `gen_rtl.py --F 1` exits with `F=1 unsupported: every conv layer needs fold >= 2 (L1 fold=1)`;",
               "* elaborating a top generated without that check (`build/sweep/gen_F1`) stops in Verilator with",
               "  `Cannot find file containing module: 'sd_conv_ERROR_fold_must_be_at_least_2'` (sd_conv_core.sv:81).", "",
               f"Per-category extrapolation (`syn/sweep.py: estimate_f1`, RTL changes for fold = 1 not counted): "
               f"{est['macs_per_clk']} MAC/clk, {est['lanes']} PE lanes; LUT-eq ~{est['lut_eq']} "
               f"(MAC lanes ~{est['parts']['mac']}, requant ~{est['parts']['rq']}, select ~{est['parts']['sel']}, "
               f"rest ~{est['parts']['rest']}), TRELLIS_COMB ~{est['pnr_comb_est']} of {COMB_TOTAL} "
               f"(**{'would fit' if est['fits'] else 'does NOT fit'}** the LFE5U-85F by this estimate), "
               f"DSP ~{est['dsp']}, FF ~{est['ff']}. At 50 MHz it would give {est['fps_at_50mhz']} fps. "
               "Hollow marker in the plot.", ""]
    md += ["![pareto](pareto.png)", ""]
    md += analysis(rows, bds, est)
    (REP / "sweep.md").write_text("\n".join(md))
    print("\n".join(md))


def analysis(rows, bds, est):
    m = [r for r in rows if r.get("pnr_comb") and r["F"] in bds]
    if len(m) < 2:
        return []
    m.sort(key=lambda r: -r["F"])                       # F=16 first (cheapest)
    fixed_c = CATS[3:4] + CATS[5:]
    fixed = {r["F"]: sum(lut_eq(bds[r["F"]][c]) for c in fixed_c) for r in m}
    tot = {r["F"]: sum(lut_eq(x) for x in bds[r["F"]].values()) for r in m}
    mac = {r["F"]: lut_eq(bds[r["F"]][CATS[0]]) for r in m}
    sel = {r["F"]: lut_eq(bds[r["F"]][CATS[2]]) for r in m}
    per_mac = [mac[r["F"]] / r["macs_per_clk"] for r in m]
    lo, hi = m[0], m[-1]
    out = ["## Analysis", "",
           "**Where the LUTs go as F shrinks.** Two kinds of logic behave completely differently:", "",
           f"* *MAC lanes* (int4 x uint8 LUT multipliers, adder trees, accumulators) cost "
           f"{min(per_mac):.0f}-{max(per_mac):.0f} LUT-eq per MAC/clk at every F, i.e. they scale exactly with",
           f"  throughput: {mac[lo['F']]} LUT-eq at F={lo['F']} ({lo['macs_per_clk']} MAC/clk) -> {mac[hi['F']]} at "
           f"F={hi['F']} ({hi['macs_per_clk']} MAC/clk).",
           f"* *F-independent plumbing* - the 3x3 window registers / column queues / fetch logic, the max-pools,",
           f"  line buffers, inter-layer FIFOs and the periphery - stays at {min(fixed.values())}-{max(fixed.values())} "
           f"LUT-eq for every F",
           f"  (it is sized by CIN x 3 x 3 bytes of window and by MAX_W, not by parallelism). The window /",
           f"  column-queue muxing alone is ~{lut_eq(bds[lo['F']][CATS[3]]) / 1000:.1f}k LUT-eq, as much as "
           f"{lut_eq(bds[lo['F']][CATS[3]]) / per_mac[0]:.0f} MACs.",
           f"* The *SIMD-group select mux* shrinks as F shrinks ({sel[lo['F']]} -> {sel[hi['F']]} LUT-eq): with "
           "more SIMD lanes there are fewer",
           "  SIMD groups to select between (NSG = CIN/SIMD -> 1), so part of the MAC growth is paid for by a",
           "  smaller mux. Requant lanes (2 DSPs + ~0.5-1k LUT-eq each) grow only with PE, which the generator",
           "  prefers to keep at 1 (SIMD is raised first).", "",
           "Hence the MAC share of the logic goes from " +
           ", ".join(f"{100 * mac[r['F']] / tot[r['F']]:.0f} % (F={r['F']})" for r in m) +
           ", and the total LUT-eq per MAC/clk falls from " +
           ", ".join(f"{tot[r['F']] / r['macs_per_clk']:.0f}" for r in m) +
           ": small F amortises the fixed plumbing. At F=16 the design is mostly window/pool/control logic;",
           "only from F<=4 do the MACs dominate.", "",
           "**Diminishing returns.** Marginal P&R cost per extra frame/s (TRELLIS_COMB slots, fps at the measured Fmax):", "",
           "| step | + TRELLIS_COMB | + fps @Fmax | slots per extra fps | fps gain | resource gain |", "|---|---|---|---|---|---|"]
    for a, b in zip(m, m[1:]):
        dc, df = b["pnr_comb"] - a["pnr_comb"], b["fps_at_fmax"] - a["fps_at_fmax"]
        out.append(f"| F={a['F']} -> F={b['F']} | +{dc} | +{df:.0f} | {dc / df:.1f} | x{b['fps_at_fmax'] / a['fps_at_fmax']:.2f} | "
                   f"x{b['pnr_comb'] / a['pnr_comb']:.2f} |")
    spf = [(b["pnr_comb"] - a["pnr_comb"]) / (b["fps_at_fmax"] - a["fps_at_fmax"]) for a, b in zip(m, m[1:])]
    out += ["",
            "Each halving of F roughly doubles throughput (fps gain x" +
            "/".join(f"{b['fps_at_fmax'] / a['fps_at_fmax']:.2f}" for a, b in zip(m, m[1:])) +
            ", the deviation from x2 is the seed-1 Fmax) while the logic grows by only x" +
            "/".join(f"{b['pnr_comb'] / a['pnr_comb']:.2f}" for a, b in zip(m, m[1:])) +
            " - throughput per slot keeps improving down to F=2. But the absolute cost of a halving grows",
            "(the MAC count doubles each time on top of a fixed base; F=4 -> F=2 also brings PE = 2 in L2 and",
            "PE = 4 in L1, i.e. extra requant lanes and gather logic). Slots paid per extra fps: " +
            " / ".join(f"{x:.1f}" for x in spf) + " (Fmax noise of a few MHz moves these by +-10 %).",
            f"The hard limits are the device (F={hi['F']} already uses {100 * hi['pnr_comb'] / COMB_TOTAL:.0f} % of "
            "TRELLIS_COMB; the F=1 estimate does not fit),",
            f"routing (seed-1 Fmax {hi['fmax_mhz']} MHz at F={hi['F']} vs {max(r['fmax_mhz'] for r in m)} MHz best) "
            "and fold = 1 not being supported by the engines.", ""]
    pts = [(r["fps_at_fmax"], r["pnr_comb"], r["F"]) for r in m]
    dom = [p[2] for p in pts if any(q[0] >= p[0] and q[1] <= p[1] and q != p for q in pts)]
    asc = sorted(m, key=lambda r: r["fps_at_fmax"])
    out += ["**Pareto front.** " + ("Every measured configuration is Pareto-optimal (more fps always costs more "
                                    "slots; none is dominated), so the choice is purely the required frame rate: "
                                    if not dom else f"Dominated (fps @Fmax vs slots): F={', F='.join(map(str, dom))}. ") +
            ", ".join(f"F={r['F']} ~{r['fps_at_fmax']:.0f}" for r in asc) +
            " fps at 128x128 at the seed-1 Fmax (fps @50 MHz: " +
            " / ".join(f"{r['fps_at_50mhz']:.0f}" for r in asc) + ").",
            f"DSP use is 2 MULT18X18D per PE lane (requant) plus the periphery: never a constraint "
            f"(<= {100 * max(r['dsp_mult18'] for r in m) / 156:.0f} %).",
            f"EBR ({min(r['ebr_dp16kd'] for r in m)}-{max(r['ebr_dp16kd'] for r in m)} DP16KD) is dominated by the "
            "line buffers and the deep weight ROMs and barely moves.", ""]
    fail1 = [r["F"] for r in m if not r.get("timing_met_50")]
    allseeds = [(r["F"], s, f, ok) for r in m for s, (f, ok) in r.get("seeds", {}).items()]
    failall = [(F, s, f) for F, s, f, ok in allseeds if not ok]
    fm = [r["fmax_mhz"] for r in m]
    out += ["**Fmax.** " + ("All four meet 50 MHz on seed 1 without `--timing-allow-fail`. " if not fail1 else
                            f"Seed 1 **misses 50 MHz** for F={', F='.join(map(str, fail1))} (nextpnr rc=1, reported "
                            "as is). ") +
            f"Seed-1 Fmax is {min(fm)}-{max(fm)} MHz; over all {len(allseeds)} seed runs "
            + (f"{len(allseeds) - len(failall)}/{len(allseeds)} pass" if failall else "every seed passes") +
            (" (failing: " + ", ".join(f"F={F} seed {s} {f} MHz" for F, s, f in failall) + ")" if failall else "") +
            ". The seed-to-seed spread of one netlist is several MHz (e.g. F=16 "
            + "/".join(str(f) for F, s, f, ok in allseeds if F == 16) +
            " MHz), so Fmax differences between F of that size are placement noise, not a trend.",
            "Post-route critical path of seed 1, source -> sink:", ""]
    for r in sorted(m, key=lambda r: r["F"]):
        c = r.get("crit")
        if c:
            out.append(f"* F={r['F']} ({r['fmax_mhz']} MHz): `{c['source']}` -> `{c['sink']}`")
    out += ["", "Before v2.3 most critical paths started at the CSR `img_w` / `img_h` registers (quasi-static",
            "frame size into the per-layer W-1 compares). StreamDet now registers those limits inside the conv, pool and",
            "peak units. Inspect the paths listed above for this build.", "",
            "For regression status use the run counts and mismatch totals above.", "",
            "## Skipped", "",
            "* F=1 hardware: not implementable without RTL changes (fold = 1); only the labelled estimate.",
            "* Exploratory lower-frequency P&R: not run; the table reports the 50 MHz result of each seed as is.",
            "* F=2 / F=8 are reported, not gated (the P&R gate in `reports/pnr_seeds.md` covers F16, F4, F4_320",
            "  and F4_pcb).", ""]
    return out


def plot(rows, est):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    pts = [(r["fps_at_fmax"], r["pnr_comb"], r["F"], r.get("timing_met_50")) for r in rows
           if r.get("fps_at_fmax") and r.get("pnr_comb")]
    if not pts:
        return
    plt.rcParams.update({"font.size": 11, "font.family": "DejaVu Sans"})
    blue, ink, ink2, grid = "#257de0", "#191919", "#666666", "#e6e6e6"
    fig, ax = plt.subplots(figsize=(7.6, 5.0), facecolor="white")
    ax.set_facecolor("white")
    # Pareto front: maximise fps, minimise resources
    front = [p for p in pts if not any(q[0] >= p[0] and q[1] <= p[1] and q != p for q in pts)]
    front.sort()
    fx = [p[0] for p in front]
    fy = [p[1] for p in front]
    ax.plot(fx, fy, color=blue, lw=2, zorder=2, label="Pareto front (measured)")
    for x, y, F, ok in pts:
        on = (x, y, F, ok) in front
        ax.scatter([x], [y], s=90, color=blue if on else "#9c9c9c", edgecolor="white", linewidth=2, zorder=3)
        ax.annotate(f"F={F}\n{y / 1000:.1f}k / {x:.0f} fps" + ("" if ok else "\n(misses 50 MHz)"), (x, y),
                    textcoords="offset points", xytext=(8, -4),
                    fontsize=10, color=ink, va="top")
    if est:
        ax.scatter([est["fps_at_50mhz"]], [est["pnr_comb_est"]], s=90, facecolor="white", edgecolor=blue,
                   linewidth=2, zorder=3, label="F=1 ESTIMATE (not implementable, fps @50 MHz)")
        ax.annotate(f"F=1 (estimate)\n~{est['pnr_comb_est'] / 1000:.0f}k / {est['fps_at_50mhz']:.0f} fps @50 MHz",
                    (est["fps_at_50mhz"], est["pnr_comb_est"]), textcoords="offset points", xytext=(-12, 2),
                    fontsize=10, color=ink2, ha="right", va="center")
        ax.plot([front[-1][0], est["fps_at_50mhz"]], [front[-1][1], est["pnr_comb_est"]], color=blue, lw=1.5,
                ls=(0, (3, 3)), zorder=1)
    ax.axhline(COMB_TOTAL, color=ink2, lw=1, ls="--")
    ax.text(105, COMB_TOTAL - 1200, "LFE5U-85F capacity (83,640 LUT4 slots)", va="top",
            fontsize=9.5, color=ink2)
    ax.set_xscale("log", base=2)
    xt = [100, 200, 500, 1000, 2000, 4000]
    ax.set_xticks(xt)
    ax.set_xticklabels([str(x) for x in xt])
    ax.set_xlim(100, 5000)
    ax.set_ylim(0, 100000)
    ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v / 1000:.0f}k"))
    ax.set_xlabel("throughput: fps @ seed-1 Fmax, 128x128 frames (log scale)", color=ink)
    ax.set_ylabel("P&R TRELLIS_COMB (LUT4 slots)", color=ink)
    ax.set_title("streamdet on ECP5-85: resources vs throughput across folding F\n"
                 "nextpnr seed 1, timing estimated after routing", color=ink, fontsize=12, loc="left")
    ax.grid(True, color=grid, lw=0.8)
    ax.set_axisbelow(True)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color("#bdbdbd")
    ax.tick_params(colors=ink2)
    ax.legend(frameon=False, loc="lower right", fontsize=9.5)
    fig.tight_layout()
    fig.savefig(REP / "pareto.png", dpi=140, facecolor="white")


if __name__ == "__main__":
    main()
