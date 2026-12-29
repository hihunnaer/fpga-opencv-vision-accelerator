#!/usr/bin/env python3
"""Yosys synthesis check of rtl/hist_unit.sv (iCE40 + ECP5) -> reports/hist_synth.md (+ json)."""
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
RTL = ROOT / "rtl" / "hist_unit.sv"
OUT = ROOT / "build" / "hist_synth"

RUNS = [
    ("ice40", 10, 64, "synth_ice40 -dsp -top hist_unit"),
    ("ice40", 6, 64, "synth_ice40 -dsp -top hist_unit"),
    ("ecp5", 10, 64, "synth_ecp5 -top hist_unit"),
    ("ecp5", 6, 64, "synth_ecp5 -top hist_unit"),
]
KEYS = ["SB_RAM40_4K", "SB_LUT4", "SB_CARRY", "SB_DFF", "DP16KD", "LUT4", "CCU2C", "TRELLIS_FF",
        "PFUMX", "L6MUX21", "MULT18X18D", "SB_MAC16", "TRELLIS_DPR16X4"]


def run(fam, lg, cfg, cmd):
    OUT.mkdir(parents=True, exist_ok=True)
    log = OUT / f"{fam}_L{lg}.log"
    script = (f"read_verilog -sv {RTL}; chparam -set LOG2B_P {lg} -set CFG_W {cfg} hist_unit; "
              f"{cmd}; stat")
    r = subprocess.run(["yosys", "-l", str(log), "-q", "-p", script], capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-2000:], r.stderr[-2000:])
        sys.exit(1)
    txt = log.read_text()
    stat = txt[txt.rfind("=== hist_unit ==="):]
    cells = {}
    for k, v in re.findall(r"^\s+(\w+)\s+(\d+)\s*$", stat, re.M):
        cells[k] = int(v)
    ffs = sum(v for k, v in cells.items() if k.startswith("SB_DFF") or k == "TRELLIS_FF")
    warn = [ln for ln in txt.splitlines() if "Warning" in ln and "Replacing memory" not in ln
            and "network is combinational" not in ln]   # benign ABC note
    return dict(family=fam, LOG2B_P=lg, CFG_W=cfg, cells=cells, ffs=ffs, warnings=warn)


def main():
    res = [run(*r) for r in RUNS]
    ok = True
    lines = ["# hist_unit synthesis (Yosys 0.33)", "",
             "Commands: `yosys -p \"read_verilog -sv rtl/hist_unit.sv; chparam ...; synth_ice40 -dsp "
             "-top hist_unit\"` and `synth_ecp5 -top hist_unit` (CNT_W=16, CFG_W=64).", "",
             "| family | LOG2B_P | block RAM | LUT4 | carry | FF | DSP/MULT | warnings |",
             "|---|---|---|---|---|---|---|---|"]
    for r in res:
        c = r["cells"]
        if r["family"] == "ice40":
            bram = f"{c.get('SB_RAM40_4K', 0)} SB_RAM40_4K"
            lut, carry = c.get("SB_LUT4", 0), c.get("SB_CARRY", 0)
            dsp = c.get("SB_MAC16", 0)
            exp_bram = 2 * max(1, ((1 << r["LOG2B_P"]) * 16) // 4096)
            if c.get("SB_RAM40_4K", 0) != exp_bram:
                ok = False
        else:
            bram = f"{c.get('DP16KD', 0)} DP16KD"
            if c.get("TRELLIS_DPR16X4"):
                bram += f" ({c['TRELLIS_DPR16X4']} TRELLIS_DPR16X4 LUT-RAM)"
            lut, carry = c.get("LUT4", 0), c.get("CCU2C", 0)
            dsp = c.get("MULT18X18D", 0)
            if r["LOG2B_P"] >= 9 and c.get("DP16KD", 0) != 2:
                ok = False
        if dsp or r["warnings"]:
            ok = False
        lines.append(f"| {r['family']} | {r['LOG2B_P']} | {bram} | {lut} | {carry} | {r['ffs']} | "
                     f"{dsp} | {len(r['warnings'])} |")
    lines += ["", "Expected: 2 banks x B_P x 16 bit, each one simple-dual-port RAM "
              "(LOG2B_P=10: 2 x 4 SB_RAM40_4K = 8, 2 DP16KD); no DSP/multiplier.",
              "At LOG2B_P=6 (64 x 16) Yosys' ECP5 mapper picks distributed LUT-RAM (TRELLIS_DPR16X4) "
              "for the small banks, which is its cost choice (still 1R+1W per bank).",
              "FF count includes the 2 x 64-bit CFG sideband registers (hold + scan copy).", "",
              f"Result: {'PASS' if ok else 'FAIL'}"]
    (ROOT / "reports").mkdir(exist_ok=True)
    (ROOT / "reports" / "hist_synth.md").write_text("\n".join(lines) + "\n")
    (ROOT / "reports" / "json").mkdir(exist_ok=True)
    (ROOT / "reports" / "json" / "hist_synth.json").write_text(json.dumps(
        dict(pass_=ok, runs=res), indent=1) + "\n")
    print("\n".join(lines))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
