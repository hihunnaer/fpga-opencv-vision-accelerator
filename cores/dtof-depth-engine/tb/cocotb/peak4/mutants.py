#!/usr/bin/env python3
"""Mutation check of the peak_unit4 standalone cocotb test (tb/cocotb/peak4): each mutant is a one-line
change of the hand-over / back-pressure / issue logic of rtl/peak_unit4.sv; the test must FAIL on every
one (the data-path mutants are in tb/verilator/mutate_x4.py). Writes reports/json/mutation_peak4.json."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent.parent
W = ROOT / "build" / "mutation_peak4"
F = "peak_unit4.sv"
MUTS = {
    # a new scan starts without output credit
    "no_credit": ("assign can_start  = !fe_busy && (fl_cnt == 2'd0) && (t2_in ? cr2_q : cr1_q);",
                  "assign can_start  = !fe_busy && (fl_cnt == 2'd0);"),
    # a new scan starts during the flush of the previous one
    "no_flush_wait": ("assign can_start  = !fe_busy && (fl_cnt == 2'd0) && (t2_in ? cr2_q : cr1_q);",
                      "assign can_start  = !fe_busy && (t2_in ? cr2_q : cr1_q);"),
    # credit returned on a stalled beat
    "pop_ignores_ready": ("assign pop_depth       = m_depth_tvalid && m_depth_tready;",
                          "assign pop_depth       = m_depth_tvalid;"),
    # debug serialiser accepts a group while busy
    "hs_always_ready": ("assign hs_ready      = !hs_v;", "assign hs_ready      = 1'b1;"),
    # debug serialiser advances while stalled
    "hs_cnt_stall": ("end else if (hs_v && m_hist_tready) begin", "end else if (hs_v) begin"),
    # second word issued for every pixel
    "second_always": ("else     done_d <= done && t_t2;", "else     done_d <= done;"),
    # second-word flag / TUSER swapped onto the primary word
    "tuser_second": ("o_word <= {1'b1, g_eol, 1'b0,", "o_word <= {1'b1, g_eol, g_sof,"),
    # credit of one word for a two-word pixel
    "credit_one": ("(t2_in ? cr2_q : cr1_q);", "cr1_q;"),
}


def main():
    names = sys.argv[1:] or list(MUTS)
    res = {}
    for n in names:
        a, b = MUTS[n]
        d = W / n
        shutil.rmtree(d, ignore_errors=True)
        (d / "rtl").mkdir(parents=True)
        for x in ("peak_unit4.sv", "frac_divp.sv", "dtof_fifo.sv"):
            shutil.copy(ROOT / "rtl" / x, d / "rtl" / x)
        s = (d / "rtl" / F).read_text()
        if s.count(a) != 1:
            sys.exit(f"mutant {n}: pattern found {s.count(a)} times (must be exactly 1)")
        (d / "rtl" / F).write_text(s.replace(a, b))
        env = dict(os.environ, PEAK4_RTL_DIR=str(d / "rtl"), PEAK4_BUILD=str(d / "sim"), PEAK4_NO_REPORT="1")
        p = subprocess.run([sys.executable, str(HERE / "run_peak4.py")], env=env, capture_output=True, text=True,
                           timeout=1200)
        lines = [ln for ln in p.stdout.splitlines() if ln.startswith("peak_unit4 cocotb:")]
        head = lines[0] if lines else "no summary line (build/run error)"
        res[n] = dict(detected=p.returncode != 0 and bool(lines), summary=head)
        print(f"{n}: {'killed' if res[n]['detected'] else 'SURVIVED'} ({head})", flush=True)
    out = ROOT / "reports" / "json" / "mutation_peak4.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(dict(mutants=res, killed=sum(v["detected"] for v in res.values()), total=len(res)),
                              indent=1) + "\n")
    bad = [k for k, v in res.items() if not v["detected"]]
    print("peak_unit4 cocotb mutation: survivors:", bad or "none")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
