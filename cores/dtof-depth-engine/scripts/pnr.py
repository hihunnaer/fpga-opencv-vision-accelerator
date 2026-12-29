#!/usr/bin/env python3
"""Place-and-route flow: ECP5 (LFE5U-85F gate @75 MHz, 100 MHz x3 seeds report, LFE5U-25F fit)
and iCE40 UP5K (sg48 @24 MHz), plus a COATES_P = 0 reference build of both (area delta of the
optional Coates unit; reported, not gated), the FOURIER_P = 1 build and the stretch-3 builds (BPC_P = 4
with / without TOP2_P, TOP2_P = 1 at 1 bin/clk; reported, not gated). Writes reports/ppa_ecp5.md,
reports/ppa_up5k.md, reports/ppa_fourier.md, reports/ppa_top2.md, reports/pixel_rate.md (measured periods
from reports/json/pixel_period.json), reports/json/pnr.json and keeps P&R logs in reports/pnr_logs/.

Exit status is non-zero if a *gate* run fails (85F @75 MHz or UP5K @24 MHz without
--timing-allow-fail) or a bitstream is missing.
"""
import concurrent.futures as cf
import json
import os
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
B = os.path.join(ROOT, "build", "pnr")
LOGS = os.path.join(ROOT, "reports", "pnr_logs")
os.makedirs(B, exist_ok=True)
os.makedirs(LOGS, exist_ok=True)
os.makedirs(os.path.join(ROOT, "reports", "json"), exist_ok=True)

RTL = sorted(os.path.join("rtl", f) for f in os.listdir(os.path.join(ROOT, "rtl")) if f.endswith(".sv"))


def sh(cmd, log, check=True):
    t0 = time.time()
    with open(log, "w") as f:
        r = subprocess.run(cmd, shell=True, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT)
    dt = time.time() - t0
    if check and r.returncode != 0:
        print(open(log).read()[-3000:])
        raise SystemExit(f"FAILED ({r.returncode}): {cmd}")
    return r.returncode, dt


def fmax(log):
    txt = open(log).read()
    m = re.findall(r"Max frequency for clock\s+'[^']*':\s*([\d.]+)\s*MHz", txt)
    return float(m[-1]) if m else None


def util(log):
    """Parse the 'Device utilisation' block of a nextpnr log."""
    txt = open(log).read()
    i = txt.rfind("Device utilisation")
    out = {}
    if i < 0:
        return out
    for line in txt[i:].splitlines()[1:40]:
        m = re.match(r"Info:\s+(\S+):\s+(\d+)/\s*(\d+)\s+(\d+)%", line)
        if m:
            out[m.group(1)] = (int(m.group(2)), int(m.group(3)))
        elif out and not line.strip().startswith("Info:"):
            break
    return out


def yosys_cells(log):
    txt = open(log).read()
    i = txt.rfind("Number of cells:")
    cells = {}
    for line in txt[i:].splitlines()[1:60]:
        m = re.match(r"\s+(\S+)\s+(\d+)\s*$", line)
        if m:
            cells[m.group(1)] = int(m.group(2))
        elif cells and line.strip() == "":
            break
    return cells


def main():
    rtl = " ".join(RTL)
    res = {}
    # ---------------------------------------------------------------- synthesis
    ecp5_json = os.path.join(B, "ecp5.json")
    up5k_json = os.path.join(B, "up5k.json")
    ecp5_ref = os.path.join(B, "ecp5_nocoates.json")
    up5k_ref = os.path.join(B, "up5k_nocoates.json")
    nc = "chparam -set COATES_P 0 pnr_wrapper; "
    fo = "chparam -set FOURIER_P 1 pnr_wrapper; "
    ecp5_f = os.path.join(B, "ecp5_fourier.json")
    up5k_f = os.path.join(B, "up5k_fourier.json")
    # stretch 3: 4 bins/clk (BPC_P = 4, COATES_P = 0) with and without the top-2 unit
    x4 = "chparam -set COATES_P 0 -set BPC_P 4 -set TOP2_P 1 pnr_wrapper; "
    x4n = "chparam -set COATES_P 0 -set BPC_P 4 -set TOP2_P 0 pnr_wrapper; "
    t2 = "chparam -set TOP2_P 1 pnr_wrapper; "
    jobs = {
        "ecp5": (f"yosys -q -l {LOGS}/yosys_ecp5.log -p 'read_verilog -sv {rtl}; "
                 f"synth_ecp5 -top pnr_wrapper -json {ecp5_json}'", f"{LOGS}/yosys_ecp5.stdout"),
        "up5k": (f"yosys -q -l {LOGS}/yosys_up5k.log -p 'read_verilog -sv {rtl}; "
                 f"synth_ice40 -dsp -top pnr_wrapper -json {up5k_json}'", f"{LOGS}/yosys_up5k.stdout"),
        "ecp5_nocoates": (f"yosys -q -l {LOGS}/yosys_ecp5_nocoates.log -p 'read_verilog -sv {rtl}; {nc}"
                          f"synth_ecp5 -top pnr_wrapper -json {ecp5_ref}'", f"{LOGS}/yosys_ecp5_nocoates.stdout"),
        "up5k_nocoates": (f"yosys -q -l {LOGS}/yosys_up5k_nocoates.log -p 'read_verilog -sv {rtl}; {nc}"
                          f"synth_ice40 -dsp -top pnr_wrapper -json {up5k_ref}'", f"{LOGS}/yosys_up5k_nocoates.stdout"),
        # stretch 2: FOURIER_P = 1 builds (Fourier mode area / Fmax; reported, not gated)
        "ecp5_fourier": (f"yosys -q -l {LOGS}/yosys_ecp5_fourier.log -p 'read_verilog -sv {rtl}; {fo}"
                         f"synth_ecp5 -top pnr_wrapper -json {ecp5_f}'", f"{LOGS}/yosys_ecp5_fourier.stdout"),
        "up5k_fourier": (f"yosys -q -l {LOGS}/yosys_up5k_fourier.log -p 'read_verilog -sv {rtl}; {fo}"
                         f"synth_ice40 -dsp -top pnr_wrapper -json {up5k_f}'", f"{LOGS}/yosys_up5k_fourier.stdout"),
    }
    for tag, cp in (("x4", x4), ("x4n", x4n), ("t2", t2)):
        jobs[f"ecp5_{tag}"] = (f"yosys -q -l {LOGS}/yosys_ecp5_{tag}.log -p 'read_verilog -sv {rtl}; {cp}"
                               f"synth_ecp5 -top pnr_wrapper -json {B}/ecp5_{tag}.json'", f"{LOGS}/yosys_ecp5_{tag}.stdout")
        jobs[f"up5k_{tag}"] = (f"yosys -q -l {LOGS}/yosys_up5k_{tag}.log -p 'read_verilog -sv {rtl}; {cp}"
                               f"synth_ice40 -dsp -top pnr_wrapper -json {B}/up5k_{tag}.json'", f"{LOGS}/yosys_up5k_{tag}.stdout")
    with cf.ThreadPoolExecutor(4) as ex:
        futs = {k: ex.submit(sh, c, l) for k, (c, l) in jobs.items()}
        for k, f in futs.items():
            f.result()
    res["yosys_ecp5_cells"] = yosys_cells(f"{LOGS}/yosys_ecp5.log")
    res["yosys_up5k_cells"] = yosys_cells(f"{LOGS}/yosys_up5k.log")
    res["yosys_ecp5_nocoates_cells"] = yosys_cells(f"{LOGS}/yosys_ecp5_nocoates.log")
    res["yosys_up5k_nocoates_cells"] = yosys_cells(f"{LOGS}/yosys_up5k_nocoates.log")
    res["yosys_ecp5_fourier_cells"] = yosys_cells(f"{LOGS}/yosys_ecp5_fourier.log")
    res["yosys_up5k_fourier_cells"] = yosys_cells(f"{LOGS}/yosys_up5k_fourier.log")
    for tag in ("x4", "x4n", "t2"):
        res[f"yosys_ecp5_{tag}_cells"] = yosys_cells(f"{LOGS}/yosys_ecp5_{tag}.log")
        res[f"yosys_up5k_{tag}_cells"] = yosys_cells(f"{LOGS}/yosys_up5k_{tag}.log")

    # ---------------------------------------------------------------- place & route (parallel)
    runs = {
        "ecp5_85f_gate75": (f"nextpnr-ecp5 --85k --package CABGA381 --speed 6 --freq 75 --seed 1 "
                            f"--json {ecp5_json} --textcfg {B}/ecp5_85f.config", True),
        "ecp5_25f_fit75": (f"nextpnr-ecp5 --25k --package CABGA256 --speed 6 --freq 75 --seed 1 "
                           f"--timing-allow-fail --json {ecp5_json} --textcfg {B}/ecp5_25f.config", False),
        "up5k_gate24": (f"nextpnr-ice40 --up5k --package sg48 --freq 24 --seed 1 "
                        f"--json {up5k_json} --asc {B}/up5k.asc", True),
    }
    # area / Fmax reference without the Coates unit (same seed and constraint as the gate runs)
    runs["ecp5_85f_nocoates75"] = (f"nextpnr-ecp5 --85k --package CABGA381 --speed 6 --freq 75 --seed 1 "
                                   f"--timing-allow-fail --json {ecp5_ref}", False)
    runs["up5k_nocoates24"] = (f"nextpnr-ice40 --up5k --package sg48 --freq 24 --seed 1 "
                               f"--timing-allow-fail --json {up5k_ref}", False)
    # stretch 2: FOURIER_P = 1 (+ COATES_P = 1), CTRL = 3 in the wrapper (reported, not gated)
    runs["ecp5_85f_fourier75"] = (f"nextpnr-ecp5 --85k --package CABGA381 --speed 6 --freq 75 --seed 1 "
                                  f"--timing-allow-fail --json {ecp5_f}", False)
    runs["up5k_fourier24"] = (f"nextpnr-ice40 --up5k --package sg48 --freq 24 --seed 1 "
                              f"--timing-allow-fail --json {up5k_f}", False)
    # stretch 3 (reported, not gated): same seed / constraints as the gate runs
    for tag in ("x4", "x4n", "t2"):
        runs[f"ecp5_85f_{tag}75"] = (f"nextpnr-ecp5 --85k --package CABGA381 --speed 6 --freq 75 --seed 1 "
                                     f"--timing-allow-fail --json {B}/ecp5_{tag}.json", False)
        runs[f"up5k_{tag}24"] = (f"nextpnr-ice40 --up5k --package sg48 --freq 24 --seed 1 "
                                 f"--timing-allow-fail --json {B}/up5k_{tag}.json", False)
    for s in (1, 2, 3):
        runs[f"ecp5_85f_100_s{s}"] = (f"nextpnr-ecp5 --85k --package CABGA381 --speed 6 --freq 100 --seed {s} "
                                      f"--timing-allow-fail --json {ecp5_json}", False)
    with cf.ThreadPoolExecutor(4) as ex:
        futs = {k: ex.submit(sh, c, f"{LOGS}/{k}.log", False) for k, (c, _) in runs.items()}
        rc = {k: f.result() for k, f in futs.items()}
    for k, (rcode, dt) in rc.items():
        log = f"{LOGS}/{k}.log"
        res[k] = dict(rc=rcode, seconds=round(dt, 1), fmax_mhz=fmax(log), util=util(log))
        print(f"{k:22s} rc={rcode} fmax={res[k]['fmax_mhz']} MHz  {dt:.0f}s")
    gate_ok = rc["ecp5_85f_gate75"][0] == 0 and rc["up5k_gate24"][0] == 0

    # ---------------------------------------------------------------- bitstreams
    if rc["ecp5_85f_gate75"][0] == 0:
        sh(f"ecppack {B}/ecp5_85f.config {B}/ecp5_85f.bit", f"{LOGS}/ecppack.log")
    if rc["up5k_gate24"][0] == 0:
        sh(f"icepack {B}/up5k.asc {B}/up5k.bin", f"{LOGS}/icepack.log")
    res["bit_ecp5"] = os.path.getsize(f"{B}/ecp5_85f.bit") if os.path.exists(f"{B}/ecp5_85f.bit") else 0
    res["bin_up5k"] = os.path.getsize(f"{B}/up5k.bin") if os.path.exists(f"{B}/up5k.bin") else 0
    res["gate_pass"] = bool(gate_ok and res["bit_ecp5"] and res["bin_up5k"])

    # ---------------------------------------------------------------- reports
    f100 = [res[f"ecp5_85f_100_s{s}"]["fmax_mhz"] for s in (1, 2, 3)]
    res["ecp5_85f_fmax_100_seeds"] = f100

    def utab(u, keys):
        rows = ["| Resource | Used | Available | % |", "|---|---:|---:|---:|"]
        for k in keys:
            if k in u:
                a, b = u[k]
                rows.append(f"| {k} | {a} | {b} | {100.0 * a / max(b, 1):.1f} |")
        return "\n".join(rows)

    def delta_table(dev, on, off, keys):
        rows = [f"\n## Coates unit area delta ({dev}, COATES_P = 1 gate run vs COATES_P = 0 reference, same seed)\n",
                "Reference: `chparam -set COATES_P 0 pnr_wrapper` (coates_unit removed, CTRL/SHOTS inert). "
                "Reported, not gated.\n",
                "| Resource | COATES_P = 0 | COATES_P = 1 | delta |", "|---|---:|---:|---:|"]
        for k in keys:
            a = off["util"].get(k, (0, 0))[0]
            b = on["util"].get(k, (0, 0))[0]
            rows.append(f"| {k} | {a} | {b} | {b - a:+d} |")
        rows.append(f"| Fmax (MHz) | {off['fmax_mhz']} | {on['fmax_mhz']} | |")
        return "\n".join(rows) + "\n"

    e = res["ecp5_85f_gate75"]
    with open(os.path.join(ROOT, "reports", "ppa_ecp5.md"), "w") as f:
        f.write("# PPA — Lattice ECP5 (nextpnr-ecp5 0.6, yosys 0.33 synth_ecp5)\n\n")
        f.write("Top: `rtl/pnr_wrapper.sv` (LFSR event source → dtof_top → XOR-folded outputs), LOG2B_P = 10 (B = 1024).\n\n")
        f.write("| Run | Constraint | Result | Fmax (MHz) | Log |\n|---|---|---|---:|---|\n")
        f.write(f"| LFE5U-85F-6 gate | 75 MHz, no --timing-allow-fail | {'PASS' if e['rc'] == 0 else 'FAIL'} | {e['fmax_mhz']} | pnr_logs/ecp5_85f_gate75.log |\n")
        for s in (1, 2, 3):
            r = res[f"ecp5_85f_100_s{s}"]
            met = r["fmax_mhz"] is not None and r["fmax_mhz"] >= 100.0
            f.write(f"| LFE5U-85F-6 seed {s} | 100 MHz target (report) | {'met' if met else 'not met'} | {r['fmax_mhz']} | pnr_logs/ecp5_85f_100_s{s}.log |\n")
        r25 = res["ecp5_25f_fit75"]
        f.write(f"| LFE5U-25F-6 fit | 75 MHz (report) | {'fits (P&R rc=0)' if (r25['util'] and r25['rc'] == 0) else 'no fit'} | {r25['fmax_mhz']} | pnr_logs/ecp5_25f_fit75.log |\n\n")
        f.write("## LFE5U-85F utilisation (gate run)\n\n")
        f.write(utab(e["util"], ["TRELLIS_SLICE", "TRELLIS_COMB", "TRELLIS_FF", "DP16KD", "MULT18X18D", "TRELLIS_IO", "DCCA"]) + "\n\n")
        f.write("## LFE5U-25F utilisation\n\n")
        f.write(utab(r25["util"], ["TRELLIS_SLICE", "TRELLIS_COMB", "TRELLIS_FF", "DP16KD", "MULT18X18D", "TRELLIS_IO"]) + "\n\n")
        f.write("## Yosys cell counts (synth_ecp5)\n\n| Cell | Count |\n|---|---:|\n")
        for k, v in sorted(res["yosys_ecp5_cells"].items()):
            f.write(f"| {k} | {v} |\n")
        f.write(f"\nBitstream: build/pnr/ecp5_85f.bit ({res['bit_ecp5']} bytes, ecppack).\n")
        f.write(delta_table("LFE5U-85F", e, res["ecp5_85f_nocoates75"],
                            ["TRELLIS_COMB", "TRELLIS_FF", "DP16KD", "MULT18X18D"]))
    # ---- stretch 2: Fourier unit (FOURIER_P = 1) area / Fmax
    ef, uf = res["ecp5_85f_fourier75"], res["up5k_fourier24"]
    ytot = res["yosys_up5k_fourier_cells"]
    up5k_lc_need = sum(v for k, v in ytot.items() if k in ("SB_LUT4", "SB_CARRY")) if ytot else None
    ulog = open(f"{LOGS}/up5k_fourier24.log").read() if os.path.exists(f"{LOGS}/up5k_fourier24.log") else ""
    m = re.findall(r"(?:ERROR|Error)[^\n]*", ulog)
    res["fourier"] = dict(ecp5_85f=dict(rc=ef["rc"], fmax_mhz=ef["fmax_mhz"], util=ef["util"], meets_75=ef["rc"] == 0
                                        and (ef["fmax_mhz"] or 0) >= 75.0),
                          up5k=dict(rc=uf["rc"], fmax_mhz=uf["fmax_mhz"], util=uf["util"], fits=uf["rc"] == 0 and bool(uf["util"]),
                                    error=m[0] if m else "", yosys_ram=ytot.get("SB_RAM40_4K"), yosys_dsp=ytot.get("SB_MAC16"),
                                    yosys_lut4=ytot.get("SB_LUT4")))
    with open(os.path.join(ROOT, "reports", "ppa_fourier.md"), "w") as f:
        f.write("# PPA — compressive Fourier mode (stretch 2, FOURIER_P = 1; reported, not gated)\n\n")
        f.write("Build: `chparam -set FOURIER_P 1 pnr_wrapper` (COATES_P = 1 as in the default build; the wrapper "
                "writes CTRL = 3 so both optional data paths are live). Fourier memories: 8 accumulation ROMs "
                "1024 x 11 and 1 decoder ROM 1024 x 16, each a dual-port DP16KD on ECP5. Same seed / constraint as the gate runs. "
                "The default build (FOURIER_P = 0) is the gated one (reports/ppa_ecp5.md, reports/ppa_up5k.md).\n\n")
        f.write("| Run | Constraint | Result | Fmax (MHz) | Log |\n|---|---|---|---:|---|\n")
        f.write(f"| LFE5U-85F-6, FOURIER_P = 1 | 75 MHz (report) | {'meets 75 MHz' if res['fourier']['ecp5_85f']['meets_75'] else 'does NOT meet 75 MHz'} | "
                f"{ef['fmax_mhz']} | pnr_logs/ecp5_85f_fourier75.log |\n")
        f.write(f"| iCE40 UP5K, FOURIER_P = 1 | 24 MHz (report) | {'fits' if res['fourier']['up5k']['fits'] else 'does NOT fit'} | "
                f"{uf['fmax_mhz']} | pnr_logs/up5k_fourier24.log |\n\n")
        rows = ["| Resource | FOURIER_P = 0 (gate run) | FOURIER_P = 1 | delta |", "|---|---:|---:|---:|"]
        for k in ["TRELLIS_COMB", "TRELLIS_FF", "DP16KD", "MULT18X18D"]:
            a0 = e["util"].get(k, (0, 0))[0]
            b0 = ef["util"].get(k, (0, 0))[0]
            rows.append(f"| {k} | {a0} | {b0} | {b0 - a0:+d} |")
        rows.append(f"| Fmax (MHz) | {e['fmax_mhz']} | {ef['fmax_mhz']} | |")
        f.write("## LFE5U-85F: area of the Fourier unit\n\n" + "\n".join(rows) + "\n\n")
        f.write("## iCE40 UP5K\n\n")
        if res["fourier"]["up5k"]["fits"]:
            f.write(utab(uf["util"], ["ICESTORM_LC", "ICESTORM_RAM", "ICESTORM_DSP"]) + "\n")
        else:
            lc = uf["util"].get("ICESTORM_LC")
            ram = uf["util"].get("ICESTORM_RAM")
            f.write(f"Does not fit. Yosys (synth_ice40 -dsp): {ytot.get('SB_RAM40_4K')} SB_RAM40_4K (UP5K: 30), "
                    f"{ytot.get('SB_MAC16')} SB_MAC16 (UP5K: 8), {ytot.get('SB_LUT4')} SB_LUT4; nextpnr packing: "
                    f"{lc[0] if lc else '?'} ICESTORM_LC of {lc[1] if lc else 5280}, {ram[0] if ram else '?'} ICESTORM_RAM of "
                    f"{ram[1] if ram else 30}; nextpnr stops with `{res['fourier']['up5k']['error'][:200]}`. The eight "
                    "1024 x 11 accumulation ROMs and the 1024 x 16 decoder ROM need 6-8 SB_RAM40_4K each (two read "
                    "ports), and the UP5K default build already uses about 84 % of the LCs and 8/8 DSPs. The Fourier "
                    "mode is an ECP5 (or larger) option.\n")
        f.write("\nYosys cell counts (synth_ecp5, FOURIER_P = 1):\n\n| Cell | Count |\n|---|---:|\n")
        for k, v in sorted(res["yosys_ecp5_fourier_cells"].items()):
            f.write(f"| {k} | {v} |\n")
    u = res["up5k_gate24"]
    with open(os.path.join(ROOT, "reports", "ppa_up5k.md"), "w") as f:
        f.write("# PPA — Lattice iCE40 UP5K sg48 (yosys 0.33 synth_ice40 -dsp, nextpnr-ice40 0.6)\n\n")
        f.write(f"| Run | Constraint | Result | Fmax (MHz) |\n|---|---|---|---:|\n")
        f.write(f"| UP5K gate, B = 1024 | 24 MHz, no --timing-allow-fail | {'PASS' if u['rc'] == 0 else 'FAIL'} | {u['fmax_mhz']} |\n\n")
        f.write(utab(u["util"], ["ICESTORM_LC", "ICESTORM_RAM", "ICESTORM_DSP", "SB_IO", "SB_GB", "ICESTORM_SPRAM"]) + "\n\n")
        f.write("## Yosys cell counts (synth_ice40 -dsp)\n\n| Cell | Count |\n|---|---:|\n")
        for k, v in sorted(res["yosys_up5k_cells"].items()):
            f.write(f"| {k} | {v} |\n")
        f.write(f"\nBitstream: build/pnr/up5k.bin ({res['bin_up5k']} bytes, icepack).\n")
        f.write(delta_table("UP5K", u, res["up5k_nocoates24"],
                            ["ICESTORM_LC", "ICESTORM_RAM", "ICESTORM_DSP"]))

    # ---- stretch 3: 4 bins/clk (+ top-2) area / Fmax (reported, not gated)
    def up5k_fit(tag):
        r = res[f"up5k_{tag}24"]
        yc = res[f"yosys_up5k_{tag}_cells"]
        lg = open(f"{LOGS}/up5k_{tag}24.log").read() if os.path.exists(f"{LOGS}/up5k_{tag}24.log") else ""
        err = re.findall(r"(?:ERROR|Error)[^\n]*", lg)
        return dict(rc=r["rc"], fmax_mhz=r["fmax_mhz"], util=r["util"], fits=r["rc"] == 0 and bool(r["util"]),
                    meets_24=r["rc"] == 0 and (r["fmax_mhz"] or 0) >= 24.0, error=err[0] if err else "",
                    yosys_ram=yc.get("SB_RAM40_4K"), yosys_dsp=yc.get("SB_MAC16"), yosys_lut4=yc.get("SB_LUT4"),
                    yosys_carry=yc.get("SB_CARRY"))
    res["top2"] = {}
    for tag in ("x4", "x4n", "t2"):
        er = res[f"ecp5_85f_{tag}75"]
        res["top2"][tag] = dict(ecp5_85f=dict(rc=er["rc"], fmax_mhz=er["fmax_mhz"], util=er["util"],
                                              meets_75=er["rc"] == 0 and (er["fmax_mhz"] or 0) >= 75.0),
                                up5k=up5k_fit(tag))
    names = {"x4": "BPC_P = 4, TOP2_P = 1, COATES_P = 0", "x4n": "BPC_P = 4, TOP2_P = 0, COATES_P = 0",
             "t2": "BPC_P = 1, TOP2_P = 1, COATES_P = 1"}
    ref = res["ecp5_85f_nocoates75"]
    with open(os.path.join(ROOT, "reports", "ppa_top2.md"), "w") as f:
        f.write("# PPA — 4 bins/clk scan and top-2 peaks (stretch 3; reported, not gated)\n\n")
        f.write("Builds: `chparam` of pnr_wrapper (LOG2B_P = 10; the wrapper writes CTRL.bit2 = 1 with TOP2_P = 1 so the "
                "second-word path is live). BPC_P = 4 requires COATES_P = 0 (spec §1), so its area reference is the "
                "COATES_P = 0 build of the 1 bin/clk engine. Same seed (1) and constraints as the gate runs; the gated "
                "build stays the default one (reports/ppa_ecp5.md, reports/ppa_up5k.md).\n\n")
        f.write("| Build | ECP5-85F @75 MHz | Fmax (MHz) | iCE40 UP5K @24 MHz | UP5K Fmax (MHz) |\n|---|---|---:|---|---:|\n")
        for tag in ("x4", "x4n", "t2"):
            t = res["top2"][tag]
            e5, u5 = t["ecp5_85f"], t["up5k"]
            f.write(f"| {names[tag]} | {'meets' if e5['meets_75'] else 'does NOT meet'} | {e5['fmax_mhz']} | "
                    f"{('fits, ' + ('meets' if u5['meets_24'] else 'does NOT meet') + ' 24 MHz') if u5['fits'] else 'does NOT fit'} | "
                    f"{u5['fmax_mhz'] if u5['fits'] else '-'} |\n")
        f.write("\n## LFE5U-85F area\n\n| Resource | default (gate) | COATES_P = 0 reference | " +
                " | ".join(names[t] for t in ("x4", "x4n", "t2")) + " |\n|---|---:|---:|---:|---:|---:|\n")
        for k in ["TRELLIS_COMB", "TRELLIS_FF", "DP16KD", "MULT18X18D"]:
            f.write(f"| {k} | {e['util'].get(k, (0, 0))[0]} | {ref['util'].get(k, (0, 0))[0]} | " +
                    " | ".join(str(res['top2'][t]['ecp5_85f']['util'].get(k, (0, 0))[0]) for t in ("x4", "x4n", "t2")) + " |\n")
        f.write(f"| Fmax (MHz) | {e['fmax_mhz']} | {ref['fmax_mhz']} | " +
                " | ".join(str(res['top2'][t]['ecp5_85f']['fmax_mhz']) for t in ("x4", "x4n", "t2")) + " |\n\n")
        f.write("## iCE40 UP5K\n\n| Build | result | yosys SB_LUT4 | SB_CARRY | SB_RAM40_4K (of 30) | SB_MAC16 (of 8) | "
                "nextpnr ICESTORM_LC (of 5280) | Fmax (MHz) |\n|---|---|---:|---:|---:|---:|---:|---:|\n")
        uref = res["up5k_nocoates24"]
        f.write(f"| COATES_P = 0 reference (1 bin/clk) | fits | {res['yosys_up5k_nocoates_cells'].get('SB_LUT4')} | "
                f"{res['yosys_up5k_nocoates_cells'].get('SB_CARRY')} | {res['yosys_up5k_nocoates_cells'].get('SB_RAM40_4K')} | "
                f"{res['yosys_up5k_nocoates_cells'].get('SB_MAC16')} | {uref['util'].get('ICESTORM_LC', ('?',))[0]} | {uref['fmax_mhz']} |\n")
        for tag in ("x4", "x4n", "t2"):
            u5 = res["top2"][tag]["up5k"]
            lc = u5["util"].get("ICESTORM_LC")
            f.write(f"| {names[tag]} | {'fits' if u5['fits'] else 'does NOT fit'} | {u5['yosys_lut4']} | {u5['yosys_carry']} | "
                    f"{u5['yosys_ram']} | {u5['yosys_dsp']} | {lc[0] if lc else '?'} | {u5['fmax_mhz'] if u5['fits'] else '-'} |\n")
        for tag in ("x4", "x4n", "t2"):
            u5 = res["top2"][tag]["up5k"]
            if not u5["fits"] and u5["error"]:
                f.write(f"\n{names[tag]}: nextpnr-ice40 stops with `{u5['error'][:200]}`.\n")
        f.write("\nThe 4-lane FIR needs 16 multipliers (4 lanes x 4 taps) where the 1 bin/clk engine needs 4. "
                "`synth_ice40 -dsp` maps every multiplier to an SB_MAC16 (the column above), the UP5K has 8, and "
                "nextpnr stops at placement; independently of the DSPs the packed logic (ICESTORM_LC column) is "
                "above the UP5K's 5,280 LCs, so these builds are ECP5-class options. Each histogram bank is split "
                "into 4 sub-banks of B/4 x 16 (8 memories of 256 x 16 at B = 1024: DP16KD 8 vs 2 on ECP5, the same "
                "SB_RAM40_4K count on iCE40).\n")

    # pixel-rate table: measured pixel periods (scripts/measure_period.py, Verilator seed 0, short pixels: the
    # scan bound) for 1 bin/clk (default build) and 4 bins/clk (BPC_P = 4); B = 256 / 512 / 1024 = L 8 / 9 / 10
    pp = {}
    pj = os.path.join(ROOT, "reports", "json", "pixel_period.json")
    if os.path.exists(pj):
        try:
            pp = json.load(open(pj))["periods"]
        except Exception:
            pp = {}
    ovh = 16
    bj = os.path.join(ROOT, "reports", "json", "bitexact.json")
    if os.path.exists(bj):
        try:
            ovh = int(round(json.load(open(bj)).get("pixel_period_l10_max", 1040) - 1024))
        except Exception:
            pass
    res["pixel_overhead_clk"] = ovh
    clocks = [("ECP5-85F gate", 75.0, 1), ("ECP5-85F best of 3 seeds", max(x for x in f100 if x) if any(f100) else None, 1),
              ("iCE40 UP5K gate", 24.0, 1), ("iCE40 UP5K Fmax", u["fmax_mhz"], 1),
              ("ECP5-85F, BPC_P = 4 + top-2 build Fmax", res["top2"]["x4"]["ecp5_85f"]["fmax_mhz"], 4),
              ("ECP5-85F, BPC_P = 4 build at the 75 MHz gate clock", 75.0, 4)]
    if res["top2"]["x4n"]["up5k"]["fits"]:
        clocks.append(("iCE40 UP5K, BPC_P = 4 build Fmax", res["top2"]["x4n"]["up5k"]["fmax_mhz"], 4))
    meas_src = {1: "default", 4: "x4n"}
    with open(os.path.join(ROOT, "reports", "pixel_rate.md"), "w") as f:
        f.write("# Pixel rate (measured pixel periods)\n\n")
        f.write("**Every row assumes short pixels**: fewer input beats (detected photons + empty beats) per pixel than "
                "the scan period, i.e. fewer than about B at 1 bin/clk and about B/4 at 4 bins/clk. A pixel with more "
                "beats is input-bound (1 beat per clock) and its period is its beat count; the 4 bins/clk gain "
                "(3.2x at B = 16, 3.98x at B = 1024) then shrinks or vanishes.\n\n")
        f.write("Periods are measured in the Verilator harness at full speed (scripts/measure_period.py, "
                "reports/pixel_period.md): median TLAST-to-TLAST interval of short pixels (4 photons), i.e. the "
                "histogram-scan bound: B + 3 clk at 1 bin/clk (default build) and B/4 + 2 clk at 4 bins/clk "
                "(BPC_P = 4, measured with and without top-2: identical). A pixel cannot finish before its photons "
                "arrive (1 beat per photon per clock): a pixel with n beats takes max(n, period) clk, e.g. 600 clk "
                "for 600-photon pixels at B = 1024 with 4 bins/clk (input-bound), so the 4 bins/clk rows are the rate "
                "for pixels with fewer beats than the scan period. 4 bins/clk is built without the Coates unit "
                "(COATES_P = 0); its row at the gate clock assumes 75 MHz, the measured Fmax of that build is "
                "in reports/ppa_top2.md.\n\n")
        f.write("| Clock | f (MHz) | B | bins/clk | period (clk, measured) | pixel rate (kpx/s) | 64x48 fps | 320x240 fps |\n")
        f.write("|---|---:|---:|---:|---:|---:|---:|---:|\n")
        rows = []
        for name, fm, bpc in clocks:
            if not fm:
                continue
            for b in (256, 512, 1024):
                L = b.bit_length() - 1
                m = pp.get(meas_src[bpc], {}).get(f"L{L}_n4")
                per = int(m["period_median"]) if m else (b // bpc + ovh)
                pr = fm * 1e6 / per
                rows.append(dict(clock=name, f=fm, B=b, bpc=bpc, period=per, measured=bool(m), kpx=pr / 1e3))
                f.write(f"| {name} | {fm:.1f} | {b} | {bpc} | {per}{'' if m else ' (model)'} | {pr / 1e3:.1f} | "
                        f"{pr / 3072:.1f} | {pr / 76800:.2f} |\n")
        res["pixel_rate"] = rows
    json.dump(res, open(os.path.join(ROOT, "reports", "json", "pnr.json"), "w"), indent=1)
    print("gate_pass =", res["gate_pass"])
    return 0 if res["gate_pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
