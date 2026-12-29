#!/usr/bin/env python3
"""Mutation check of the coates_unit standalone cocotb test (tb/cocotb/coates): each mutant is a
one-line change of the stall / event logic of rtl/coates_unit.sv; the test must FAIL on every one.
Writes reports/json/mutation_coates.json. Part of `make cocotb` (a few seconds per mutant)."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent.parent
W = ROOT / "build" / "mutation_coates"
F = "coates_unit.sv"
MUTS = {
    # stall-together enable ignores out_ready: output overwritten while stalled
    "en_ignores_ready": ("assign en = !out_valid || out_ready;", "assign en = 1'b1;"),
    # no slot cycle: a first beat accepted in the slot cycle loses the last bin's event
    "inready_no_slot": ("assign in_ready = en && !slot_pend;", "assign in_ready = en;"),
    # the first-tag (non-producing) event leaves S6 as an output beat
    "s6v_no_prod_gate": ("else if (en) s6_v <= s5_v && s5_p;", "else if (en) s6_v <= s5_v;"),
    # out-first flag cleared by a cycle without an event (input gap between bin 0 and bin 1)
    "ofirst_no_ev_guard": ("if (ev) ofirst_pend <= tfirst;", "ofirst_pend <= tfirst;"),
    # beat accepted although in_ready is low (stall): duplicated bins
    "acc_ignores_ready": ("assign acc      = in_valid && in_ready;", "assign acc      = in_valid;"),
    # slot event not tied to en (fires while stalled)
    "slot_pend_kept": ("else if (slot)       slot_pend <= 1'b0;", "else if (slot && 1'b0) slot_pend <= 1'b0;"),
    # side band taken on every beat instead of the first one
    "n_every_beat": ("      if (tfirst) begin\n        n_in_q  <= in_n;", "      if (acc) begin\n        n_in_q  <= in_n;"),
}


def main():
    names = sys.argv[1:] or list(MUTS)
    res = {}
    for n in names:
        a, b = MUTS[n]
        d = W / n
        shutil.rmtree(d, ignore_errors=True)
        (d / "rtl").mkdir(parents=True)
        for x in ("coates_unit.sv", "coates_ln_rom.sv"):
            shutil.copy(ROOT / "rtl" / x, d / "rtl" / x)
        s = (d / "rtl" / F).read_text()
        if s.count(a) != 1:
            sys.exit(f"mutant {n}: pattern found {s.count(a)} times (must be exactly 1)")
        (d / "rtl" / F).write_text(s.replace(a, b))
        env = dict(os.environ, COATES_RTL_DIR=str(d / "rtl"), COATES_BUILD=str(d / "sim"), COATES_NO_REPORT="1")
        p = subprocess.run([sys.executable, str(HERE / "run_coates.py")], env=env, capture_output=True, text=True,
                           timeout=1200)
        lines = [ln for ln in p.stdout.splitlines() if ln.startswith("coates_unit cocotb:")]
        head = lines[0] if lines else "no summary line (build/run error)"
        # a run without its summary line (build failure) is an ERROR, not a kill
        res[n] = dict(detected=p.returncode != 0 and bool(lines), summary=head)
        print(f"{n}: {'killed' if res[n]['detected'] else 'SURVIVED'} ({head})", flush=True)
    out = ROOT / "reports" / "json" / "mutation_coates.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(dict(mutants=res, killed=sum(v["detected"] for v in res.values()), total=len(res)),
                              indent=1) + "\n")
    bad = [k for k, v in res.items() if not v["detected"]]
    print("coates mutation: survivors:", bad or "none")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
