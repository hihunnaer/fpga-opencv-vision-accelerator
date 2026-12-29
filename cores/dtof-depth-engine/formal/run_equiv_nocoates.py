#!/usr/bin/env python3
"""Sequential equivalence: dtof_top built with COATES_P = 0 vs the pre-Coates engine.

The reference is formal/ref_pre_coates/*.sv (the RTL at commit f03d328, before the Coates stretch).
Both are flattened at LOG2B_P = 4 (memories mapped to flip-flops), paired with `equiv_make` on
identical port names and proven with `equiv_simple -seq 5` + `equiv_induct -seq 5`;
`equiv_status -assert` fails on any unproven $equiv cell. A PASS means the COATES_P = 0 build has
the same port behaviour as the engine before the stretch, from every reset-reachable or not state
paired by the inductive matching (CTRL/SHOTS are unmapped there, PARAMS bit16 = 0). The gate netlist is
built by formal/equiv_gate.py (generate-block prefixes of stretch 3 renamed to the old instance names).

Merges key "equiv_nocoates" into reports/json/formal.json; log: reports/formal_equiv.log.
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from equiv_gate import write_gate  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
REF = ROOT / "formal" / "ref_pre_coates"
NEW = ["axil_regs", "dtof_fifo", "dtof_top", "frac_div", "hist_unit", "peak_unit", "coates_unit", "coates_ln_rom"]
OLD = ["axil_regs", "dtof_fifo", "dtof_top", "frac_div", "hist_unit", "peak_unit"]


def main():
    log = ROOT / "reports" / "formal_equiv.log"
    gate_il = ROOT / "build" / "equiv" / "gate_nocoates.il"
    rc = write_gate([ROOT / "rtl" / f"{m}.sv" for m in NEW], "-set LOG2B_P 4 -set COATES_P 0", gate_il,
                    ROOT / "build" / "equiv" / "gate_nocoates.log")
    script = "\n".join([
        "read_verilog -sv " + " ".join(str(REF / f"{m}.sv") for m in OLD),
        "chparam -set LOG2B_P 4 dtof_top",
        "prep -flatten -top dtof_top", "memory_map", "opt -fast",
        "rename dtof_top gold", "design -stash gold",
        f"read_rtlil {gate_il}", "design -stash gate",
        "design -copy-from gold -as gold gold", "design -copy-from gate -as gate gate",
        "equiv_make gold gate equiv", "hierarchy -top equiv", "async2sync",
        "equiv_simple -seq 5", "equiv_induct -seq 5", "equiv_status -assert",
    ])
    t0 = time.time()
    p = subprocess.run(["yosys", "-q", "-l", str(log), "-p", script], capture_output=True, text=True,
                       timeout=1800) if rc == 0 else subprocess.CompletedProcess([], rc)
    wall = round(time.time() - t0, 1)
    txt = log.read_text() if log.exists() else ""
    m = re.search(r"Of those cells (\d+) are proven and (\d+) are unproven", txt)
    proven, unproven = (int(m.group(1)), int(m.group(2))) if m else (0, -1)
    ok = p.returncode == 0 and unproven == 0 and proven > 0
    res = dict(task="equiv_nocoates", status="PASS" if ok else "FAIL", wall_s=wall, proven=proven,
               unproven=unproven, reference="formal/ref_pre_coates (commit f03d328)", LOG2B_P=4,
               method="yosys equiv_make + equiv_simple -seq 5 + equiv_induct -seq 5, equiv_status -assert",
               generated_unix=time.time(), required_ok=ok)
    jf = ROOT / "reports" / "json" / "formal.json"
    jf.parent.mkdir(parents=True, exist_ok=True)
    data = {}
    if jf.exists():
        try:
            data = json.loads(jf.read_text())
        except ValueError:
            data = {}
    data["equiv_nocoates"] = res
    jf.write_text(json.dumps(data, indent=1) + "\n")
    print(f"formal equiv_nocoates: {res['status']} ({wall} s), {proven} $equiv cells proven, {unproven} unproven")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
