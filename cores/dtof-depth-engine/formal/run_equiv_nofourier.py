#!/usr/bin/env python3
"""Sequential equivalence: dtof_top built with FOURIER_P = 0 (the default) vs the engine before the
Fourier stretch (stretch 2).

The reference is formal/ref_pre_fourier/*.sv (the RTL at commit 3a45055 = v1.1, Coates stretch, before
stretch 2). Two configurations, each flattened with memories mapped to flip-flops, paired with
`equiv_make` on identical port names and proven with `equiv_simple -seq 5` + `equiv_induct -seq 5`;
`equiv_status -assert` fails on any unproven $equiv cell:
  * LOG2B_P = 4, COATES_P = 1 (the default build's optional-unit setting)
  * LOG2B_P = 4, COATES_P = 0 (reference also at COATES_P = 0)
A PASS means the FOURIER_P = 0 build has the same port behaviour as v1.1 in that configuration
(CTRL.bit1 not implemented, PARAMS.bit17 = 0, the first-beat gate and the depth-stream merge
constant-folded away). Limitation: only LOG2B_P = 4. At LOG2B_P = 10 the two 1024 x 16 histogram banks
become 32,768 flip-flops per design for memory_map; that run is not attempted. The FOURIER_P = 0 RTL
differs from v1.1 only in code that does not depend on LOG2B_P (dtof_top gate/merge, axil_regs CTRL /
PARAMS), and the LOG2B_P = 10 default build is simulated bit-exact by the main regression (A2 / F2).
The gate netlist is built by formal/equiv_gate.py (generate-block prefixes of stretch 3 renamed to the old
instance names).
A negative control (FOURIER_P = 1 against the same reference, which must FAIL) costs ~18 min (the nine
1024-entry ROMs mapped to logic) and is run only with EQUIV_NEGATIVE=1; otherwise the json reports it
as not run.

Merges key "equiv_nofourier" into reports/json/formal.json; log: reports/formal_equiv_fourier.log.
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
REF = ROOT / "formal" / "ref_pre_fourier"
NEW = ["axil_regs", "dtof_fifo", "dtof_top", "frac_div", "hist_unit", "peak_unit", "coates_unit", "coates_ln_rom",
       "fourier_unit", "fourier_rom", "fourier_drom"]
OLD = ["axil_regs", "dtof_fifo", "dtof_top", "frac_div", "hist_unit", "peak_unit", "coates_unit", "coates_ln_rom"]


def run(fourier_p, coates_p, log2b, log):
    gate_il = ROOT / "build" / "equiv" / f"gate_f{fourier_p}_c{coates_p}_l{log2b}.il"
    rc = write_gate([ROOT / "rtl" / f"{m}.sv" for m in NEW],
                    f"-set LOG2B_P {log2b} -set COATES_P {coates_p} -set FOURIER_P {fourier_p}", gate_il,
                    gate_il.with_suffix(".log"))
    if rc:
        return rc, 0, -1, 0.0
    script = "\n".join([
        "read_verilog -sv " + " ".join(str(REF / f"{m}.sv") for m in OLD),
        f"chparam -set LOG2B_P {log2b} -set COATES_P {coates_p} dtof_top",
        "prep -flatten -top dtof_top", "memory_map", "opt -fast",
        "rename dtof_top gold", "design -stash gold",
        f"read_rtlil {gate_il}", "design -stash gate",
        "design -copy-from gold -as gold gold", "design -copy-from gate -as gate gate",
        "equiv_make gold gate equiv", "hierarchy -top equiv", "async2sync",
        "equiv_simple -seq 5", "equiv_induct -seq 5", "equiv_status -assert",
    ])
    t0 = time.time()
    p = subprocess.run(["yosys", "-q", "-l", str(log), "-p", script], capture_output=True, text=True, timeout=3600)
    wall = round(time.time() - t0, 1)
    txt = log.read_text() if log.exists() else ""
    m = re.search(r"Of those cells (\d+) are proven and (\d+) are unproven", txt)
    proven, unproven = (int(m.group(1)), int(m.group(2))) if m else (0, -1)
    return p.returncode, proven, unproven, wall


CONFIGS = [dict(LOG2B_P=4, COATES_P=1), dict(LOG2B_P=4, COATES_P=0)]


def main():
    cfgs = []
    for i, c in enumerate(CONFIGS):
        log = ROOT / "reports" / ("formal_equiv_fourier.log" if i == 0 else f"formal_equiv_fourier_c{c['COATES_P']}.log")
        rc, proven, unproven, wall = run(0, c["COATES_P"], c["LOG2B_P"], log)
        ok = rc == 0 and unproven == 0 and proven > 0
        cfgs.append(dict(c, FOURIER_P=0, status="PASS" if ok else "FAIL", proven=proven, unproven=unproven,
                         wall_s=wall, log=str(log.relative_to(ROOT))))
        print(f"formal equiv_nofourier LOG2B_P={c['LOG2B_P']} COATES_P={c['COATES_P']}: "
              f"{'PASS' if ok else 'FAIL'} ({wall} s), {proven} proven, {unproven} unproven")
    neg = "not run (set EQUIV_NEGATIVE=1)"
    neg_ok = True
    if os.environ.get("EQUIV_NEGATIVE") == "1":
        nlog = ROOT / "build" / "formal_equiv_fourier_neg.log"
        nlog.parent.mkdir(parents=True, exist_ok=True)
        nrc, nproven, nunproven, nwall = run(1, 1, 4, nlog)
        neg_ok = nrc != 0 and nunproven > 0
        neg = dict(FOURIER_P=1, COATES_P=1, LOG2B_P=4, rc=nrc, proven=nproven, unproven=nunproven, wall_s=nwall,
                   fails_as_expected=neg_ok)
    ok = all(c["status"] == "PASS" for c in cfgs) and neg_ok
    res = dict(task="equiv_nofourier", status="PASS" if ok else "FAIL", configs=cfgs,
               proven=sum(c["proven"] for c in cfgs), unproven=sum(max(c["unproven"], 0) for c in cfgs)
               + sum(1 for c in cfgs if c["unproven"] < 0),
               reference="formal/ref_pre_fourier (commit 3a45055, v1.1)",
               limitation="LOG2B_P = 4 only (LOG2B_P = 10 not attempted: 2 x 1024 x 16 banks as flip-flops)",
               method="yosys equiv_make + equiv_simple -seq 5 + equiv_induct -seq 5, equiv_status -assert",
               negative_control=neg, generated_unix=time.time(), required_ok=ok)
    jf = ROOT / "reports" / "json" / "formal.json"
    jf.parent.mkdir(parents=True, exist_ok=True)
    data = {}
    if jf.exists():
        try:
            data = json.loads(jf.read_text())
        except ValueError:
            data = {}
    data["equiv_nofourier"] = res
    jf.write_text(json.dumps(data, indent=1) + "\n")
    print(f"formal equiv_nofourier: {res['status']}; negative control: {neg}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
