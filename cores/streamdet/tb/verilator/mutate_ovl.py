"""Mutation check of the overlay verification (docs/overlay.md §8): deliberate bugs in sd_overlay /
sd_ovl_progress must be caught.

usage (repo root):  python3 tb/verilator/mutate_ovl.py [--only O1,P1,...] [--unit-only] [--sys-only]

Each mutant is a copy of rtl/ with one textual change in build/ovl_mut/<id>/rtl (nothing in rtl/ is
touched). Level "unit": the sd_overlay cocotb bench (config hmax32, tb/cocotb/overlay, all tests) on the mutant.
Level "sys": the Verilator overlay harness (rtl/generated/F4_ovl) on the 32-frame periodic stream
(build/ovl_vec/stream, from run_ovl_regress.py) and on the 88-frame run bp_s4 (m_axis_det held low in
long bursts, so the det FIFO fills and the peak output register stays occupied); the
harness fails on any video / detection mismatch and on any $error of the RTL's own checks.
A mutant is KILLED when the bench reports a failure. An unmutated sanity run comes first.
Writes reports/overlay_mutation.md.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MUT = ROOT / "build" / "ovl_mut"

# id, level, file, old, new, what it breaks
MUTANTS = [
    ("O1", "both", "sd_overlay.sv", "wire prog_ok = eof_avail || ({prog_rows, 3'b000} > yy + HM);",
     "wire prog_ok = 1'b1;", "progress ignored: rows drawn before their boxes are known"),
    ("O2", "unit", "sd_overlay.sv", "wire prog_ok = eof_avail || ({prog_rows, 3'b000} > yy + HM);",
     "wire prog_ok = eof_avail || ({prog_rows, 3'b000} >= yy + HM);", "progress rule off by one grid row"),
    ("O3", "unit", "sd_overlay.sv", "wire          e_clr    = s1_adv;", "wire          e_clr    = 1'b0;",
     "row bank never cleared after emission"),
    ("O4", "unit", "sd_overlay.sv", "wire [5:0] hh_in = (s_rec_h[9:1] > 9'(HMAX_HALF)) ? 6'(HMAX_HALF) : s_rec_h[6:1];",
     "wire [5:0] hh_in = s_rec_h[6:1];", "HMAX_HALF clamp of the height missing"),
    ("O5", "unit", "sd_overlay.sv", "wire ev_edge  = (yy + q_hh == q_cy) || (yy == q_cy + q_hh);",
     "wire ev_edge  = (yy + q_hh == q_cy);", "bottom edge drawn as two side pixels"),
    ("O6", "unit", "sd_overlay.sv", "wire ev_x1ok  = (q_cx + q_hw < cfg_w);", "wire ev_x1ok  = (q_cx + q_hw <= cfg_w);",
     "right side clipped one pixel too late"),
    ("O7", "unit", "sd_overlay.sv", "if (idx == fp && ev_dead) fp <= fp + 1'b1;", "if (idx == fp && ev_touch) fp <= fp + 1'b1;",
     "live records freed (ring order)"),
    ("O8", "unit", "sd_overlay.sv", "wire ev_stop  = q_eof || (q_ry > yy + HM);", "wire ev_stop  = q_eof || (q_ry > yy);",
     "scan stops too early (boxes of lower cells missed)"),
    # v2.2 sub-cell centre offset (box centre 8c + dx, 8r + dy)
    ("O9", "both", "sd_overlay.sv", "wire [10:0] q_cx  = {2'b00, r_q[27:22], r_q[5:3]};",
     "wire [10:0] q_cx  = {2'b00, r_q[27:22], 3'b100};", "x offset ignored (box at the cell centre column)"),
    ("O10", "both", "sd_overlay.sv", "wire [10:0] q_cy  = {2'b00, r_q[33:28], r_q[2:0]};",
     "wire [10:0] q_cy  = {2'b00, r_q[33:28], r_q[5:3]};", "dy taken from the dx field"),
    ("O11", "unit", "sd_overlay.sv", "wire prog_ok = eof_avail || ({prog_rows, 3'b000} > yy + HM);",
     "wire prog_ok = eof_avail || ({prog_rows, 3'b100} > yy + HM);",
     "pre-v2.2 progress rule (cell centre 8R+4): a row is drawn before boxes centred at 8R..8R+3 are known"),
    ("O12", "unit", "sd_overlay.sv", "wire ev_stop  = q_eof || (q_ry > yy + HM);", "wire ev_stop  = q_eof || (q_cy > yy + HM);",
     "scan stop uses the record's own centre (a later record of the same grid row can be higher)"),
    ("P1", "sys", "sd_ovl_progress.sv", "end else if (pend_v && !pk_valid && pend_tag == eof_cnt) begin",
     "end else if (pend_v && pend_tag == eof_cnt) begin", "progress applied while a record is still in the peak register"),
    ("P2", "sys", "sd_ovl_progress.sv", "arm_cnt <= row_now;", "arm_cnt <= row_now + 7'd1;",
     "progress claims one grid row too many"),
    ("P3", "sys", "sd_ovl_progress.sv", "prog_rows <= '0;\n                if (pend_v", "prog_rows <= prog_rows;\n                if (pend_v",
     "progress not reset at the end of a frame"),
]


def make_mutant(mid, fname, old, new):
    d = MUT / mid / "rtl"
    d.mkdir(parents=True, exist_ok=True)
    for f in (ROOT / "rtl").glob("sd_*.sv"):
        txt = f.read_text()
        if f.name == fname:
            assert txt.count(old) == 1, f"{mid}: pattern not found exactly once in {fname}"
            txt = txt.replace(old, new)
        (d / f.name).write_text(txt)
    return d


def run_unit(rtl_dir, tag):
    sys.path.insert(0, str(ROOT / "tb" / "cocotb" / "overlay"))
    from cocotb_tools.runner import get_results, get_runner
    build = MUT / tag / "unit"
    runner = get_runner("icarus")
    runner.build(sources=[rtl_dir / "sd_fifo.sv", rtl_dir / "sd_ram_sdp.sv", rtl_dir / "sd_overlay.sv"],
                 hdl_toplevel="sd_overlay", parameters=dict(MAX_W=128, DL_DEPTH=9000, RING_AW=8, HMAX_HALF=32),
                 build_dir=build, build_args=["-g2012"], timescale=("1ns", "1ps"), always=True)
    pp = os.pathsep.join([str(ROOT / "tb/cocotb/overlay"), str(ROOT / "tb/cocotb/periph"), str(ROOT / "python")])
    try:
        xml = runner.test(test_module="test_sd_overlay", hdl_toplevel="sd_overlay", build_dir=build, test_dir=build,
                          results_xml=str(build / "results.xml"), extra_env={"PYTHONPATH": pp, "OVL_HMAX": "32",
                                                                              "OVL_SEED": "1"},
                          timescale=("1ns", "1ps"), log_file=build / "sim.log")
        ntest, nfail = get_results(xml)
    except Exception as e:  # simulation died
        return f"sim error {e}"[:80], True
    return f"{nfail}/{ntest} tests failed", nfail > 0


def run_sys(rtl_dir, tag):
    obj = MUT / tag / "obj"
    obj.mkdir(parents=True, exist_ok=True)
    cmd = ["verilator", "--cc", "--exe", "--build", "-j", "2", "-O3", "--assert", "--x-assign", "unique",
           "--x-initial", "unique", "-Wno-fatal", "-Wno-lint", "-Wno-style", "-Mdir", str(obj),
           "--top-module", "streamdet_top", f"-I{rtl_dir}", "-CFLAGS", "-O2 -std=c++17 -DSD_OVL",
           "tb/verilator/public.vlt", "rtl/generated/F4_ovl/streamdet_top.sv",
           *sorted(str(p) for p in rtl_dir.glob("sd_*.sv")), str(ROOT / "tb/verilator/tb_top.cpp")]
    with open(MUT / tag / "build.log", "w") as fh:
        if subprocess.run(cmd, cwd=ROOT, stdout=fh, stderr=subprocess.STDOUT).returncode:
            return "build failed", False
    outs = []
    killed = False
    for vec, args in (("stream", ["--in", "periodic", "--out", "one", "--vout", "one"]),
                      ("bp_s4", ["--in", "always", "--out", "burst", "--out-p", "0.3", "--burst-p", "0.00005",
                                 "--burst-min", "20000", "--burst-max", "200000", "--vout", "random",
                                 "--vout-p", "0.9", "--seed", "4"])):
        rep = MUT / tag / f"{vec}.json"
        if rep.exists():
            rep.write_text("")
        r = subprocess.run([str(obj / "Vstreamdet_top"), "--dir", str(ROOT / "build/ovl_vec" / vec), "--F", "4",
                            *args, "--report", str(rep), "--watchdog", "300000", "--max-cycles", "8000000"],
                           cwd=ROOT, capture_output=True, text=True)
        (MUT / tag / f"{vec}.stderr").write_text(r.stderr)
        try:
            res = json.loads(rep.read_text())
            ok = res["pass"]
            why = res["reason"] or "pass"
            why += f" (vid mism {res.get('vid_mismatch')})"
        except Exception:
            ok, why = False, f"no report (rc {r.returncode}): " + (r.stderr.strip().splitlines() or [""])[-1][:80]
        err = [ln for ln in (r.stdout + r.stderr).splitlines() if "%Error" in ln and "sd_overlay:" in ln]
        if err:
            why += "; RTL check: " + err[0][:100]
        outs.append(f"{vec}: {why}")
        killed |= not ok
    return " / ".join(outs), killed


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", default="")
    ap.add_argument("--unit-only", action="store_true")
    ap.add_argument("--sys-only", action="store_true")
    a = ap.parse_args(argv)
    sys.path.insert(0, str(ROOT / "tb" / "verilator"))
    import run_ovl_regress as ro           # same cache key as the regression (v2.2, docs/bug_log.md V22-1)
    vargs = {t: va for _n, t, va, _h, _z in ro.matrix()}
    for v in ("stream", "bp_s4"):
        kf = ROOT / "build/ovl_vec" / v / "cache_key.txt"
        if not (ROOT / "build/ovl_vec" / v / "exp_vid.bin").exists() or not kf.exists() \
                or kf.read_text().strip() != ro.cache_key(v, vargs[v]):
            sys.exit(f"build/ovl_vec/{v} missing or stale: run tb/verilator/run_ovl_regress.py first")
    rows = []
    sel = [m for m in MUTANTS if not a.only or m[0] in a.only.split(",")]
    # sanity: the unmutated design passes both benches
    clean = make_mutant("M0", "sd_overlay.sv", "module sd_overlay", "module sd_overlay")
    levels = [lv for lv in ("unit", "sys") if not (a.unit_only and lv == "sys") and not (a.sys_only and lv == "unit")]
    for lv in levels:
        res, failed = (run_unit if lv == "unit" else run_sys)(clean, f"M0_{lv}")
        rows.append(("M0", lv, "unmutated sanity run", res, "PASS (expected)" if not failed else "**SANITY FAILED**"))
        if failed:
            print(rows[-1])
            return 1
    for mid, level, f, old, new, what in sel:
        d = make_mutant(mid, f, old, new)
        for lv in levels:
            if level not in (lv, "both"):
                continue
            res, killed = (run_unit if lv == "unit" else run_sys)(d, f"{mid}_{lv}")
            rows.append((mid, lv, what, res, "KILLED" if killed else "**SURVIVED**"))
            print(rows[-1], flush=True)
    lines = ["# Overlay mutation check (generated by tb/verilator/mutate_ovl.py)", "",
             "| id | level | mutation | bench result | verdict |", "|---|---|---|---|---|"]
    lines += [f"| {m} | {lv} | {w} | {r} | {v} |" for m, lv, w, r, v in rows]
    n = sum(1 for r in rows if r[0] != "M0")
    k = sum(1 for r in rows if r[4] == "KILLED")
    lines += ["", f"**{k}/{n} mutant runs killed.**", ""]
    (ROOT / "reports" / "overlay_mutation.md").write_text("\n".join(lines))
    print("\n".join(lines))
    return 0 if k == n else 1


if __name__ == "__main__":
    sys.exit(main())
