#!/usr/bin/env python3
"""Mutation check of the fourier_unit standalone cocotb test (tb/cocotb/fourier): each mutant is a
one-line change of the hand-over / back-pressure / batch logic of rtl/fourier_unit.sv; the test must
FAIL on every one. Writes reports/json/mutation_fourier.json. Part of `make cocotb`."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent.parent
W = ROOT / "build" / "mutation_fourier"
F = "fourier_unit.sv"
FILES = ("fourier_unit.sv", "fourier_rom.sv", "fourier_drom.sv", "dtof_fifo.sv")
MUTS = {
    # a new pixel may start whatever is pending: held record overwritten by the next pixel
    "first_ok_no_pending": ("assign first_ok  = ((n_pend == 3'd0) || (n_pend == 3'd1 && !h0_busy))",
                            "assign first_ok  = (1'b1)"),
    # one pending record tolerated even while H0 is busy (two records for one hold slot)
    "first_ok_ignores_h0": ("(n_pend == 3'd1 && !h0_busy))", "(n_pend == 3'd1))"),
    # no in-flight limit: the result FIFO overflows under result back-pressure
    "no_inflight_limit": ("\n                     && (inflight != (RF_LOG2+1)'(RFD));", ";"),
    # in-flight count decremented at the push instead of the pop
    "inflight_dec_push": ("- (RF_LOG2+1)'(res_pop);", "- (RF_LOG2+1)'(rf_push);"),
    # a completed record arriving while H0 is busy is not held (lost / H0 overwritten)
    "no_rec_hold": ("if (c_v && c_last && h0_busy) rec_hold <= 1'b1;", "if (1'b0) rec_hold <= 1'b1;"),
    # direct move into H0 ignores busy
    "mv_direct_ignores_busy": ("assign mv_direct = c_v && c_last && !h0_busy;", "assign mv_direct = c_v && c_last;"),
    # held record's cfg not captured
    "rec_cfg_not_kept": ("if (c_v && c_last && h0_busy) rec_cfg <= c_cfg;", "if (1'b0) rec_cfg <= c_cfg;"),
    # accumulators not restarted at a pixel's first beat
    "acc_no_restart": ("accn_c[k*AW +: AW] = (c_first ? AW'(0) : acc_c[k*AW +: AW])",
                       "accn_c[k*AW +: AW] = (acc_c[k*AW +: AW])"),
    # cfg taken from the A stage on every beat (not only the last): garbage cfg
    "cfg_every_beat": ("if (a_v && a_last) b_cfg <= a_cfg;", "b_cfg <= {in_en, in_l, in_tdet, in_mm, in_off, in_cs};"),
    # decoder pipeline valid bit not reset (B40): X / random after power-up corrupts the result count
    "mr_v_no_reset": ("      mr_v <= 1'b0;\n", ""),
    # next batch issued before all results of the previous one arrived
    "batch_no_drain": ("if (!i_act && n_out == 5'd0 && !r_v && !m1_v && !mr_v && !m2_v) begin\n            if (s_p >= unit)",
                       "if (!i_act) begin\n            if (s_p >= unit)"),
}


def main():
    names = sys.argv[1:] or list(MUTS)
    res = {}
    for n in names:
        a, b = MUTS[n]
        d = W / n
        shutil.rmtree(d, ignore_errors=True)
        (d / "rtl").mkdir(parents=True)
        for x in FILES:
            shutil.copy(ROOT / "rtl" / x, d / "rtl" / x)
        s = (d / "rtl" / F).read_text()
        if s.count(a) != 1:
            sys.exit(f"mutant {n}: pattern found {s.count(a)} times (must be exactly 1)")
        (d / "rtl" / F).write_text(s.replace(a, b))
        env = dict(os.environ, FOURIER_RTL_DIR=str(d / "rtl"), FOURIER_BUILD=str(d / "sim"), FOURIER_NO_REPORT="1")
        p = subprocess.run([sys.executable, str(HERE / "run_fourier.py")], env=env, capture_output=True, text=True,
                           timeout=1800)
        lines = [ln for ln in p.stdout.splitlines() if ln.startswith("fourier_unit cocotb:")]
        head = lines[0] if lines else "no summary line (build/run error)"
        # a run without its summary line (build failure) is an ERROR, not a kill
        res[n] = dict(detected=p.returncode != 0 and bool(lines), summary=head)
        print(f"{n}: {'killed' if res[n]['detected'] else 'SURVIVED'} ({head})", flush=True)
    out = ROOT / "reports" / "json" / "mutation_fourier.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(dict(mutants=res, killed=sum(v["detected"] for v in res.values()), total=len(res)),
                              indent=1) + "\n")
    bad = [k for k, v in res.items() if not v["detected"]]
    print("fourier mutation: survivors:", bad or "none")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
