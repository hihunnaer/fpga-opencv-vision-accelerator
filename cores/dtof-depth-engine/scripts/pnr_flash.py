#!/usr/bin/env python3
"""Flash-array mode (stretch 4) PPA: EBR budget of FLASH_P parallel pixel lanes on ECP5 vs xc7z020.

* ECP5 (measured): yosys 0.33 synth_ecp5 + nextpnr-ecp5 of rtl/pnr_flash_wrapper.sv (LFSR sources -> dtof_flash_top
  -> folded outputs; COATES_P = 1, LOG2B_P = 10 as the default engine) for FLASH_P in PS (85F @75 MHz, seed 1,
  --timing-allow-fail; the 25F for the P whose yosys counts fit it). `--max` runs P = 8 and 16 (slow: `make pnr_flash_max`; kept in
  the json / report by later `make pnr_flash` runs).
* xc7z020 (ESTIMATED, NOT RUN — no Vivado): every memory of one lane is listed from yosys (`memory -nomap` of
  dtof_top) and mapped analytically on BRAM18 geometry (16K x 1, 8K x 2, 4K x 4, 2K x 9, 1K x 18, 512 x 36 SDP):
  n18(D x W) = min over (d, w) of ceil(D / d) * ceil(W / w) for memories >= 4 Kbit (smaller ones -> LUTRAM / FFs,
  0 BRAM), RAMB36 sites = ceil(sum n18 / 2) (two RAMB18 share one RAMB36 site). The same table on DP16KD
  geometry (identical aspect ratios) predicts the ECP5 count, which is checked against the measured one.
Writes reports/ppa_flash.md, reports/json/ppa_flash.json, docs/img/flash_ebr_budget.png.
"""
import concurrent.futures as cf
import json
import math
import os
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
B = os.path.join(ROOT, "build", "pnr_flash")
LOGS = os.path.join(ROOT, "reports", "pnr_logs")
JS = os.path.join(ROOT, "reports", "json")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from pnr import fmax, util, yosys_cells  # noqa: E402

PS = [1, 2, 4]             # `make pnr_flash` (~6 min)
PS_MAX = [8, 16]           # `make pnr_flash_max`: P = 8 ~25 min of nextpnr, P = 16 > 70 min (router)
ECP5 = {"LFE5U-25F": dict(DP16KD=56, MULT18X18D=28, TRELLIS_COMB=24288),
        "LFE5U-85F": dict(DP16KD=208, MULT18X18D=156, TRELLIS_COMB=83640)}
XC7Z020 = dict(RAMB36=140, RAMB18=280, DSP48E1=220, LUT6=53200)
BRAM18_CFG = [(16384, 1), (8192, 2), (4096, 4), (2048, 9), (1024, 18), (512, 36)]
LUTRAM_MAX_BITS = 4096
RTL = sorted(os.path.join("rtl", f) for f in os.listdir(os.path.join(ROOT, "rtl"))
             if f.endswith(".sv") and f != "pnr_wrapper.sv")


def sh(cmd, log):
    t0 = time.time()
    with open(log, "w") as f:
        r = subprocess.run(cmd, shell=True, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT)
    return r.returncode, round(time.time() - t0, 1)


def n18(depth, width):
    return min(math.ceil(depth / d) * math.ceil(width / w) for d, w in BRAM18_CFG)


def lane_memories():
    """Memories of one default dtof_top lane (LOG2B_P = 10, COATES_P = 1) from yosys."""
    j = os.path.join(B, "lane_mem.json")
    rtl = " ".join(f for f in RTL if "wrapper" not in f)
    rc, _ = sh(f"yosys -q -p 'read_verilog -sv {rtl}; chparam -set LOG2B_P 10 -set COATES_P 1 dtof_top; "
               f"prep -top dtof_top; memory -nomap; write_json {j}'", os.path.join(B, "lane_mem.log"))
    assert rc == 0, "yosys memory inventory failed"
    mems = []
    for mod, m in json.load(open(j))["modules"].items():
        for cn, c in m["cells"].items():
            if c["type"].startswith("$mem"):
                p = c["parameters"]
                w, d = int(p["WIDTH"], 2), int(p["SIZE"], 2)
                name = (mod.split("\\")[-1] if "\\" in mod else mod) + "." + cn.split("\\")[-1].split("$")[-1]
                src = c.get("attributes", {}).get("src", "").split(":")[0]
                bram = d * w >= LUTRAM_MAX_BITS
                mems.append(dict(name=name, src=os.path.basename(src), depth=d, width=w, bits=d * w,
                                 bram=bram, ramb18=n18(d, w) if bram else 0))
    mems.sort(key=lambda m: -m["bits"])
    return mems


def from_logs(p, dev, key):
    """Result of an earlier nextpnr run from its log (`--from-logs`)."""
    log = f"{LOGS}/ecp5_{key}_flash.log"
    if not os.path.exists(log):
        return None
    txt = open(log).read()
    u = util(log)
    done = "Program finished normally" in txt
    d = dict(rc=0 if done else None, seconds=None, fits=done, fmax_mhz=fmax(log) if done else None,
             util={n: u[n] for n in ("TRELLIS_COMB", "TRELLIS_FF", "DP16KD", "MULT18X18D") if n in u})
    # date of the run: commit date of the log if it is committed, else its file date
    g = subprocess.run(["git", "log", "-1", "--format=%cs", "--", log], cwd=ROOT, capture_output=True, text=True)
    d["source_date"] = g.stdout.strip() or time.strftime("%Y-%m-%d", time.gmtime(os.path.getmtime(log)))
    d["source_log"] = os.path.relpath(log, ROOT)
    if not done:
        ov = re.findall(r"Info:\s+\d+ \|\s+\d+\s+\d+ \|\s+\d+\s+\d+ \|\s+(\d+)\|\s+[\d.]+\s+([\d.]+)\|", txt)
        d["note"] = ("routing NOT completed: the run was stopped (container restart) with "
                     f"{ov[-1][0]} overused wires after {float(ov[-1][1]):.0f} s of router1") if ov else "not completed"
    return d


def main():
    if "--from-logs" in sys.argv:
        # rebuild the json / report from the logs of earlier runs (no synthesis or P&R)
        res = json.load(open(os.path.join(JS, "ppa_flash.json"))) if os.path.exists(os.path.join(JS, "ppa_flash.json")) \
            else dict(runs={})
        res["lane_memories"] = lane_memories()
        res["ramb18_per_lane_est"] = sum(m["ramb18"] for m in res["lane_memories"])
        for p in PS + PS_MAX:
            ylog = f"{LOGS}/yosys_ecp5_flash{p}.log"
            if not os.path.exists(ylog):
                continue
            cells = yosys_cells(ylog)
            r = dict(P=p, synth_s=None, from_max=p in PS_MAX,
                     yosys={k: cells.get(k, 0) for k in ("DP16KD", "MULT18X18D", "LUT4", "TRELLIS_FF", "CCU2C")})
            for dev, key in (("LFE5U-85F", f"85f_{p}"), ("LFE5U-25F", f"25f_{p}")):
                d = from_logs(p, dev, key)
                if d:
                    r[dev] = d
            res["runs"][str(p)] = r
        report(res)
        return 0
    do_max = "--max" in sys.argv
    os.makedirs(B, exist_ok=True)
    os.makedirs(LOGS, exist_ok=True)
    os.makedirs(JS, exist_ok=True)
    out_json = os.path.join(JS, "ppa_flash.json")
    prev = json.load(open(out_json)) if os.path.exists(out_json) else {}
    mems = lane_memories()
    r18_lane = sum(m["ramb18"] for m in mems)
    res = dict(lane_memories=mems, ramb18_per_lane_est=r18_lane, runs={})
    rtl = " ".join(RTL)

    if do_max:
        res = prev
        res["lane_memories"], res["ramb18_per_lane_est"] = mems, r18_lane
        ps = PS_MAX
    else:
        ps = PS
        # keep the runs that only `make pnr_flash_max` produces (marked from_max)
        for k, v in prev.get("runs", {}).items():
            if int(k) not in PS and v.get("from_max"):
                res["runs"][k] = v
    synth = {p: (f"yosys -q -l {LOGS}/yosys_ecp5_flash{p}.log -p 'read_verilog -sv {rtl}; "
                 f"chparam -set FLASH_P {p} pnr_flash_wrapper; synth_ecp5 -top pnr_flash_wrapper "
                 f"-json {B}/ecp5_flash{p}.json'", f"{LOGS}/yosys_ecp5_flash{p}.stdout") for p in ps}
    with cf.ThreadPoolExecutor(4) as ex:
        fut = {p: ex.submit(sh, c, l) for p, (c, l) in synth.items()}
        st = {p: f.result() for p, f in fut.items()}
    pnr = {}
    for p in ps:
        assert st[p][0] == 0, f"yosys failed for FLASH_P={p}"
        cells = yosys_cells(f"{LOGS}/yosys_ecp5_flash{p}.log")
        res["runs"][str(p)] = dict(P=p, synth_s=st[p][1], from_max=do_max, yosys={k: cells.get(k, 0) for k in
                                                                 ("DP16KD", "MULT18X18D", "LUT4", "TRELLIS_FF", "CCU2C")})
        pnr[f"85f_{p}"] = (f"nextpnr-ecp5 --85k --package CABGA381 --speed 6 --freq 75 --seed 1 --timing-allow-fail "
                           f"--json {B}/ecp5_flash{p}.json", p, "LFE5U-85F")
        y = res["runs"][str(p)]["yosys"]
        if y["DP16KD"] <= 56 and y["MULT18X18D"] <= 28:
            pnr[f"25f_{p}"] = (f"nextpnr-ecp5 --25k --package CABGA256 --speed 6 --freq 75 --seed 1 "
                               f"--timing-allow-fail --json {B}/ecp5_flash{p}.json", p, "LFE5U-25F")
    with cf.ThreadPoolExecutor(4) as ex:
        fut = {k: ex.submit(sh, c, f"{LOGS}/ecp5_{k}_flash.log") for k, (c, _, _) in pnr.items()}
        rc = {k: f.result() for k, f in fut.items()}
    for k, (_, p, dev) in pnr.items():
        log = f"{LOGS}/ecp5_{k}_flash.log"
        u = util(log)
        res["runs"][str(p)][dev] = dict(rc=rc[k][0], seconds=rc[k][1], fits=rc[k][0] == 0, fmax_mhz=fmax(log),
                                        source_date=time.strftime("%Y-%m-%d", time.gmtime()),
                                        source_log=os.path.relpath(log, ROOT),
                                        util={n: u[n] for n in ("TRELLIS_COMB", "TRELLIS_FF", "DP16KD", "MULT18X18D")
                                              if n in u})
        print(f"FLASH_P={p:2d} {dev}: rc={rc[k][0]} fmax={fmax(log)} DP16KD={u.get('DP16KD')} "
              f"COMB={u.get('TRELLIS_COMB')} ({rc[k][1]} s)")
    report(res)
    return 0


def report(res):
    # pixel periods (clk / pixel) measured by the flash regression (seed 0, bulk set)
    try:
        bx = json.load(open(os.path.join(JS, "bitexact_flash.json")))
        per = {g["P"]: g["bulk_seed0_cycles"] / g["bulk_seed0_pixels"] for g in bx["groups"]
               if g.get("bulk_seed0_pixels")}
    except Exception:  # noqa: BLE001
        per = {}
    res["pixel_period_clk"] = {str(k): round(v, 2) for k, v in per.items()}
    r18 = res["ramb18_per_lane_est"]
    runs = {int(k): v for k, v in res["runs"].items()}
    ps = sorted(runs)
    p1 = runs[1]["yosys"]
    ecp5_cap = {d: min(c["DP16KD"] // p1["DP16KD"], c["MULT18X18D"] // p1["MULT18X18D"]) for d, c in ECP5.items()}
    ecp5_ebr_cap = {d: c["DP16KD"] // p1["DP16KD"] for d, c in ECP5.items()}
    x7 = dict(ramb18_per_lane=r18, ramb36_per_lane=r18 / 2, pmax_bram=XC7Z020["RAMB18"] // r18,
              pmax_dsp_at_least=XC7Z020["DSP48E1"] // max(p1["MULT18X18D"], 1),
              per_p={str(p): dict(RAMB18=r18 * p, RAMB36_sites=math.ceil(r18 * p / 2)) for p in ps})
    res["xc7z020_estimate"] = x7
    res["ecp5_pmax_by_counts"] = ecp5_cap
    res["ecp5_ebr_only_pmax"] = ecp5_ebr_cap
    res["ecp5_ebr_predicted_per_lane"] = r18
    res["ecp5_ebr_prediction_matches"] = all(runs[p]["yosys"]["DP16KD"] == r18 * p for p in ps)
    fits85 = [p for p in ps if runs[p].get("LFE5U-85F", {}).get("fits")]
    res["largest_p_routed_85f"] = max(fits85) if fits85 else None
    json.dump(res, open(os.path.join(JS, "ppa_flash.json"), "w"), indent=1)

    with open(os.path.join(ROOT, "reports", "ppa_flash.md"), "w") as f:
        f.write("# PPA — flash-array mode (stretch 4, added after the freeze)\n\n")
        f.write("What is gated (summary FL4): the P = 1, 2, 4 builds that `make all` produces place and route on the "
                "LFE5U-85F, and DP16KD = 3 x P. Fmax is NOT gated (reported only). The P = 8 and 16 rows come from "
                "`make pnr_flash_max` (not part of `make all`; the table shows the date the log was committed, which can be later than the run; the functional RTL "
                "has not changed since these runs) and are informational (FL5).\n\n")
        f.write("Top: `rtl/pnr_flash_wrapper.sv` (one LFSR event source per lane -> `dtof_flash_top` -> folded outputs), "
                "every lane the default engine (LOG2B_P = 10, COATES_P = 1). yosys 0.33 `synth_ecp5` + nextpnr-ecp5, "
                "75 MHz constraint, seed 1, `--timing-allow-fail`, so a build that misses 75 MHz still routes and its "
                "Fmax is reported.\n\n")
        f.write("## ECP5 (measured)\n\n| FLASH_P | DP16KD | MULT18X18D | LUT4 (yosys) | 85F COMB | 85F Fmax (MHz) | 75 MHz | "
                "85F result | 25F result | 25F Fmax (MHz) | px period (clk) | pixel rate @85F Fmax (Mpx/s) |\n"
                "|---:|---:|---:|---:|---:|---:|---|---|---|---:|---:|---:|\n")
        for p in ps:
            r = runs[p]
            y = r["yosys"]
            a = r.get("LFE5U-85F", {})
            b = r.get("LFE5U-25F")
            pp = per.get(p)
            rate = (a.get("fmax_mhz") or 0) / pp if pp and a.get("fmax_mhz") else None
            f.write(f"| {p} | {y['DP16KD']} | {y['MULT18X18D']} | {y['LUT4']:,} | "
                    f"{a.get('util', {}).get('TRELLIS_COMB', ('-',))[0] if a.get('util') else '-'} | "
                    f"{a.get('fmax_mhz') or '-'} | "
                    f"{('met' if a['fmax_mhz'] >= 75 else 'MISSED') if a.get('fmax_mhz') else '-'} | "
                    f"{'routed' if a.get('fits') else ('not completed (see below)' if a.get('note') else 'FAILED') if a else 'not run'}"
                    f"{' (pnr_flash_max, log committed ' + a.get('source_date', '?') + ')' if r.get('from_max') else ''} | "
                    f"{('routed' if b['fits'] else 'FAILED') if b else 'exceeds (yosys counts)'} | "
                    f"{b['fmax_mhz'] if b else '-'} | {f'{pp:.1f}' if pp else '-'} | "
                    f"{f'{rate:.3f}' if rate else '-'} |\n")
        rates = {p: runs[p]["LFE5U-85F"]["fmax_mhz"] / per[p] for p in ps
                 if p in per and runs[p].get("LFE5U-85F", {}).get("fmax_mhz")}
        res["pixel_rate_mpx_s"] = {str(p): round(v, 4) for p, v in rates.items()}
        gain = "; ".join(f"P = {p}: {rates[p] / rates[1]:.2f}x" for p in sorted(rates) if p > 1) if 1 in rates else ""
        f.write(f"\nPixel period = cycles / pixels of the seed-0 bulk runs of `make verilator_flash` (32 x 24 images, "
                f"B = 1024, ~300 beats / pixel), i.e. the P-lane engine's clocks per image pixel; pixel rate = Fmax / period. "
                f"Per lane the period stays the single-pixel one (scan-bound, B + 3 clk), so the clocks per image pixel "
                f"fall as 1/P. The pixel rate does NOT scale linearly, because Fmax falls with P: rate gain vs P = 1 "
                f"(unrounded) {gain}. P = 4 and P = 8 miss the 75 MHz constraint (they route only because of "
                f"`--timing-allow-fail`).\n\n")
        f.write(f"Per-lane yosys counts are exactly P x (P = 1): DP16KD {p1['DP16KD']}, MULT18X18D {p1['MULT18X18D']}. "
                f"Count-only capacity (no routing claim): LFE5U-25F P <= {ecp5_cap['LFE5U-25F']}, LFE5U-85F P <= "
                f"{ecp5_cap['LFE5U-85F']} (EBR alone would allow {ecp5_ebr_cap['LFE5U-25F']} / {ecp5_ebr_cap['LFE5U-85F']}: "
                f"the multipliers, 7 per lane, run out first). Routing may limit P well before that: P = 16 did not "
                f"finish routing (below), and no P between 8 and 22 was routed. Largest P placed and routed on the 85F here: "
                f"{res['largest_p_routed_85f']}. P = 8 and 16 are run by `make pnr_flash_max` (not part of `make all`: "
                f"P = 8 takes ~25 min of nextpnr, P = 16 more than 70 min); P = {ecp5_cap['LFE5U-85F']} (the count limit) "
                f"was not attempted.\n\n")
        for p in ps:
            for dev in ("LFE5U-85F", "LFE5U-25F"):
                if runs[p].get(dev, {}).get("note"):
                    f.write(f"FLASH_P = {p} on the {dev}: {runs[p][dev]['note']} (placement completed, "
                            f"{runs[p][dev]['util'].get('TRELLIS_COMB', ('?',))[0]} COMB). It is therefore NOT claimed to "
                            f"route; the largest measured fit is P = {res['largest_p_routed_85f']}.\n\n")
        f.write("## Memories of one lane (yosys `memory -nomap` of dtof_top) and the BRAM18 mapping\n\n"
                "| memory | source | depth x width | bits | mapped to | RAMB18 / DP16KD |\n|---|---|---|---:|---|---:|\n")
        for m in res["lane_memories"]:
            f.write(f"| {m['name']} | {m['src']} | {m['depth']} x {m['width']} | {m['bits']:,} | "
                    f"{'block RAM' if m['bram'] else 'LUTRAM / FF (< 4 Kbit)'} | {m['ramb18']} |\n")
        f.write(f"\nn18(D x W) = min over (d, w) in {{16K x 1, 8K x 2, 4K x 4, 2K x 9, 1K x 18, 512 x 36}} of "
                f"ceil(D / d) * ceil(W / w); per lane **{r18} x 18 Kbit blocks**. DP16KD has the same aspect ratios, so the "
                f"same formula predicts the ECP5 count: {r18} x P, "
                f"{'matches' if res['ecp5_ebr_prediction_matches'] else 'DOES NOT match'} the measured DP16KD for every P above.\n\n")
        f.write("## xc7z020 (ESTIMATED, NOT RUN — Vivado is not available; formula above)\n\n"
                "| FLASH_P | RAMB18 | RAMB36 sites = ceil(RAMB18 / 2) | of 140 RAMB36 |\n|---:|---:|---:|---:|\n")
        for p in ps:
            q = x7["per_p"][str(p)]
            f.write(f"| {p} | {q['RAMB18']} | {q['RAMB36_sites']} | {100 * q['RAMB36_sites'] / 140:.1f} % |\n")
        f.write(f"\nBRAM-limited P on xc7z020: floor(280 / {r18}) = **{x7['pmax_bram']}** (140 RAMB36 = 280 RAMB18). "
                f"DSPs (estimate, not a bound): a lane uses {p1['MULT18X18D']} MULT18X18D on ECP5, where yosys splits wider "
                f"products into several 18 x 18 blocks; a DSP48E1 is 25 x 18, so the same products need at most "
                f"{p1['MULT18X18D']} and possibly fewer DSP48E1 per lane. The DSP-limited P is therefore at least "
                f"floor(220 / {p1['MULT18X18D']}) = {x7['pmax_dsp_at_least']}, and higher if Vivado needs fewer slices; "
                f"the DSPs run out before the BRAM unless a lane needs fewer than 220 / {x7['pmax_bram']} = "
                f"{220 / x7['pmax_bram']:.1f} DSP48E1. LUTs are not estimated (ECP5 LUT4 counts do not convert to LUT6 "
                f"reliably), and the routed limit may be lower still, as on ECP5. Assumptions: the 256 x 25 Coates ln ROM goes to block RAM as on ECP5 (if "
                f"Vivado puts it in LUTs, {r18 - 1} RAMB18 per lane); the two 1024 x 16 histogram banks (ping-pong) are "
                f"one RAMB18 each in 1K x 18 mode; Vivado packs RAMB18 pairs into RAMB36 sites. `vivado/build_flash_xc7z020.tcl` "
                f"is provided, NOT RUN.\n\n")
        f.write("Figure: `docs/img/flash_ebr_budget.png` (18-Kbit blocks vs P against the device capacities).\n")
    json.dump(res, open(os.path.join(JS, "ppa_flash.json"), "w"), indent=1)
    plot(res, ps, per)


def plot(res, ps, per):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    r18 = res["ramb18_per_lane_est"]
    runs = {int(k): v for k, v in res["runs"].items()}
    fig, (ax, bx) = plt.subplots(1, 2, figsize=(11, 4.2))
    xs = list(range(1, 101))
    ax.plot(xs, [r18 * x for x in xs], color="#4a6fa5", lw=1.5, label=f"model: {r18} x P blocks (ECP5 = xc7 estimate)")
    ax.plot(ps, [runs[p]["yosys"]["DP16KD"] for p in ps], "o", color="#4a6fa5", label="ECP5 DP16KD (measured)")
    for cap, lab, col in ((56, "ECP5-25F: 56 DP16KD", "#c77c2e"), (208, "ECP5-85F: 208 DP16KD", "#b5453b"),
                          (280, "xc7z020: 140 RAMB36 = 280 RAMB18", "#3b8b5a")):
        ax.axhline(cap, color=col, ls="--", lw=1)
        ax.text(1.1, cap * 1.07, lab, color=col, fontsize=8)
    ax.set_xscale("log", base=2)
    ax.set_yscale("log", base=2)
    ax.set_xlabel("FLASH_P (pixel lanes)")
    ax.set_ylabel("18-Kbit block RAMs")
    ax.set_title("EBR / BRAM budget (xc7z020: estimated, not run)", fontsize=10)
    ax.legend(fontsize=7, loc="lower right")
    ax.grid(alpha=0.3, which="both")
    pp = [p for p in ps if p in per and runs[p].get("LFE5U-85F", {}).get("fmax_mhz")]
    if pp:
        bx.plot(pp, [runs[p]["LFE5U-85F"]["fmax_mhz"] / per[p] for p in pp], "o-", color="#4a6fa5",
                label="measured: Fmax(85F) / pixel period")
        b1 = runs[pp[0]]["LFE5U-85F"]["fmax_mhz"] / per[pp[0]] / pp[0]
        bx.plot(pp, [b1 * p for p in pp], ":", color="#888", label="ideal linear scaling")
    bx.set_xscale("log", base=2)
    bx.set_xlabel("FLASH_P")
    bx.set_ylabel("pixel rate (Mpx/s)")
    bx.set_title("Pixel rate vs P (B = 1024; Fmax falls with P)", fontsize=10)
    bx.legend(fontsize=7)
    bx.grid(alpha=0.3, which="both")
    fig.tight_layout()
    os.makedirs(os.path.join(ROOT, "docs", "img"), exist_ok=True)
    fig.savefig(os.path.join(ROOT, "docs", "img", "flash_ebr_budget.png"), dpi=130)


if __name__ == "__main__":
    sys.exit(main())
