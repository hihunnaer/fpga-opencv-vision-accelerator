"""Collect synthesis / place-and-route results into reports/ppa.md and reports/pareto.csv.

bad-2 for each configuration is taken from that configuration's golden model on the
Motorcycle pair (same mask as the quality table), so the Pareto table is quality-vs-
Fmax-vs-LUT. fps is computed from the measured post-route Fmax and the exact number of
clock-enable ticks per frame (W*H + 3W + 3 + pipeline latency, frames back to back).
"""
import glob
import json
import os
import re
import statistics
import sys

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
P = os.path.join(ROOT, "reports", "pnr")


def synth_stats(D, paths, var=""):
    f = os.path.join(P, f"synth_D{D}_P{paths}{'_' + var if var else ''}.log")
    if not os.path.exists(f):
        return None
    txt = open(f).read()
    blk = txt[txt.rfind("Printing statistics"):]
    out = {}
    for cell in ["LUT4", "CCU2C", "TRELLIS_FF", "DP16KD", "MULT18X18D", "TRELLIS_DPR16X4", "PFUMX", "L6MUX21"]:
        m = re.search(r"^\s+" + cell + r"\s+(\d+)", blk, re.M)
        out[cell] = int(m.group(1)) if m else 0
    return out


def pnr_runs(tag, D, paths, var=""):
    runs = []
    for rj in sorted(glob.glob(os.path.join(P, f"{tag}_D{D}_P{paths}{'_' + var if var else ''}_s*.result.json"))):
        r = json.load(open(rj))
        log = rj.replace(".result.json", ".log")
        txt = open(log).read() if os.path.exists(log) else ""
        util = {}
        for cell in ["TRELLIS_COMB", "TRELLIS_FF", "DP16KD", "MULT18X18D", "TRELLIS_IO"]:
            m = re.findall(r"Info:\s+" + cell + r":\s+(\d+)/\s*(\d+)\s+(\d+)%", txt)
            if m:
                util[cell] = dict(used=int(m[-1][0]), avail=int(m[-1][1]), pct=int(m[-1][2]))
        r["util"] = util
        crit = re.findall(r"Info: Critical path report for clock.*?\n(.*?)\nInfo: \d+\.\d+ ns logic, \d+\.\d+ ns routing", txt, re.S)
        clk_part = txt[txt.rfind("Critical path report for clock"):]
        lr = re.findall(r"Info: (\d+\.\d+) ns logic, (\d+\.\d+) ns routing", clk_part)
        lr = lr[:1]
        if lr:
            r["crit_logic_ns"], r["crit_routing_ns"] = float(lr[-1][0]), float(lr[-1][1])
        if crit:
            lines = [ln for ln in crit[-1].splitlines() if "Net " in ln or "Source" in ln or "Sink" in ln]
            r["crit_path_excerpt"] = lines[:4] + (["..."] if len(lines) > 8 else []) + lines[-4:]
        final = re.findall(r"Max frequency for clock[^\n]*\((PASS|FAIL) at ([0-9.]+) MHz\)", txt)
        r["log_final_verdict"] = final[-1][0] if final else None
        r["timing_met_20mhz"] = (r["rc"] == 0) if r["mode"] == "gate" else (r["fmax_mhz"] >= 20.0)
        if tag == "gate":   # a gate run must be what it claims: 20 MHz, no --timing-allow-fail, PASS in the log
            gf = float(r["freq"])
            r["gate_valid"] = (r["mode"] == "gate" and gf == GATE_MHZ.get(var, 20.0) and r["rc"] == 0
                               and bool(final) and final[-1] == ("PASS", f"{gf:.2f}")
                               and "--timing-allow-fail" not in txt.split("\n", 1)[0])
        runs.append(r)
    return runs


II2 = float(os.environ.get("II2_GATE_MHZ", "50"))
GATE_MHZ = {"": 20.0, "ii2": II2, "rect": 20.0}
TARGET_MHZ = {"rectii2": II2}      # report runs with a target: the number of seeds that reach it is printed
RECT_VARS = ("rect", "rectii2", "rectonly")


def rect_period(W, H):
    """Clocks per frame of the rectifier (measured on Motorcycle, evaluation camera): the reader lags the
    writer by Dn + 1 rows, a row start costs two bubbles, and the next frame starts when it is done."""
    m = json.load(open(os.path.join(ROOT, "reports", "sim", "rect_motorcycle.json")))
    x3 = [r for r in m["runs"] if "frame_period_clocks" in r][0]
    return round(x3["frame_period_clocks"]) if (W, H) == (741, 500) else None


def golden_bad2(D, paths, R=2):
    from golden.sgm_ref import sgm, load_motorcycle
    gl, gr, gt, _, _ = load_motorcycle()
    d = sgm(gl, gr, D=D, P1=4, P2=24, paths=paths, census_radius=R).astype(np.float64)
    H, W = gl.shape
    X = np.arange(W)[None, :].repeat(H, 0)
    mask = np.isfinite(gt) & (X >= 64)
    bad = (np.abs(d - gt) > 2) | (d == 255)
    return round(100 * bad[mask].mean(), 2)


def rect_bad2(var):
    if var == "rectonly":
        return None
    q = json.load(open(os.path.join(ROOT, "reports", "rectify_quality.json")))
    return q["bad2"]["rtl_rectified"]["main"]


def wta_lat(D):
    db = int(np.log2(D))
    return (db + 1) // 2


def ticks_per_frame(W, H, D, R=2):
    # census R rows + median 1 row of drain, 10 fixed stages + WTA (measured CYCLES: 191 for 16x8 at D=16, R=2)
    return W * H + (R + 1) * W + (R + 1) + 10 + wta_lat(D)


def xilinx():
    f = os.path.join(P, "synth_xc7_D64_P4.log")
    if not os.path.exists(f):
        return None
    txt = open(f).read()
    blk = txt[txt.rfind("Printing statistics"):]
    out = {}
    for cell in ["LUT1", "LUT2", "LUT3", "LUT4", "LUT5", "LUT6", "CARRY4", "FDRE", "FDSE", "RAMB36E1", "RAMB18E1",
                 "MUXF7", "MUXF8", "DSP48E1", "RAM64M", "RAM32M"]:
        m = re.search(r"^\s+" + cell + r"\s+(\d+)\s*$", blk, re.M) or re.search(r"^\s+(\d+)\s+" + cell + r"\s*$", blk, re.M)
        out[cell] = int(m.group(1)) if m else 0
    out["LUT_total"] = sum(out[k] for k in ["LUT1", "LUT2", "LUT3", "LUT4", "LUT5", "LUT6"])
    out["FF_total"] = out["FDRE"] + out["FDSE"]
    return out


def main():
    # (tag, D, paths, variant, initiation interval, bad-2 note)
    configs = [("gate", 64, 4, "", 1), ("report", 64, 3, "", 1), ("report", 32, 4, "", 1),
               ("gate", 64, 4, "ii2", 2), ("report", 64, 4, "lrusp", 1), ("report", 64, 4, "c7", 1),
               ("report", 128, 3, "", 1), ("gate", 64, 4, "rect", 1), ("report", 64, 4, "rectii2", 2),
               ("report", 64, 4, "rectonly", 1)]
    rows = []
    allres = {}
    for tag, D, paths, var, ii in configs:
        s = synth_stats(D, paths, var)
        runs = pnr_runs(tag, D, paths, var)
        if var and not runs:
            continue
        fm = [r["fmax_mhz"] for r in runs if r["fmax_mhz"] > 0]
        R = 3 if var == "c7" else 2
        if (var or D == 128) and not runs:
            continue
        b2 = rect_bad2(var) if var in RECT_VARS else golden_bad2(D, paths, R)  # II=2 and LRU/SUBPIX leave the integer disparity unchanged
        row = dict(config=f"D{D}_P{paths}" + (f"_{var}" if var else ""), D=D, paths=paths, variant=var, ii=ii,
                   lut4=s["LUT4"] if s else None,
                   ccu2c=s["CCU2C"] if s else None, ff=s["TRELLIS_FF"] if s else None,
                   dp16kd=s["DP16KD"] if s else None, mult=s["MULT18X18D"] if s else None,
                   seeds=len(runs), fmax_max=max(fm) if fm else None,
                   fmax_median=round(statistics.median(fm), 2) if fm else None,
                   gate_all_seeds_met=all(r.get("gate_valid") for r in runs) if (runs and tag == "gate") else None,
                   bad2=b2)
        if fm:
            f = row["fmax_median"] * 1e6 / ii       # pixel rate
            row["mpix_s"] = round(f / 1e6, 2)
            row["fps_741x500"] = round(f / ticks_per_frame(741, 500, D, R), 1)
            row["fps_640x480"] = round(f / ticks_per_frame(640, 480, D, R), 1)
            if var in RECT_VARS:        # the front end sets the frame period (its drain is longer)
                row["fps_741x500"] = round(f / rect_period(741, 500), 1) if ii == 1 else None
                row["fps_640x480"] = None
            row["fps_741x500_at_20MHz"] = round(20e6 / ticks_per_frame(741, 500, D, R), 1)
        rows.append(row)
        allres[row["config"]] = dict(row=row, synth=s, runs=runs)
    xil = xilinx()
    bit = os.path.join(ROOT, "build", "pnr", "sgm_D64_P4.bit")
    bitinfo = dict(exists=os.path.exists(bit), bytes=os.path.getsize(bit) if os.path.exists(bit) else 0)
    bit2 = os.path.join(ROOT, "build", "pnr", "stereo_D64_P4.bit")
    bitinfo2 = dict(exists=os.path.exists(bit2), bytes=os.path.getsize(bit2) if os.path.exists(bit2) else 0)
    hashes = {r.get("rtl_sha256") for v in allres.values() for r in v["runs"]}
    rtl_hash = hashes.pop() if len(hashes) == 1 else None
    with open(os.path.join(ROOT, "reports", "pareto.csv"), "w") as f:
        f.write("config,D,paths,lut4,ff,dp16kd,fmax_mhz,bad2,ii,mpix_s\n")
        for r in rows:
            if r["variant"] in RECT_VARS:       # different input (raw pair): not on the same Pareto chart
                continue
            f.write(f"{r['config']},{r['D']},{r['paths']},{r['lut4']},{r['ff']},{r['dp16kd']},{r['fmax_median']},"
                    f"{r['bad2']},{r['ii']},{r.get('mpix_s')}\n")
    json.dump(dict(rows=rows, details=allres, xilinx_xc7z020_estimate=xil, bitstream=bitinfo, bitstream_rect=bitinfo2,
                   rtl_sha256_all_runs=rtl_hash),
              open(os.path.join(ROOT, "reports", "ppa.json"), "w"), indent=1)
    L = ["# PPA (Lattice ECP5 LFE5U-85F-6, CABGA381; Yosys 0.33 synth_ecp5, nextpnr-ecp5 0.6)", ""]
    L.append("Gate: D=64, PATHS=4 at `--freq 20` **without** `--timing-allow-fail` on 3 seeds (nextpnr exits 1 on a miss). "
             "Other configurations: report runs with `--timing-allow-fail` (one seed, rectii2 three); Fmax = last `Max frequency for clock` line. "
             "bad-2 = Motorcycle, finite GT & x >= 64, invalid counted bad, from that configuration's golden model.")
    L.append("")
    L.append("| config | II | LUT4 | CCU2C | FF | DP16KD | MULT18 | seeds | Fmax median (MHz) | Fmax max (MHz) | gate | Mpixel/s | bad-2 % | fps 741x500 | fps 640x480 |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        gate = {True: f"met on all seeds @ {GATE_MHZ.get(r['variant'], 20):.0f} MHz", False: "MISSED", None: "n/a (report run)"}[r["gate_all_seeds_met"]]
        if r["variant"] in TARGET_MHZ:
            t = TARGET_MHZ[r["variant"]]
            n = sum(x["fmax_mhz"] >= t for x in allres[r["config"]]["runs"])
            gate = f"not a gate: {n}/{r['seeds']} seeds reach {t:.0f} MHz"
        L.append(f"| {r['config']} | {r['ii']} | {r['lut4']} | {r['ccu2c']} | {r['ff']} | {r['dp16kd']} | {r['mult']} | {r['seeds']} | "
                 f"{r['fmax_median']} | {r['fmax_max']} | {gate} | {r.get('mpix_s')} | {r['bad2']} | {r.get('fps_741x500')} | {r.get('fps_640x480')} |")
    L.append("")
    L.append("Per-seed results:")
    L.append("")
    L.append("| config | seed | mode | rc | Fmax (MHz) | TRELLIS_COMB (of 83,640) | DP16KD | critical path logic / routing (ns) |")
    L.append("|---|---|---|---|---|---|---|---|")
    for k, v in allres.items():
        for r in v["runs"]:
            u = r.get("util", {})
            L.append(f"| {k} | {r['seed']} | {r['mode']} | {r['rc']} | {r['fmax_mhz']} | "
                     f"{u.get('TRELLIS_COMB', {}).get('used')} ({u.get('TRELLIS_COMB', {}).get('pct')}%) | "
                     f"{u.get('DP16KD', {}).get('used')} | {r.get('crit_logic_ns')} / {r.get('crit_routing_ns')} |")
    L.append("")
    L.append("fps = median Fmax / (W*H + 3W + 3 + latency) ticks per frame (frames back to back, end-of-frame drain "
             "with TREADY low). rect rows: measured rectifier frame period on Motorcycle (drain of Dn + 1 = 16 rows plus 2 clocks per row), bad-2 of "
             "the raw -> rectified -> disparity result (reports/rectify_quality.md). VGA60 needs 640x480x60 = 18.4 Mpixel/s plus drain.")
    L.append("")
    g = allres.get("D64_P4", {}).get("runs", [])
    if g and g[0].get("crit_path_excerpt"):
        L.append("Critical path excerpt (D64_P4, seed %d):" % g[0]["seed"])
        L.append("```")
        L += g[0]["crit_path_excerpt"]
        L.append("```")
    L.append("")
    L.append(f"Bitstream: `build/pnr/sgm_D64_P4.bit` ({bitinfo['bytes']} bytes, ecppack --compress; not redistributed).")
    L.append(f"v2.0 bitstream (rectification + SGM): `build/pnr/stereo_D64_P4.bit` ({bitinfo2['bytes']} bytes).")
    notes = sorted({r.get("rtl_hash_note") for v in allres.values() for r in v["runs"] if r.get("rtl_hash_note")})
    L.append("")
    L.append(f"RTL sha256 of every P&R result: `{rtl_hash}`.")
    for n in notes:
        L.append(f"Note: {n}.")
    if xil:
        L.append("")
        L.append("## Xilinx xc7 estimate (yowasp-yosys synth_xilinx, synthesis only, NOT Vivado)")
        L.append("")
        L.append("| LUT (1-6) | LUT6 | CARRY4 | FF | RAMB36E1 | RAMB18E1 | DSP48E1 |")
        L.append("|---|---|---|---|---|---|---|")
        L.append(f"| {xil['LUT_total']} | {xil['LUT6']} | {xil['CARRY4']} | {xil['FF_total']} | {xil['RAMB36E1']} | {xil['RAMB18E1']} | {xil['DSP48E1']} |")
        L.append("")
        L.append("xc7z020 has 53,200 LUTs, 106,400 FFs, 140 RAMB36. Vivado numbers: scripts/vivado/impl_xc7z020.tcl (NOT RUN).")
    open(os.path.join(ROOT, "reports", "ppa.md"), "w").write("\n".join(L) + "\n")
    print("\n".join(L))
    from scripts.rtl_hash import rtl_sha256
    ii2 = [r for r in rows if r["variant"] == "ii2"]
    if ii2:
        L.insert(5, f"II=2 gate: {GATE_MHZ['ii2']:.0f} MHz on 3 seeds without --timing-allow-fail; pixel rate = Fmax / 2. "
                    "LRU/SUBPIX row: LR check + uniqueness + Q4 sub-pixel enabled (one report seed).")
    ok = (bool(rows[0]["gate_all_seeds_met"]) and rows[0]["seeds"] == 3 and rows[0]["mult"] == 0
          and rows[0]["dp16kd"] <= 80 and rtl_hash == rtl_sha256())
    if rtl_hash != rtl_sha256():
        print("P&R results do not match the current RTL hash: re-run make ppa")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
