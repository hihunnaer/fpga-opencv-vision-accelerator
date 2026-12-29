#!/usr/bin/env python3
"""Simulation mutation gate (review rounds 1 and 2): every mutant must be killed.

Each mutant is a small edit (one or more exact-once text replacements) of a
scratch copy of rtl/ (never rtl/ itself), built into
build/sim_mutants/<name>/obj (Verilator, -O1, -CFLAGS -O1, ~10 s each), and run
against the regression runs selected by its regex (run_bitexact.py --only).  A
mutant is "killed" if at least one of its runs fails.  `hang_eof` must in
addition fail every one of its runs, each within HANG_MAX_S seconds of
simulation, the single-frame 2048x2048 run on the cycle-budget WATCHDOG (review round 2, N5: a hung 2048x2048 or
1080p run fails fast).

  python tb/verilator/sim_mutants.py [--jobs 4] [--only NAME] [--no-gate]

Writes reports/gates/sim_mutants.json (all mutants applied and killed).
Called from `make sim` (mk/rtl.mk).
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WORK = os.path.join(ROOT, "build", "sim_mutants")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
HANG_MAX_S = 60.0

# name, file, [(old, new), ...], run regex, finding
MUTANTS = [
    ("skid_soft", "isp_top.sv", [("        .clk, .rst(rst_c),\n        .in_valid(sk_push),",
                                  "        .clk, .rst(dp_rst_c),\n        .in_valid(sk_push),")],
     "^dir_softreset", "R1 F1: skid buffer back in the soft-reset domain"),
    ("no_soft_abort", "isp_top.sv", [("assign ev_soft_abort = soft_reset && (", "assign ev_soft_abort = 1'b0 && (")],
     "^dir_softreset", "R1 F2: soft abort never counted"),
    ("abort_input_only", "isp_top.sv", [("(fr_open && !g_abort && !eof_push)", "(g_in_frame && !g_abort)")],
     "^dir_softreset", "R1 F2: soft abort only while the guard is in a frame (drain case lost)"),
    ("accept_noack", "axil_regs.sv", [("assign stats_accept = !st_ready || ack_ready;",
                                       "assign stats_accept = !st_ready;")],
     "^dir_stats_race", "R1 F5: a same-cycle ack does not count"),
    ("ack_wins", "axil_regs.sv",
     [("if (ev_stats_done && stats_accept) st_ready <= 1'b1;\n            else if (ack_ready)                st_ready <= 1'b0;",
       "if (ack_ready) st_ready <= 1'b0;\n            else if (ev_stats_done && stats_accept) st_ready <= 1'b1;")],
     "^dir_stats_race", "R1 F5: ack wins over the set"),
    ("ovr_ack", "axil_regs.sv", [("if (ev_stats_done && !stats_accept)            st_overrun",
                                  "if (ev_stats_done && st_ready)            st_overrun")],
     "^dir_stats_race", "R1 F5: reviewer's mutant (overrun despite a same-cycle ack)"),
    ("no_freeze", "awb_stats.sv", [("end else if (done && accept) begin", "end else if (done) begin")],
     "^dir_(stats_race|softreset_sweep_always)", "R1 F11: visible bank overwritten while stats_ready=1"),
    ("hold_en", "frame_guard.sv", [("S_HOLD: if (run && can_start)", "S_HOLD: if (run && pipe_empty)")],
     "^dir_hold_enable", "R1 F6: reviewer's mutant (held SOF ignores CTRL.enable)"),
    ("dem_tap_drop", "isp_top.sv", [("assign dbg_dem_valid = ce && dm_valid && !dm_sb;",
                                     "assign dbg_dem_valid = ce && dm_valid;")],
     "^err_(early|late)", "R1 F8: fill pixels leak into dbg_dem"),
    ("hsb", "win5.sv", [("hsb0 <= rd1[LW-1:DW];", "hsb0 <= s1_pix[LW-1:DW];")],
     "^err_(early_eol_mid|mid_sof_mid)_", "R1 F10: reviewer's mutant (hangs: must fail fast via the cycle budget)"),
    # ---- review round 2 ----
    ("stats_at_last", "awb_stats.sv", [("assign done = commit && pend;", "assign done = last;"),
                                       ("sum_vis <= acc_sum;", "sum_vis <= nsum;"),
                                       ("cnt_vis <= acc_cnt;", "cnt_vis <= ncnt;")],
     "^dir_softreset_sweep_(always|64x48)", "R2 N1: statistics published at the last pixel (before delivery): "
                                             "stats_ready / overrun for a frame the soft reset then aborts"),
    ("vis_soft_rst", "isp_top.sv", [(".clk, .rst(dp_rst), .vis_rst(rst_d), .ce, .commit(eof_push),",
                                     ".clk, .rst(dp_rst), .vis_rst(dp_rst), .ce, .commit(eof_push),")],
     "^(dir_softreset_(sweep_always|eof_in_skid)|misc)", "R2 N1: soft reset wipes the visible bank while stats_ready=1"),
    ("gsel3_addr", "axil_regs.sv", [("if (w_strb[0] && lut_sel != 2'd3) lut_addr", "if (w_strb[0]) lut_addr")],
     "^misc", "R2 N6: GAMMA_SEL=3 write still increments GAMMA_ADDR"),
    ("gsel3_read", "gamma.sv", [("(sel_r == 2'd2) ? rd_b[7:0] : 8'd0;", "rd_b[7:0];")],
     "^misc", "R2 N6: GAMMA_SEL=3 reads the B table"),
    ("hang_eof", "isp_top.sv", [("assign sk_push = f_valid && !f_sb[0] && !dp_rst_c;",
                                 "assign sk_push = f_valid && !f_sb[0] && !dp_rst_c && !f_sb[3];")],
     "^(err_mid_sof_mid_64x48|thr_1920x1080|syn27_2048x2048_always)$",
     "R1 F10 / R2 N5: frame's last beat never pushed (hang): every run must fail on the WATCHDOG, fast"),
]


def build(name, fname, edits):
    d = os.path.join(WORK, name)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(os.path.join(d, "rtl"))
    for f in os.listdir(os.path.join(ROOT, "rtl")):
        if f.endswith((".sv", ".svh")):
            shutil.copy(os.path.join(ROOT, "rtl", f), os.path.join(d, "rtl", f))
    p = os.path.join(d, "rtl", fname)
    t = open(p).read()
    for old, new in edits:
        if t.count(old) != 1:
            return None, f"stale (pattern not found once: {old[:40]!r})"
        t = t.replace(old, new)
    open(p, "w").write(t)
    srcs = sorted(os.path.join(d, "rtl", f) for f in os.listdir(os.path.join(d, "rtl")) if f.endswith(".sv"))
    cmd = ["verilator", "--cc", "--exe", "--build", "-O1", "--x-assign", "fast", "--x-initial", "unique", "--assert",
           "-Wno-fatal", "-Wno-lint", "-Wno-style", "-I" + os.path.join(d, "rtl"), "--top-module", "isp_top",
           "-Mdir", os.path.join(d, "obj"), "-o", "Visp_top", "-j", "1", "-CFLAGS", "-O1 -std=c++17",
           *srcs, os.path.join(ROOT, "tb", "verilator", "harness.cpp")]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        return None, "build failed: " + r.stdout[-500:] + r.stderr[-500:]
    return os.path.join(d, "obj"), ""


def run_mutant(m):
    name, fname, edits, only, why = m
    t0 = time.time()
    obj, err = build(name, fname, edits)
    if obj is None:
        return dict(name=name, why=why, result="stale" if err.startswith("stale") else "error", detail=err,
                    seconds=round(time.time() - t0, 1))
    env = dict(os.environ)
    env["ISP_SIM_WORK"] = os.path.join(WORK, name, "sim")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tb", "verilator", "run_bitexact.py"), "--only", only,
                        "--jobs", "1", "--obj", obj], capture_output=True, text=True, env=env)
    lines = re.findall(r"^\[(PASS|FAIL)\] (\S+).*?sim=([\d.]+)s", r.stdout, re.M)
    failed = [n for s, n, _ in lines if s == "FAIL"]
    total = len(lines)
    killed = bool(failed)
    detail = f"{len(failed)}/{total} runs fail: " + " ".join(failed[:6]) + (" ..." if len(failed) > 6 else "")
    if name == "hang_eof":
        # multi-frame runs may also stop earlier on an RTL assertion (awb_stats: statistics never
        # committed); the single 2048x2048 frame can only be stopped by the cycle-budget watchdog
        wd_2048 = bool(re.search(r"\[FAIL\] syn27_2048x2048_always.*\n\s+WATCHDOG", r.stdout))
        max_sim = max((float(s) for _, _, s in lines), default=0.0)
        killed = total == 3 and len(failed) == total and wd_2048 and max_sim <= HANG_MAX_S
        detail += (f"; 2048x2048 stopped by WATCHDOG: {wd_2048}; slowest hung run {max_sim:.1f} s "
                   f"(limit {HANG_MAX_S:.0f} s)")
    if total == 0:
        killed, detail = False, "no run matched " + only
    return dict(name=name, why=why, result="killed" if killed else "SURVIVED", detail=detail,
                runs=total, failed_runs=len(failed), seconds=round(time.time() - t0, 1))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--only")
    ap.add_argument("--no-gate", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    ms = [m for m in MUTANTS if not a.only or a.only == m[0]]
    # longest first
    ms.sort(key=lambda m: m[0] != "hang_eof")
    with ThreadPoolExecutor(a.jobs) as ex:
        rows = list(ex.map(run_mutant, ms))
    for r in rows:
        print(f"{r['name']:18} {r['result']:9} {r['seconds']:6.1f}s  {r['detail']}")
    ok = all(r["result"] == "killed" for r in rows) and len(rows) == len(MUTANTS)
    total = time.time() - t0
    print(f"\nsim_mutants: {sum(r['result'] == 'killed' for r in rows)}/{len(rows)} killed in {total:.0f} s")
    if a.only or a.no_gate:
        return 0 if all(r["result"] == "killed" for r in rows) else 1
    from gate import write_gate
    bad = [r["name"] for r in rows if r["result"] != "killed"]
    write_gate("sim_mutants", ok, dict(mutants={r["name"]: r for r in rows}, total=len(rows),
                                       killed=len(rows) - len(bad), not_killed=bad, runtime_s=round(total, 1)),
               f"{len(rows) - len(bad)}/{len(rows)} simulation mutants killed (incl. hang_eof: WATCHDOG fail-fast)"
               + (f"; NOT killed: {', '.join(bad)}" if bad else ""))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
