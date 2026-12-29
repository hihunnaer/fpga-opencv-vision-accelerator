"""xc7z020 resource estimate with yowasp-yosys 0.71 synth_xilinx (no Vivado here: this is a
synthesis-only estimate, no timing). Writes reports/xc7z020_estimate.md and reports/xilinx_synth.log."""
import glob
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VARIANT = os.environ.get("NPU_VARIANT", "B")
skip = "mac_array_a" if VARIANT == "B" else "mac_array_b"
files = [f for f in sorted(glob.glob(os.path.join(ROOT, "rtl", "*.sv")))
         if "_bind" not in f and "pnr_wrapper" not in f and skip not in f]
DEF = "-DNPU_ARRAY_VARIANT=1" if VARIANT == "B" else ""
yb = os.path.join(os.path.dirname(sys.executable), "yowasp-yosys")
log = os.path.join(ROOT, "reports", "xilinx_synth.log")
cmd = [yb, "-q", "-l", log, "-p",
       f"read_verilog -sv -DSYNTHESIS {DEF} {' '.join(files)}; synth_xilinx -family xc7 -flatten -top npu_top; stat"]
r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
if r.returncode:
    print(r.stdout[-2000:], r.stderr[-2000:])
    sys.exit(1)
txt = open(log).read()
import re as _re
stat = txt[[m.start() for m in _re.finditer(r"^\s+\d+ cells$", txt, _re.M)][-1]:]
cells = {k: int(v) for v, k in re.findall(r"^\s+(\d+)\s+([A-Za-z]\w*)$", stat, re.M)}
lut = sum(v for k, v in cells.items() if re.fullmatch(r"LUT[1-6]", k))
ff = sum(v for k, v in cells.items() if re.fullmatch(r"FD[CPRSE]+", k))
dsp = cells.get("DSP48E1", 0)
b36, b18 = cells.get("RAMB36E1", 0), cells.get("RAMB18E1", 0)
lutram = sum(v for k, v in cells.items() if k.startswith("RAM") and k not in ("RAMB36E1", "RAMB18E1"))
avail = dict(LUT=53200, FF=106400, DSP48E1=220, BRAM36=140)
with open(os.path.join(ROOT, "reports", "xc7z020_estimate.md"), "w") as f:
    f.write("# xc7z020clg400-1 estimate (yowasp-yosys 0.71 `synth_xilinx -family xc7`, synthesis only, flattened), array Variant {VARIANT}\n\n")
    f.write("Not a Vivado result. Vivado implementation is scripted in scripts/vivado/impl_xc7z020.tcl (NOT RUN).\n\n")
    f.write("| resource | used | xc7z020 | % |\n|---|---|---|---|\n")
    for k, v in (("LUT", lut), ("FF", ff), ("DSP48E1", dsp), ("BRAM36 (RAMB36E1 + RAMB18E1/2)", b36 + b18 / 2)):
        a = avail[k.split()[0]]
        f.write(f"| {k} | {v} | {a} | {100 * v / a:.1f}% |\n")
    f.write(f"| LUTRAM cells | {lutram} | | |\n\nAll cells:\n\n```\n")
    for k, v in sorted(cells.items()):
        f.write(f"{k:20s} {v}\n")
    f.write("```\n")
print(dict(LUT=lut, FF=ff, DSP48E1=dsp, RAMB36=b36, RAMB18=b18))
