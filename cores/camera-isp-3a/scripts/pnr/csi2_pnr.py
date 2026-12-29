#!/usr/bin/env python3
"""G6: ECP5 place & route of the CSI-2 receiver + ISP (v2.0), two clocks.

  A  pnr_csi2 (dual clock): byte_clk >= 100 MHz (1:8 gearing = 800 Mbps per lane) and ISP clk
     >= 74.25 MHz, seeds 1..3, NO --timing-allow-fail  -> gate
  B  pnr_csi2 SYNC=1 (byte_clk == clk, single clock): informational
  C  pnr_csi2 PHY=1: ECP5 D-PHY front end (ECLKSYNCB / CLKDIVF / IDDRX2F, 1:4) feeding the
     receiver at SCLK; informational: supported lane rate = 4 x Fmax(SCLK)  (NOT tested on hardware)
  receiver alone (csi2_rx, synth_ecp5): resources
Writes reports/gates/csi2_pnr.json and reports/csi2_ppa.md.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from gate import write_gate  # noqa: E402

OUT = os.path.join(ROOT, "build", "pnr_csi2")
SRC = sorted(os.path.join(ROOT, "rtl", f) for f in os.listdir(os.path.join(ROOT, "rtl")) if f.endswith(".sv"))
PHY_SRC = [os.path.join(ROOT, "rtl", "board", "dphy_rx_ecp5.sv")]
BYTE_MIN, ISP_MIN = 100.0, 74.25


def synth(tag, top, params="", extra=()):
    js = os.path.join(OUT, f"{tag}.json")
    script = (f"read_verilog -sv -I{ROOT}/rtl {' '.join(SRC + list(extra))}; "
              + (f"chparam {params} {top}; " if params else "")
              + f"synth_ecp5 -top {top} -json {js}; tee -q -o {OUT}/{tag}_stat.json stat -json")
    subprocess.run(["nice", "-n", "10", "yosys", "-q", "-l", os.path.join(OUT, f"{tag}_synth.log"), "-p", script],
                   check=True, stdout=subprocess.DEVNULL)
    return js


def cells(tag):
    st = json.load(open(os.path.join(OUT, f"{tag}_stat.json")))
    m = st["modules"]
    top = max(m.values(), key=lambda v: v.get("num_cells", 0))
    return top.get("num_cells_by_type", {})


def pnr(tag, js, lpf, seed, allow_fail):
    """-> dict(rc, fmax, note); note = nextpnr's abort / error text if it did not finish"""
    log = os.path.join(OUT, f"{tag}_s{seed}.log")
    args = ["nice", "-n", "10", "nextpnr-ecp5", "--85k", "--package", "CABGA381", "--speed", "6", "--json", js,
            "--lpf", lpf, "--lpf-allow-unconstrained", "--seed", str(seed), "--log", log, "-q"]
    if allow_fail:
        args.append("--timing-allow-fail")
    p = subprocess.run(args, capture_output=True, text=True)
    txt = open(log).read() if os.path.exists(log) else ""
    note = ""
    if p.returncode != 0:
        err = [l for l in (p.stderr + txt).splitlines() if "ERROR" in l or "what()" in l or "terminate" in l]
        note = " | ".join(err[-2:])
    fm = {}
    for name, f in re.findall(r"Max frequency for clock\s+'([^']+)': ([0-9.]+) MHz", txt):
        fm[name] = float(f)                      # the last report (final routing) wins
    return dict(rc=p.returncode, fmax=fm, note=note)


def clk_of(fm, key):
    v = [f for n, f in fm.items() if key in n]
    return v[0] if v else None


def main():
    os.makedirs(OUT, exist_ok=True)
    lpf_a = os.path.join(ROOT, "scripts", "pnr", "csi2_pnr.lpf")
    lpf_b = os.path.join(OUT, "single.lpf")
    open(lpf_b, "w").write('FREQUENCY PORT "clk" 74.25 MHZ;\n')
    lpf_c = os.path.join(ROOT, "scripts", "pnr", "csi2_phy.lpf")
    with ThreadPoolExecutor(3) as ex:
        fa = ex.submit(synth, "dual", "pnr_csi2")
        fb = ex.submit(synth, "single", "pnr_csi2", "-set SYNC 1")
        fc = ex.submit(synth, "phy", "pnr_csi2", "-set PHY 1", PHY_SRC)
        js_a, js_b, js_c = fa.result(), fb.result(), fc.result()
    synth("rx_only", "csi2_rx")
    with ThreadPoolExecutor(3) as ex:
        runs_a = list(ex.map(lambda s: pnr("dual", js_a, lpf_a, s, False), (1, 2, 3)))
    with ThreadPoolExecutor(2) as ex:
        rb = ex.submit(pnr, "single", js_b, lpf_b, 1, True)
        rc_ = ex.submit(pnr, "phy", js_c, lpf_c, 1, True)
        run_b, run_c = rb.result(), rc_.result()
    rows = []
    for s, r in zip((1, 2, 3), runs_a):
        rows.append(dict(seed=s, rc=r["rc"], byte_clk=clk_of(r["fmax"], "byte_clk"), isp_clk=clk_of(r["fmax"], "$clk")))
    ok = all(r["rc"] == 0 and r["byte_clk"] and r["byte_clk"] >= BYTE_MIN and r["isp_clk"] >= ISP_MIN for r in rows)
    byte_min = min(r["byte_clk"] or 0 for r in rows)
    isp_min = min(r["isp_clk"] or 0 for r in rows)
    single = clk_of(run_b["fmax"], "$clk")
    sclk_f = None
    for n, f in run_c["fmax"].items():
        if "byte_clk" not in n and "$clk$" not in n:
            sclk_f = f
    res = dict(dual=cells("dual"), single=cells("single"), phy=cells("phy"), rx_only=cells("rx_only"))
    # supported modes (1:8 gearing at the measured byte clock; RAW10 / RAW12, ISP at 74.25 MHz)
    lane_mbps = 8 * byte_min

    def mode(w, h, fps, bits, lanes):
        need_mbps_lane = w * h * fps * bits * 1.15 / lanes / 1e6          # ~15 % blanking
        isp_ok = w * h * fps * 1.15 <= ISP_MIN * 1e6
        return dict(mode=f"{w}x{h}@{fps} RAW{bits}, {lanes} lane(s)", lane_mbps_needed=round(need_mbps_lane),
                    link_ok=need_mbps_lane <= lane_mbps, isp_1ppc_ok=isp_ok)
    modes = [mode(1920, 1080, 30, 10, 2), mode(1920, 1080, 30, 12, 2), mode(1920, 1080, 30, 10, 1),
             mode(1280, 720, 60, 10, 2), mode(640, 480, 60, 10, 1), mode(1920, 1080, 60, 10, 4)]
    met = dict(seeds=rows, byte_clk_min=byte_min, isp_clk_min=isp_min, byte_clk_target=BYTE_MIN,
               isp_clk_target=ISP_MIN, lane_rate_mbps_1to8=round(lane_mbps), single_clock_fmax=single,
               phy_build=dict(rc=run_c["rc"], fmax=run_c["fmax"], sclk_fmax=sclk_f, note=run_c["note"],
                              synthesized_cells={k: v for k, v in res["phy"].items()
                                                 if k in ("IDDRX2F", "CLKDIVF", "ECLKSYNCB")},
                              lane_rate_mbps_1to4=round(4 * sclk_f) if sclk_f else None),
               resources=res, modes=modes)
    write_gate("csi2_pnr", ok, met,
               f"ECP5 LFE5U-85F-6, two clocks, no --timing-allow-fail: byte_clk {', '.join(f'{r['byte_clk']:.2f}' for r in rows)}"
               f" MHz (>= {BYTE_MIN:.0f}: 1:8 gearing = {lane_mbps:.0f} Mbps/lane), ISP clk "
               f"{', '.join(f'{r['isp_clk']:.2f}' for r in rows)} MHz (>= {ISP_MIN}); single-clock build {single} MHz; "
               + (f"ECP5 IDDRX2F PHY build SCLK {sclk_f} MHz (1:4 -> {round(4 * sclk_f)} Mbps/lane, not tested on hardware)"
                if sclk_f else f"ECP5 IDDRX2F PHY build: synthesized, nextpnr-ecp5 0.6 P&R did not complete "
                               f"({run_c['note'] or 'rc=' + str(run_c['rc'])})"))
    md = ["# CSI-2 receiver: PPA (ECP5, open tools)", "",
          "Yosys 0.33 `synth_ecp5` + nextpnr-ecp5 0.6, LFE5U-85F-6 CABGA381, `rtl/pnr_csi2.sv` (LFSR stimulus, two clocks).", "",
          "| seed | byte_clk Fmax (MHz) | ISP clk Fmax (MHz) | no `--timing-allow-fail` |", "|---|---|---|---|"]
    for r in rows:
        md.append(f"| {r['seed']} | {r['byte_clk']:.2f} | {r['isp_clk']:.2f} | {'PASS' if r['rc'] == 0 else 'FAIL'} |")
    md += ["", f"Single-clock build (byte_clk = ISP clk): {single} MHz.",
           (f"ECP5 D-PHY build (ECLKSYNCB / CLKDIVF / IDDRX2F 1:4, receiver at SCLK with a word strobe): "
            f"SCLK {sclk_f} MHz -> {round(4 * sclk_f)} Mbps per lane. **Not tested on hardware.**" if sclk_f else
            f"ECP5 D-PHY build (ECLKSYNCB / CLKDIVF / IDDRX2F 1:4, `rtl/board/dphy_rx_ecp5.sv`): synthesizes "
            f"({res['phy'].get('IDDRX2F', 0)} IDDRX2F, {res['phy'].get('CLKDIVF', 0)} CLKDIVF, "
            f"{res['phy'].get('ECLKSYNCB', 0)} ECLKSYNCB), but nextpnr-ecp5 0.6 aborts while packing it "
            f"(`{run_c['note'] or 'rc=' + str(run_c['rc'])}`); **no PHY timing result, not tested on hardware**."), "",
           "| resources | LUT4 | FF | DP16KD | DPR16X4 | MULT18X18D |", "|---|---|---|---|---|---|"]
    for k in ("rx_only", "dual"):
        c = res[k]
        md.append(f"| {'csi2_rx alone' if k == 'rx_only' else 'csi2_rx + ISP (pnr_csi2)'} | {c.get('LUT4', 0)} | "
                  f"{c.get('TRELLIS_FF', 0)} | {c.get('DP16KD', 0)} | {c.get('TRELLIS_DPR16X4', 0)} | {c.get('MULT18X18D', 0)} |")
    md += ["", "| mode | Mbps per lane needed (~15 % blanking) | link (1:8, measured byte clock) | ISP 1 px/clk at 74.25 MHz |",
           "|---|---|---|---|"]
    for m in modes:
        md.append(f"| {m['mode']} | {m['lane_mbps_needed']} | {'yes' if m['link_ok'] else 'no'} | "
                  f"{'yes' if m['isp_1ppc_ok'] else 'no (needs the 2 px/clk core)'} |")
    with open(os.path.join(ROOT, "reports", "csi2_ppa.md"), "w") as f:
        f.write("\n".join(md) + "\n")
    print("\n".join(md))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
