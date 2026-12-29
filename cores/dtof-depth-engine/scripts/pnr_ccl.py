#!/usr/bin/env python3
"""PPA of the CCL chain demo (stretch 5): yosys synth_ecp5 + nextpnr-ecp5 of rtl/ccl_pnr_wrapper.sv
(depth_threshold + ccl_blob, MAX_W = 64, MAX_H = 64, MAX_LABELS = 255) on ECP5-85F (CABGA381, speed 6)
at a 75 MHz constraint, seeds 1 and 2, and ECP5-25F (fit). -> reports/ppa_ccl.md, reports/json/ccl_ppa.json
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pnr import sh, fmax, util, yosys_cells   # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
B = os.path.join(ROOT, "build", "ccl_pnr")
LOGS = os.path.join(ROOT, "reports", "pnr_logs")
RTL = "rtl/depth_threshold.sv rtl/ccl_blob.sv rtl/depth_ccl_chain.sv rtl/ccl_pnr_wrapper.sv"


def main():
    os.makedirs(B, exist_ok=True)
    os.makedirs(LOGS, exist_ok=True)
    t0 = time.time()
    js = f"{B}/ccl_ecp5.json"
    sh(f"yosys -q -l {LOGS}/yosys_ecp5_ccl.log -p 'read_verilog -sv {RTL}; synth_ecp5 -top ccl_pnr_wrapper -json {js}'",
       f"{LOGS}/yosys_ecp5_ccl.stdout")
    cells = yosys_cells(f"{LOGS}/yosys_ecp5_ccl.log")
    runs = {}
    for name, dev, pkg, seed, gate in (("85f_s1", "85k", "CABGA381", 1, True), ("85f_s2", "85k", "CABGA381", 2, True),
                                       ("25f_s1", "25k", "CABGA256", 1, False)):
        log = f"{LOGS}/nextpnr_ecp5_ccl_{name}.log"
        rc, dt = sh(f"nextpnr-ecp5 --{dev} --package {pkg} --speed 6 --freq 75 --seed {seed} --timing-allow-fail "
                    f"--json {js} --textcfg {B}/ccl_{name}.config", log, check=False)
        u = util(log)
        runs[name] = dict(rc=rc, secs=round(dt, 1), fmax_mhz=fmax(log), util={k: v[0] for k, v in u.items()},
                          avail={k: v[1] for k, v in u.items()})
    ok = all(r["rc"] == 0 and (r["fmax_mhz"] or 0) > 0 for r in runs.values())
    e = runs["85f_s1"]
    out = dict(generated_unix=time.time(), pass_=ok, params=dict(MAX_W=64, MAX_H=64, MAX_LABELS=255),
               yosys_cells=cells, runs=runs, meets_75=all((runs[k]["fmax_mhz"] or 0) >= 75 for k in ("85f_s1", "85f_s2")),
               secs=round(time.time() - t0, 1))
    os.makedirs(os.path.join(ROOT, "reports", "json"), exist_ok=True)
    json.dump(out, open(os.path.join(ROOT, "reports", "json", "ccl_ppa.json"), "w"), indent=1)
    L = ["# PPA: CCL chain demo (depth_threshold + ccl_blob)", "",
         "Wrapper `rtl/ccl_pnr_wrapper.sv` (LFSR-driven 64 x 48 depth frames, box records folded into 2 LEDs); "
         "`depth_ccl_chain` with MAX_W = 64, MAX_H = 64, MAX_LABELS = 255 (8-bit labels, 45-bit table records). "
         "Yosys 0.33 `synth_ecp5`, nextpnr-ecp5 `--speed 6 --freq 75`. Numbers include the small LFSR wrapper.", "",
         "| run | LUT4 (TRELLIS_COMB) | FF (TRELLIS_FF) | EBR (DP16KD) | Fmax MHz | 75 MHz met |", "|---|---|---|---|---|---|"]
    for k, r in runs.items():
        u = r["util"]
        L.append(f"| ECP5-{k} | {u.get('TRELLIS_COMB')} | {u.get('TRELLIS_FF')} | {u.get('DP16KD')} | {r['fmax_mhz']} | "
                 f"{(r['fmax_mhz'] or 0) >= 75} |")
    L += ["", f"Yosys cell counts: LUT4 {cells.get('LUT4')}, FF {sum(v for c, v in cells.items() if c.startswith('TRELLIS_FF'))}, "
          f"DP16KD {cells.get('DP16KD')}, TRELLIS_DPR16X4 (LUT RAM) {cells.get('TRELLIS_DPR16X4')}, CCU2C {cells.get('CCU2C')}.",
          "", "For scale, the default engine (dtof_top, B = 1024) is in reports/ppa_ecp5.md. Throughput (rtl/ccl_blob.sv "
          "header): background / new label 4 clk, join 7 clk, union 11 clk, + 3 clk per parent hop of each find, + 2 clk "
          "per EOL; emission 3 clk per allocated label + 2. There is no path compression, so the per-pixel worst case "
          "is bounded only by the frame's label count (<= 12 + 6 (MAX_LABELS - 1) clk); the longest pixel period "
          "measured over the whole regression is in reports/bitexact_ccl.md (seed 0). At 75 MHz that is still far above "
          "the engine's pixel rate (B + 4 = 1028 clk per pixel at B = 1024).", ""]
    open(os.path.join(ROOT, "reports", "ppa_ccl.md"), "w").write("\n".join(L))
    print("\n".join(L))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
