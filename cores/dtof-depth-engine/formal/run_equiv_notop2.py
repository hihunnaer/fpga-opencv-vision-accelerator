#!/usr/bin/env python3
"""Sequential equivalence: dtof_top built with BPC_P = 1, TOP2_P = 0 (the default) vs the engine before
stretch 3 (4 bins/clk scan + top-2 peaks).

The reference is formal/ref_pre_top2/*.sv (the RTL at commit 5fb1589 = v1.2, before stretch 3). Two
configurations (FOURIER_P = 0), each flattened with memories mapped to flip-flops, paired with `equiv_make`
on identical net names and proven with `equiv_simple -seq 5` + `equiv_induct -seq 5`; `equiv_status -assert`
fails on any unproven $equiv cell:
  * LOG2B_P = 4, COATES_P = 1 (the default build's optional-unit setting)
  * LOG2B_P = 4, COATES_P = 0
A PASS means the BPC_P = 1 / TOP2_P = 0 build has the same port behaviour as v1.2 in that configuration
(CTRL.bit2 not implemented, PARAMS bits 18/19 = 0, CNT_PIXELS counting unchanged, the hist_unit4 /
peak_unit4 / gearbox paths not elaborated). The gate netlist is built by formal/equiv_gate.py (generate-block
prefixes renamed to the old instance names). Limitations: only LOG2B_P = 4 (as for the earlier stretches: at
LOG2B_P = 10 the banks would be 32,768 flip-flops per design; the stretch-3 changes of the default path do not
depend on LOG2B_P and the LOG2B_P = 10 default build is simulated bit-exact, A2); FOURIER_P = 1 is not
re-proven (its nine ROMs make one run ~18 min; that build is simulated bit-exact, F1). A negative control
(TOP2_P = 1 against the same reference, which must FAIL) runs only with EQUIV_NEGATIVE=1.

Merges key "equiv_notop2" into reports/json/formal.json; log: reports/formal_equiv_top2.log.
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
REF = ROOT / "formal" / "ref_pre_top2"
NEW = ["axil_regs", "dtof_fifo", "dtof_top", "frac_div", "hist_unit", "peak_unit", "coates_unit", "coates_ln_rom",
       "hist_unit4", "peak_unit4", "frac_divp", "scan_gb14"]
OLD = ["axil_regs", "dtof_fifo", "dtof_top", "frac_div", "hist_unit", "peak_unit", "coates_unit", "coates_ln_rom"]


def run(top2_p, coates_p, log2b, log):
    gate_il = ROOT / "build" / "equiv" / f"gate_t{top2_p}_c{coates_p}_l{log2b}.il"
    rc = write_gate([ROOT / "rtl" / f"{m}.sv" for m in NEW],
                    f"-set LOG2B_P {log2b} -set COATES_P {coates_p} -set BPC_P 1 -set TOP2_P {top2_p}", gate_il,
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
        log = ROOT / "reports" / ("formal_equiv_top2.log" if i == 0 else f"formal_equiv_top2_c{c['COATES_P']}.log")
        rc, proven, unproven, wall = run(0, c["COATES_P"], c["LOG2B_P"], log)
        ok = rc == 0 and unproven == 0 and proven > 0
        cfgs.append(dict(c, FOURIER_P=0, BPC_P=1, TOP2_P=0, status="PASS" if ok else "FAIL", proven=proven, unproven=unproven,
                         wall_s=wall, log=str(log.relative_to(ROOT))))
        print(f"formal equiv_notop2 LOG2B_P={c['LOG2B_P']} COATES_P={c['COATES_P']}: "
              f"{'PASS' if ok else 'FAIL'} ({wall} s), {proven} proven, {unproven} unproven")
    neg = "not run (set EQUIV_NEGATIVE=1)"
    neg_ok = True
    if os.environ.get("EQUIV_NEGATIVE") == "1":
        nlog = ROOT / "build" / "formal_equiv_top2_neg.log"
        nlog.parent.mkdir(parents=True, exist_ok=True)
        nrc, nproven, nunproven, nwall = run(1, 1, 4, nlog)
        neg_ok = nrc != 0 and nunproven > 0
        neg = dict(TOP2_P=1, COATES_P=1, LOG2B_P=4, rc=nrc, proven=nproven, unproven=nunproven, wall_s=nwall,
                   fails_as_expected=neg_ok)
    ok = all(c["status"] == "PASS" for c in cfgs) and neg_ok
    res = dict(task="equiv_notop2", status="PASS" if ok else "FAIL", configs=cfgs,
               proven=sum(c["proven"] for c in cfgs), unproven=sum(max(c["unproven"], 0) for c in cfgs)
               + sum(1 for c in cfgs if c["unproven"] < 0),
               reference="formal/ref_pre_top2 (commit 5fb1589, v1.2)",
               limitation="LOG2B_P = 4 and FOURIER_P = 0 only (LOG2B_P = 10 not attempted: 2 x 1024 x 16 banks as "
                          "flip-flops; FOURIER_P = 1 not re-proven: simulated, F1)",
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
    data["equiv_notop2"] = res
    jf.write_text(json.dumps(data, indent=1) + "\n")
    print(f"formal equiv_notop2: {res['status']}; negative control: {neg}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
