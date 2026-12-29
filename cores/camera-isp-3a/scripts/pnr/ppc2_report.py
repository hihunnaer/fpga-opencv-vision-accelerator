"""Gate 'ppc2_timing' + reports/ppc2_ppa.md for the 2 px/clk stripe wrapper."""
import os, re, sys
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from gate import write_gate
OUT = os.path.join(ROOT, "build", "pnr2")
CELLS = ["LUT4", "TRELLIS_FF", "DP16KD", "MULT18X18D", "CCU2C", "TRELLIS_DPR16X4"]
stat = open(os.path.join(OUT, "stat.txt")).read()
res = {}
for c in CELLS:
    m = re.findall(rf"^\s+{c}\s+(\d+)", stat, re.M)
    res[c] = int(m[-1]) if m else 0
seeds = {}
for s in (1, 2, 3):
    log = open(os.path.join(OUT, f"f74_s{s}.log")).read() if os.path.exists(os.path.join(OUT, f"f74_s{s}.log")) else ""
    f = re.findall(r"Max frequency for clock '[^']+': ([0-9.]+) MHz", log)
    rc = int(open(os.path.join(OUT, f"f74_s{s}.rc")).read().strip() or 1)
    seeds[s] = dict(fmax=float(f[-1]) if f else 0.0, rc=rc)
ok = all(v["rc"] == 0 for v in seeds.values()) and res["DP16KD"] <= 208 and res["MULT18X18D"] <= 156
# both lanes must keep their AF statistics (8 x 16 DPR16X4 each): a wrapper that never reads
# AF_DATA lets synthesis remove the block and the timing result would not cover it (bug_log #33)
af_kept = res.get("TRELLIS_DPR16X4", 0) == 2 * 128
ok = ok and af_kept
fm = sorted(v["fmax"] for v in seeds.values())
lines = ["# 2 px/clk stripe wrapper (`rtl/isp2_top.sv`) - PPA", "",
         "Yosys 0.33 `synth_ecp5 -top pnr_wrapper2` + nextpnr-ecp5 0.6, LFE5U-85F-6 CABGA381. Target 74.25 MHz",
         "= 1080p60 at 2 px/clk (148.5 Mpx/s incl. CEA-861 blanking). Gate run WITHOUT `--timing-allow-fail`.", "",
         "| Resource | Used | LFE5U-85F |", "|---|---|---|"]
dev = dict(LUT4=83640, TRELLIS_FF=83640, DP16KD=208, MULT18X18D=156, CCU2C="-", TRELLIS_DPR16X4="-")
lines += [f"| {c} | {res[c]:,} | {dev[c]} |" for c in CELLS]
lines += ["", "| Seed | Fmax (MHz) | 74.25 MHz |", "|---|---|---|"]
lines += [f"| {s} | {v['fmax']:.2f} | {'met' if v['rc'] == 0 else 'NOT met'} |" for s, v in seeds.items()]
lines += ["", f"Median Fmax {fm[1]:.2f} MHz, min {fm[0]:.2f} MHz. Bitstream not generated for this wrapper "
          "(the 1 px/clk ecppack flow is in reports/ppa.md); nothing was tested on hardware."]
open(os.path.join(ROOT, "reports", "ppc2_ppa.md"), "w").write("\n".join(lines) + "\n")
write_gate("ppc2_timing", ok, dict(resources=res, seeds=seeds, median_fmax=fm[1], min_fmax=fm[0]),
           f"2 px/clk: 74.25 MHz (1080p60) {'met' if ok else 'NOT met'} on {sum(v['rc'] == 0 for v in seeds.values())}/3 "
           f"seeds; Fmax {', '.join(f'{v[chr(102)+chr(109)+chr(97)+chr(120)]:.2f}' for v in seeds.values())} MHz; "
           f"LUT4 {res['LUT4']}, DP16KD {res['DP16KD']}, MULT18X18D {res['MULT18X18D']}")
print("\n".join(lines))
sys.exit(0 if ok else 1)
