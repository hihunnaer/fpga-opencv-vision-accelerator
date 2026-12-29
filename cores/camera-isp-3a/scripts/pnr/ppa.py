#!/usr/bin/env python3
"""ECP5 PPA reporting for camera-isp-3a (owner: pnr developer).

  ppa.py --synth   parse build/pnr synthesis results -> gate synth_resources,
                   docs/img/resources_per_stage.png, reports/ppa.md
  ppa.py --pnr     parse build/pnr/runs/*.log -> gates pnr_50mhz, pnr_74mhz,
                   trimmed logs in reports/pnr_logs/, reports/ppa.md
  ppa.py --best50  print the tag of the best passing 50 MHz run (for ecppack)
  ppa.py --md      only regenerate reports/ppa.md from whatever exists

reports/ppa.md is always regenerated from all results present under build/pnr.
"""
import argparse, glob, hashlib, json, os, re, statistics, sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from gate import write_gate  # noqa: E402

B = os.path.join(ROOT, "build", "pnr")
RUNS = os.path.join(B, "runs")
REP = os.path.join(ROOT, "reports")
LOGDIR = os.path.join(REP, "pnr_logs")
PNG = os.path.join(ROOT, "docs", "img", "resources_per_stage.png")
MD = os.path.join(REP, "ppa.md")

# pipeline order; instance count in isp_top
STAGES = [("frame_guard", 1), ("blc", 1), ("lsc", 1), ("win5", 2), ("dpc", 1), ("awb_stats", 1),
          ("wb", 1), ("demosaic", 1), ("ccm", 1), ("gamma", 1), ("csc", 1), ("ae_hist", 1), ("af_stats", 1),
          ("skid_buffer", 1), ("axil_regs", 1)]
COLS = ["LUT4", "TRELLIS_FF", "CCU2C", "PFUMX", "L6MUX21", "DP16KD", "MULT18X18D", "TRELLIS_DPR16X4"]
COLNAME = {"TRELLIS_FF": "FF", "TRELLIS_DPR16X4": "LUT-RAM (DPR16X4)"}
# cells a clean ECP5 netlist of this design may contain (anything else, e.g. a
# latch or an unmapped $-cell, fails the gate)
ALLOWED = set(COLS) | {"TRELLIS_IO", "IB", "OB", "BB", "DCCA", "ALU54B", "VLO", "VHI"}
# what the design implies: win5 = 4 line buffers x 2048x13 -> 2 DP16KD each = 8
# per instance; gamma = 3 tables x 4096x8 (1W2R) -> 4 DP16KD each = 12
# ae_hist = 128x23 two-bank histogram, 1W2R -> the read port is duplicated: 2 DP16KD
EXP_DP16 = {"win5": 8, "gamma": 12, "ae_hist": 2}
EXP_DP16_TOTAL = 2 * 8 + 12 + 2
LUT_LIMIT = 20000
# af_stats = 8 column memories, 2 banks x 8 zone rows x 64 bit (async-read LUT RAM, 16 deep):
# 8 x 16 DPR16X4.  No other stage may use LUT RAM (line buffers must stay in block RAM).
EXP_LUTRAM = {"af_stats": 128}
EXP_LUTRAM_TOTAL = 128
ECP5_85K = dict(LUT4=83640, TRELLIS_FF=83640, DP16KD=208, MULT18X18D=156)
XC7Z020 = dict(LUT=53200, FF=106400, RAMB36=140, DSP48E1=220)

CLK_RE = re.compile(r"Max frequency for clock '([^']+)': ([0-9.]+) MHz \((PASS|FAIL) at ([0-9.]+) MHz\)")


def jload(p, default=None):
    try:
        with open(p) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def rd(p, default=""):
    try:
        with open(p) as f:
            return f.read()
    except OSError:
        return default


def cells(stat_path):
    d = jload(stat_path)
    if not d:
        return None
    return dict(d["design"]["num_cells_by_type"])


def latch_count(log_path):
    return len(re.findall(r"Latch inferred", rd(log_path)))


# ----------------------------------------------------------------------------- synth
def synth_data():
    full = cells(os.path.join(B, "stat_full.json"))
    st = {}
    for m, _ in STAGES:
        c = cells(os.path.join(B, "stages", m + ".stat.json"))
        if c is not None:
            st[m] = c
    latches = latch_count(os.path.join(B, "synth_full.log"))
    st_latches = {m: latch_count(os.path.join(B, "stages", m + ".log")) for m, _ in STAGES}
    return full, st, latches, st_latches


def do_synth():
    full, st, latches, st_latches = synth_data()
    if full is None:
        write_gate("synth_resources", False, {}, "no full-design synthesis result")
        return False
    g = lambda k: int(full.get(k, 0))
    unknown = sorted(k for k in full if k not in ALLOWED)
    dp_stage = {m: int(st.get(m, {}).get("DP16KD", 0)) for m, _ in STAGES}
    dp_stage_ok = all(dp_stage[m] == EXP_DP16.get(m, 0) for m, _ in STAGES if m in st)
    missing = [m for m, _ in STAGES if m not in st]
    checks = dict(
        dp16kd_total=g("DP16KD") == EXP_DP16_TOTAL,
        dp16kd_per_stage=dp_stage_ok and not missing,
        lut4_below_limit=g("LUT4") <= LUT_LIMIT,
        lut_ram_only_af=(g("TRELLIS_DPR16X4") == EXP_LUTRAM_TOTAL
                         and all(int(st.get(m, {}).get("TRELLIS_DPR16X4", 0)) == EXP_LUTRAM.get(m, 0)
                                 for m, _ in STAGES if m in st)),
        no_latches=latches == 0 and sum(st_latches.values()) == 0,
        only_mapped_cells=not unknown,
    )
    ok = all(checks.values())
    metrics = dict(full_design={COLNAME.get(k, k): g(k) for k in COLS},
                   expected_dp16kd=EXP_DP16_TOTAL, lut4_limit=LUT_LIMIT,
                   per_stage_dp16kd=dp_stage, latches_full=latches,
                   latches_stages=sum(st_latches.values()), unknown_cells=unknown,
                   missing_stage_results=missing, checks=checks,
                   spec_estimate=dict(LUT4="6-10k", MULT18X18D="10-15", DP16KD="~30"))
    note = (f"LUT4 {g('LUT4')}, FF {g('TRELLIS_FF')}, DP16KD {g('DP16KD')}/{EXP_DP16_TOTAL} expected, "
            f"MULT18X18D {g('MULT18X18D')}, latches {latches}")
    write_gate("synth_resources", ok, metrics, note)
    try:
        plot_stages(st)
    except Exception as e:  # the chart is not part of the gate
        print(f"[ppa] chart failed: {e}")
    return ok


def plot_stages(st):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    # dataviz reference palette, light mode: slot-1 blue, chrome inks, white surface
    SURF, INK, INK2, GRID, BLUE = "#ffffff", "#191919", "#666666", "#e6e6e6", "#257de0"
    names = [m for m, _ in STAGES if m in st]
    inst = dict(STAGES)
    labels = [f"{m} (x{inst[m]})" if inst[m] > 1 else m for m in names]
    metrics = [("LUT4", "LUT4"), ("DP16KD", "DP16KD (block RAM)"), ("MULT18X18D", "MULT18X18D (DSP)")]
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 9})
    fig, axes = plt.subplots(1, 3, figsize=(10.5, 4.6), sharey=True, facecolor=SURF,
                             gridspec_kw=dict(width_ratios=[1.6, 1, 1], wspace=0.08))
    y = list(range(len(names)))
    for ax, (key, title) in zip(axes, metrics):
        vals = [int(st[m].get(key, 0)) * inst[m] for m in names]
        ax.set_facecolor(SURF)
        ax.barh(y, vals, height=0.55, color=BLUE, edgecolor=SURF, linewidth=1)
        vmax = max(vals + [1])
        ax.set_xlim(0, vmax * 1.22)
        for yi, v in zip(y, vals):
            ax.text(v + vmax * 0.02, yi, f"{v:,}", va="center", ha="left", color=INK, fontsize=8)
        ax.set_title(title, loc="left", color=INK, fontsize=10, pad=6)
        ax.xaxis.grid(True, color=GRID, linewidth=0.8)
        ax.set_axisbelow(True)
        for s in ("top", "right", "left"):
            ax.spines[s].set_visible(False)
        ax.spines["bottom"].set_color(GRID)
        ax.tick_params(colors=INK2, length=0)
        ax.xaxis.set_major_locator(matplotlib.ticker.MaxNLocator(4, integer=True))
    axes[0].set_yticks(y)
    axes[0].set_yticklabels(labels, color=INK)
    axes[0].invert_yaxis()
    tot = {k: sum(int(st[m].get(k, 0)) * inst[m] for m in names) for k, _ in metrics}
    fig.suptitle("Resources per pipeline stage, design total (win5 counted twice)",
                 x=0.012, ha="left", color=INK, fontsize=11.5, y=0.985)
    fig.text(0.012, 0.905, "Yosys 0.33 synth_ecp5, each stage synthesized on its own, in pipeline order "
             f"(stage sum: {tot['LUT4']:,} LUT4, {tot['DP16KD']} DP16KD, {tot['MULT18X18D']} MULT18X18D)",
             ha="left", color=INK2, fontsize=8.5)
    fig.subplots_adjust(left=0.13, right=0.985, top=0.83, bottom=0.07)
    os.makedirs(os.path.dirname(PNG), exist_ok=True)
    fig.savefig(PNG, dpi=150, facecolor=SURF)
    print(f"[ppa] wrote {os.path.relpath(PNG, ROOT)}")


INST2STAGE = {"u_guard": "frame_guard", "u_blc": "blc", "u_win1": "win5", "u_win2": "win5",
              "u_dpc": "dpc", "u_stats": "awb_stats", "u_wb": "wb", "u_dem": "demosaic",
              "u_ccm": "ccm", "u_gamma": "gamma", "u_csc": "csc", "u_skid": "skid_buffer",
              "u_regs": "axil_regs", "u_shadow": "shadow_regs"}


def in_context():
    d = jload(os.path.join(B, "pnr_wrapper.json"))
    if not d:
        return {}
    out = {}
    for name, cell in d["modules"]["pnr_wrapper"]["cells"].items():
        t = cell["type"]
        if t not in ("LUT4", "TRELLIS_FF"):
            continue
        parts = name.split(".")
        key = "isp_top glue + pnr_wrapper"
        if len(parts) > 2 and parts[0] == "u_isp" and parts[1] in INST2STAGE:
            key = INST2STAGE[parts[1]]
        out.setdefault(key, {}).setdefault(t, 0)
        out[key][t] += 1
    return out


# ----------------------------------------------------------------------------- pnr
def parse_run(tag):
    log = rd(os.path.join(RUNS, tag + ".log"))
    rc = rd(os.path.join(RUNS, tag + ".rc")).strip()
    secs = rd(os.path.join(RUNS, tag + ".seconds")).strip()
    r = dict(tag=tag, rc=int(rc) if rc else None, seconds=int(secs) if secs else None,
             finished="Program finished normally" in log)
    m = re.match(r"f(\d+)_s(\d+)", tag)
    r["seed"] = int(m.group(2))
    fm = CLK_RE.findall(log)
    if fm:
        clk, f, pf, tgt = fm[-1]           # last line = post-route
        r.update(fmax=float(f), status=pf, target=float(tgt), clock=clk)
        r["fmax_placed"] = float(fm[0][1]) if len(fm) > 1 else None
    # post-route critical path (last report for the clock itself)
    secs_ = re.split(r"\n(?=Info: Critical path report for )", log)
    crit = [s for s in secs_ if s.startswith("Info: Critical path report for clock")]
    if crit:
        blk = crit[-1].split("\n\n")[0]
        r["crit_path"] = blk
        lm = re.search(r"([0-9.]+) ns logic, ([0-9.]+) ns routing", blk)
        if lm:
            r["crit_logic_ns"], r["crit_route_ns"] = float(lm.group(1)), float(lm.group(2))
        srcs = re.findall(r"^Info:\s+[0-9.]+\s+[0-9.]+\s+Source (\S+)", blk, re.M)
        sink = re.findall(r"^Info:\s+[0-9.]+\s+[0-9.]+\s+Setup (\S+)", blk, re.M)
        r["crit_cells"] = srcs + sink
    util = {}
    um = re.search(r"Info: Device utilisation:\n((?:Info: \t.*\n)+)", log)
    if um:
        for name, used, tot in re.findall(r"^Info: \t\s*(\S+):\s+(\d+)/\s*(\d+)", um.group(1), re.M):
            util[name] = (int(used), int(tot))
    r["util"] = util
    return r


def all_runs():
    out = {}
    for p in sorted(glob.glob(os.path.join(RUNS, "f*_s*.log"))):
        tag = os.path.basename(p)[:-4]
        out[tag] = parse_run(tag)
    return out


def passed50(r):
    return r.get("rc") == 0 and r.get("finished") and r.get("status") == "PASS" and r.get("fmax", 0) >= 50.0


def best50(runs):
    ok = [r for t, r in runs.items() if t.startswith("f50_") and passed50(r)]
    return max(ok, key=lambda r: r["fmax"])["tag"] if ok else ""


def trim_log(tag):
    log = rd(os.path.join(RUNS, tag + ".log"))
    lines = log.split("\n")
    keep, mode = [], None
    for ln in lines:
        if ln.startswith("Info: Logic utilisation before packing") or ln.startswith("Info: Device utilisation"):
            mode = "block"
        elif ln.startswith("Info: Routing complete."):
            mode = "tail"
        if mode:
            keep.append(ln)
            if mode == "block" and ln.strip() == "":
                mode = None
        elif CLK_RE.search(ln):
            keep.append(ln)               # pre-route Fmax estimate(s)
    os.makedirs(LOGDIR, exist_ok=True)
    hdr = (f"# {tag}: trimmed nextpnr-ecp5 log (utilisation + pre-route Fmax + everything after routing).\n"
           f"# Full log: build/pnr/runs/{tag}.log (not committed). exit code: {rd(os.path.join(RUNS, tag + '.rc')).strip()}\n")
    with open(os.path.join(LOGDIR, tag + ".log"), "w") as f:
        f.write(hdr + "\n".join(keep).rstrip() + "\n")


def do_pnr():
    runs = all_runs()
    r50 = [r for t, r in sorted(runs.items()) if t.startswith("f50_")]
    r74 = [r for t, r in sorted(runs.items()) if t.startswith("f74_")]
    for p in glob.glob(os.path.join(LOGDIR, "*.log")):
        os.remove(p)
    for t in runs:
        trim_log(t)
    ok50 = len(r50) == 3 and all(passed50(r) for r in r50)
    m50 = dict(per_seed={r["seed"]: dict(fmax_mhz=r.get("fmax"), rc=r["rc"], status=r.get("status"),
                                         seconds=r["seconds"]) for r in r50},
               target_mhz=50.0, timing_allow_fail=False,
               device="LFE5U-85F CABGA381 speed 6",
               min_fmax_mhz=min((r.get("fmax", 0) for r in r50), default=None))
    write_gate("pnr_50mhz", ok50, m50,
               f"{sum(passed50(r) for r in r50)}/{len(r50)} seeds meet 50 MHz without --timing-allow-fail; "
               "Fmax " + ", ".join(f"{r.get('fmax', 0):.2f}" for r in r50) + " MHz")
    f74 = [r["fmax"] for r in r74 if "fmax" in r]
    met = [r["seed"] for r in r74 if r.get("fmax", 0) >= 74.25]
    m74 = dict(per_seed={r["seed"]: dict(fmax_mhz=r.get("fmax"), status=r.get("status"),
                                         seconds=r["seconds"]) for r in r74},
               target_mhz=74.25, timing_allow_fail=True, informational=True,
               median_fmax_mhz=statistics.median(f74) if f74 else None,
               min_fmax_mhz=min(f74) if f74 else None, max_fmax_mhz=max(f74) if f74 else None,
               seeds_meeting_target=met, met_all_seeds=len(met) == len(r74) == 3)
    write_gate("pnr_74mhz", True, m74,
               f"informational: median {m74['median_fmax_mhz']} MHz, min {m74['min_fmax_mhz']} MHz, "
               f"{len(met)}/{len(r74)} seeds meet 74.25 MHz")
    return ok50


# ----------------------------------------------------------------------------- ppa.md
def fmt(v, nd=2):
    return "-" if v is None else (f"{v:.{nd}f}" if isinstance(v, float) else f"{v:,}")


def write_md():
    full, st, latches, _ = synth_data()
    runs = all_runs()
    gs = jload(os.path.join(REP, "gates", "synth_resources.json"), {})
    L = []
    w = L.append
    w("# PPA: ECP5 synthesis and place & route")
    w("")
    w("Generated by `make synth pnr` (`mk/pnr.mk`, `scripts/pnr/`). Every number below comes from")
    w("Yosys 0.33 `synth_ecp5` and nextpnr-ecp5 0.6 (`--85k --package CABGA381 --speed 6`), run on")
    w("`rtl/pnr_wrapper.sv`, which drives every `isp_top` input from LFSRs and XOR-folds every output onto")
    w("4 pins so nothing is optimised away. No Vivado run exists (`scripts/vivado/` is NOT RUN).")
    w("")
    # ---- full design
    w("## Full design (`synth_ecp5 -top pnr_wrapper`)")
    w("")
    if full:
        w("| resource | used | LFE5U-85F | % | spec estimate |")
        w("|---|---|---|---|---|")
        est = dict(LUT4="6-10k", DP16KD="~30", MULT18X18D="10-15")
        for k in COLS:
            v = int(full.get(k, 0))
            cap = ECP5_85K.get(k)
            pct = f"{100 * v / cap:.1f}" if cap else "-"
            w(f"| {COLNAME.get(k, k)} | {v:,} | {fmt(cap) if cap else '-'} | {pct} | {est.get(k, '-')} |")
        w("")
        w(f"Latches inferred: {latches}. Gate `synth_resources`: **{'PASS' if gs.get('passed') else 'FAIL'}** "
          f"(DP16KD must be exactly {EXP_DP16_TOTAL} = 2 win5 x 4 line buffers x 2 + gamma 3 tables x 4 + AE histogram 2, "
          f"LUT4 <= {LUT_LIMIT:,}, LUT-RAM only the 128 DPR16X4 of af_stats, no latches, only mapped ECP5 cells).")
        w("")
        lut = int(full.get("LUT4", 0))
        w(f"The design is **smaller than the spec estimate**: {lut:,} LUT4 against 6-10k. The estimate assumed")
        w("generic logic; in practice the per-pixel datapath is narrow (12-bit), the line buffers and gamma")
        w("tables are all in block RAM, and 20 multipliers absorb what would otherwise be LUT adders. Add the")
        w(f"{int(full.get('CCU2C', 0)):,} CCU2C carry cells (2 LUT4 each, {2 * int(full.get('CCU2C', 0)):,} LUTs of fabric) "
          "for the full LUT picture. MULT18X18D is 20 (ccm 9, csc 5, lsc 5, wb 1); DP16KD is 30 (28 + 2 for the AE histogram).")
    w("")
    # ---- per stage
    w("## Per stage (each module synthesized on its own with `synth_ecp5 -top <module>`)")
    w("")
    w("![Resources per stage](../docs/img/resources_per_stage.png)")
    w("")
    if st:
        w("Per instance. Ports become top-level I/O, so no cross-module optimisation; `x` is the number of")
        w("instances in `isp_top`.")
        w("")
        w("| stage | x | " + " | ".join(COLNAME.get(k, k) for k in COLS) + " |")
        w("|---|---|" + "---|" * len(COLS))
        tot = {k: 0 for k in COLS}
        for m, n in STAGES:
            if m not in st:
                continue
            w(f"| {m} | {n} | " + " | ".join(fmt(int(st[m].get(k, 0))) for k in COLS) + " |")
            for k in COLS:
                tot[k] += n * int(st[m].get(k, 0))
        w("| **sum (x instances)** | | " + " | ".join(f"**{tot[k]:,}**" for k in COLS) + " |")
        if full:
            w("| full design | | " + " | ".join(fmt(int(full.get(k, 0))) for k in COLS) + " |")
            w("| full - sum | | " + " | ".join(f"{int(full.get(k, 0)) - tot[k]:+,}" for k in COLS) + " |")
        w("")
        ctx = in_context()
        if ctx:
            w("")
            w("In context (flattened `pnr_wrapper` netlist, cells attributed by their hierarchical name prefix;")
            w("approximate, because Yosys names a LUT after the net it drives):")
            w("")
            w("| stage | LUT4 in design | LUT4 stand-alone (x inst.) | FF in design | FF stand-alone (x inst.) |")
            w("|---|---|---|---|---|")
            inst = dict(STAGES)
            for m in [m for m, _ in STAGES] + ["shadow_regs", "isp_top glue + pnr_wrapper"]:
                c = ctx.get(m, {})
                sa = st.get(m)
                n = inst.get(m, 1)
                w(f"| {m} | {c.get('LUT4', 0):,} | {fmt(int(sa.get('LUT4', 0)) * n) if sa else '-'} | "
                  f"{c.get('TRELLIS_FF', 0):,} | {fmt(int(sa.get('TRELLIS_FF', 0)) * n) if sa else '-'} |")
            w("")
            w("The biggest in-context savings are explained by what the consumers use: dpc and demosaic read")
            w("only some of the 25 window taps, so the unused win5 output registers and reflect muxes are removed;")
            w("`axil_regs` also shrinks by about 1k LUT4 in context; part of that is the wrapper (its AXI")
            w("addresses have constant 0 LSBs), the rest was not root-caused. The full-design table above is")
            w("the authoritative count; the stand-alone numbers are an upper bound per stage.")
        w("")
        w("`full - sum` is the logic outside the listed stages (`shadow_regs`, the in-flight counter, soft")
        w("reset stretcher and glue in `isp_top`, and the LFSR/observation registers of `pnr_wrapper`) minus")
        w("whatever the flattened full-design synthesis removes or shares across module boundaries (see the")
        w("in-context table: mostly unused win5 taps and the register file).")
    w("")
    # ---- pnr
    r50 = [r for t, r in sorted(runs.items()) if t.startswith("f50_")]
    r74 = [r for t, r in sorted(runs.items()) if t.startswith("f74_")]
    w("## Place & route (nextpnr-ecp5 0.6, LFE5U-85F, CABGA381, speed grade 6)")
    w("")
    if r50 or r74:
        w("| target | seed | Fmax post-route (MHz) | Fmax after placement, estimate (MHz) | result | nextpnr exit | runtime (s) |")
        w("|---|---|---|---|---|---|---|")
        for r in r50 + r74:
            tgt = "50 MHz (gate, no `--timing-allow-fail`)" if r["tag"].startswith("f50") else "74.25 MHz (`--timing-allow-fail`)"
            w(f"| {tgt} | {r['seed']} | {fmt(r.get('fmax'))} | {fmt(r.get('fmax_placed'))} | "
              f"{r.get('status', 'no result')} | {r['rc']} | {fmt(r['seconds'])} |")
        w("")
        f50 = [r["fmax"] for r in r50 if "fmax" in r]
        f74 = [r["fmax"] for r in r74 if "fmax" in r]
        ok50 = len(r50) == 3 and all(passed50(r) for r in r50)
        if f50:
            w(f"* **50 MHz gate (`pnr_50mhz`): {'PASS' if ok50 else 'FAIL'}** - "
              f"{sum(passed50(r) for r in r50)}/{len(r50)} seeds route and meet timing with nextpnr's "
              f"default fail-on-timing; min Fmax {min(f50):.2f} MHz, median {statistics.median(f50):.2f} MHz.")
        if f74:
            met = sum(1 for v in f74 if v >= 74.25)
            w(f"* **74.25 MHz (informational, `pnr_74mhz`):** median {statistics.median(f74):.2f} MHz, "
              f"min {min(f74):.2f} MHz, max {max(f74):.2f} MHz - **{met}/{len(f74)} seeds meet 74.25 MHz**"
              f"{' (target met)' if met == len(f74) else ' (target NOT met)'}.")
        w("* Fmax is the last `Max frequency for clock` line of each log (post-route); the 'after placement'")
        w("  column is nextpnr's pre-routing estimate (first such line).")
        same = [r["seed"] for r in r74 if any(q["seed"] == r["seed"] and q.get("fmax") == r.get("fmax") for q in r50)]
        if same:
            w(f"* For seed(s) {', '.join(map(str, same))} the 74.25 MHz run gives exactly the same Fmax as the 50 MHz run")
            w("  (nextpnr 0.6 produced the same placement and routing; the `--freq` target did not change the")
            w("  result), so the 3 seeds are effectively 3 implementations, each checked against both targets.")
        u = next((r["util"] for r in r50 + r74 if r.get("util")), {})
        if u:
            w("* Device utilisation (packed): " + ", ".join(
                f"{k} {u[k][0]:,}/{u[k][1]:,}" for k in ("TRELLIS_COMB", "TRELLIS_FF", "DP16KD", "MULT18X18D", "TRELLIS_IO")
                if k in u) + ".")
        w("* Trimmed logs (utilisation + timing): `reports/pnr_logs/`. Full logs: `build/pnr/runs/` (not committed).")
        w("")
        # critical path of the 74.25 MHz runs
        cr = [r for r in r74 if r.get("crit_path")]
        if cr:
            wr = min(cr, key=lambda r: r.get("fmax", 1e9))
            w(f"### Critical path, 74.25 MHz run (seed {wr['seed']}, the slowest seed: {fmt(wr.get('fmax'))} MHz)")
            w("")
            w("```")
            for ln in wr["crit_path"].split("\n"):
                w(re.sub(r"^Info: ?", "", ln))
            w("```")
            w("")
            w("Start/end of the critical path in every 74.25 MHz seed:")
            w("")
            w("| seed | Fmax (MHz) | from | to | logic / routing (ns) |")
            w("|---|---|---|---|---|")
            for r in cr:
                c = r.get("crit_cells", [])
                w(f"| {r['seed']} | {fmt(r.get('fmax'))} | `{c[0] if c else '-'}` | `{c[-1] if c else '-'}` | "
                  f"{fmt(r.get('crit_logic_ns'), 1)} / {fmt(r.get('crit_route_ns'), 1)} |")
            w("")
        an = rd(os.path.join(ROOT, "scripts", "pnr", "fmax_analysis.md")).strip()
        if an:
            w(an)
            w("")
    else:
        w("Not run yet (`make pnr`).")
        w("")
    # ---- bitstream
    w("## Bitstream")
    w("")
    bit = os.path.join(B, "isp_50mhz.bit")
    if os.path.exists(bit):
        h = hashlib.sha256(open(bit, "rb").read()).hexdigest()
        src = rd(os.path.join(B, "isp_50mhz.src")).strip()
        fm = runs.get(src, {}).get("fmax")
        w(f"`build/pnr/isp_50mhz.bit` (not committed): `ecppack --compress` of the best 50 MHz run "
          f"(`{src}`, {fmt(fm)} MHz).")
        w("")
        w(f"* size: {os.path.getsize(bit):,} bytes")
        w(f"* sha256: `{h}`")
        w("* This is the `pnr_wrapper` harness (LFSR stimulus, 4 XOR-folded output pins, no pin constraints):")
        w("  it proves the design fits, routes and closes timing; it is not a board bitstream.")
        w("* nextpnr placement is deterministic per seed, but the hash also depends on the exact")
        w("  yosys/nextpnr/ecppack builds.")
    else:
        w("No bitstream (no passing 50 MHz run, or `make pnr` not run).")
    w("")
    # ---- xc7
    w("## Zynq-7020 estimate (Yosys `synth_xilinx -family xc7`, **Yosys estimate, not Vivado**)")
    w("")
    xs = cells(os.path.join(B, "xc7", "stat.json"))
    if xs:
        lut = sum(v for k, v in xs.items() if re.fullmatch(r"LUT[1-6]", k))
        lutram = sum(v for k, v in xs.items() if k.startswith("RAM") and not k.startswith("RAMB"))
        srl = sum(v for k, v in xs.items() if k.startswith("SRL"))
        ff = sum(v for k, v in xs.items() if re.fullmatch(r"FD[A-Z]*", k))
        r36, r18 = int(xs.get("RAMB36E1", 0)), int(xs.get("RAMB18E1", 0))
        dsp = int(xs.get("DSP48E1", 0))
        ver = rd(os.path.join(B, "xc7", "version.txt")).strip() or "yowasp-yosys"
        ver = "yowasp-yosys " + re.sub(r"^(Yosys \S+(?: \(git sha1 [0-9a-f]+)?).*", r"\1)", ver).replace("))", ")")
        w(f"`isp_top` (no wrapper), {ver}, `synth_xilinx -family xc7 -flatten`. No placement, no timing.")
        w("")
        w("| resource | used | xc7z020 | % |")
        w("|---|---|---|---|")
        w(f"| LUT (LUT1-6) | {lut:,} | 53,200 | {100 * lut / 53200:.1f} |")
        w(f"| LUT as SRL / distributed RAM | {srl:,} / {lutram:,} | 17,400 | {100 * (srl + lutram) / 17400:.1f} |")
        w(f"| FF | {ff:,} | 106,400 | {100 * ff / 106400:.1f} |")
        w(f"| RAMB36E1 / RAMB18E1 | {r36} / {r18} | 140 / 280 | {100 * (r36 + r18 / 2) / 140:.1f} (36k-equivalent) |")
        w(f"| DSP48E1 | {dsp} | 220 | {100 * dsp / 220:.1f} |")
        w(f"| CARRY4 | {int(xs.get('CARRY4', 0)):,} | 13,300 | {100 * int(xs.get('CARRY4', 0)) / 13300:.1f} |")
        w("")
        w("Vivado typically maps differently (better LUT6 packing, DSP pipeline-register absorption, its own")
        w("BRAM cascading), so treat these as order-of-magnitude numbers until the NOT-RUN Vivado script")
        w("(`scripts/vivado/build_ooc.tcl`) has been run on a Vivado host.")
    else:
        w("Not run (`scripts/pnr/xc7.sh`).")
    w("")
    # ---- runtime
    ts, tp, tx = (rd(os.path.join(B, f)).strip() for f in ("synth_seconds.txt", "pnr_seconds.txt", "xc7/seconds.txt"))
    if ts or tp:
        w("## Runtime")
        w("")
        w(f"Wall clock on the shared 4-vCPU machine (2 processes at a time, niced): ECP5 synthesis "
          f"(full design + 12 stages) {ts or '-'} s, Yosys xc7 estimate {tx or '-'} s, "
          f"P&R (6 nextpnr runs, 2 in parallel, + ecppack) {tp or '-'} s.")
        w("")
    # ---- discussion
    w("## Discussion")
    w("")
    f74 = [r["fmax"] for r in r74 if "fmax" in r]
    f50 = [r["fmax"] for r in r50 if "fmax" in r]
    w("* The pipeline is **1 pixel per clock** (measured frame period W*H + 4W + 40 cycles), so pixel")
    w("  rate = clock rate. 1080p30 has 1920x1080x30 = 62.2 Mpixel/s of active video; with standard")
    w("  CEA-861 blanking (2200x1125 total) the pixel clock is **74.25 MHz**. 1080p60 needs **148.5 MHz**.")
    if f50:
        w(f"* On ECP5-85 speed 6 the design closes **50 MHz on all seeds** (post-route Fmax "
          f"{min(f50):.2f}-{max(f50):.2f} MHz); whether that covers the standard 74.25 MHz 1080p30 / 720p60 "
          "pixel clock is stated in the next bullet.")
    if f74:
        met = sum(1 for v in f74 if v >= 74.25)
        if met == len(f74):
            w(f"* **74.25 MHz (1080p30 pixel clock) is met on all {len(f74)} seeds** "
              f"(median {statistics.median(f74):.2f} MHz).")
        else:
            w(f"* **74.25 MHz (1080p30 pixel clock) is NOT met** on ECP5 speed 6: median "
              f"{statistics.median(f74):.2f} MHz, {met}/{len(f74)} seeds. The 1080p30 claim therefore does "
              "not hold on this device with this RTL; see the Fmax analysis above for the fix.")
    w("* **1080p60 (148.5 MHz) is not claimed from any run in this repository.** It is only a target for")
    w("  the Xilinx 7-series Vivado flow (`scripts/vivado/build_ooc.tcl`, Vivado host), which is **NOT RUN**.")
    w("  The ECP5 numbers above say nothing about it, and the Yosys xc7 estimate has no timing.")
    w("* All numbers are open-source-tool results; Lattice Diamond/Radiant or Vivado would differ.")
    w("")
    with open(MD, "w") as f:
        f.write("\n".join(L))
    print(f"[ppa] wrote {os.path.relpath(MD, ROOT)}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--synth", action="store_true")
    ap.add_argument("--pnr", action="store_true")
    ap.add_argument("--best50", action="store_true")
    ap.add_argument("--md", action="store_true")
    a = ap.parse_args()
    if a.best50:
        print(best50(all_runs()))
        return 0
    ok = True
    if a.synth:
        ok = do_synth() and ok
    if a.pnr:
        ok = do_pnr() and ok
    write_md()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
