#!/usr/bin/env python3
"""RTL mutants of the CCL chain (stretch 5): each mutant is a one-line edit of rtl/ccl_blob.sv or
rtl/depth_threshold.sv, built with Verilator and run on the regression stimuli (directed, scen_headline,
scen_multiframe, rand_00, rand_01; seeds 0, 1). Killed = any output-record mismatch vs the golden ("data")
or a harness violation / failure / timeout ("other"). -> reports/json/ccl_mutation.json
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

B, T = "rtl/ccl_blob.sv", "rtl/depth_threshold.sv"
MUTANTS = {
    "th_conf_strict":   (T, "(s_axis_tdata[23:16] >= cfg_conf_th)", "(s_axis_tdata[23:16] > cfg_conf_th)"),
    "th_depth_strict":  (T, "(s_axis_tdata[15:0] <= cfg_depth_th)", "(s_axis_tdata[15:0] < cfg_depth_th)"),
    "th_ignore_valid":  (T, "assign mask = s_axis_tdata[31] &&", "assign mask = 1'b1 &&"),
    "no_up_right":      (B, "assign ur = ur_ok ? lb_q : '0;", "assign ur = '0;"),
    "ur_cut_at_eol":    (B, "assign ur_ok   = (px_x1 < pw);", "assign ur_ok   = !px_last && (px_x1 < pw);"),
    "ur_ignores_pw":    (B, "assign ur_ok   = (px_x1 < pw);", "assign ur_ok   = !px_last;"),
    "no_second_nbr":    (B, "assign nb = (u_q == '0) ? ur : '0;", "assign nb = '0;"),
    "no_up_left":       (B, "((l_q != '0) ? l_q : ul_q)", "((l_q != '0) ? l_q : '0)"),
    "root_is_max":      (B, "assign lo     = (ra < rb) ? ra : rb;", "assign lo     = (ra < rb) ? rb : ra;"),
    "no_parent_write":  (B, "tab_we    = 1'b1;                                // hi -> lo", "tab_we    = 1'b0;"),
    "bbox_xmin_max":    (B, "bmerge = {(axn < bxn) ? axn : bxn", "bmerge = {(axn > bxn) ? axn : bxn"),
    "bbox_ymax_min":    (B, "(ayx > byx) ? ayx : byx", "(ayx < byx) ? ayx : byx"),
    "count_or":         (B, "ac + bc};", "ac | bc};"),
    "ovf_one_early":    (B, "if (nl == MAXL_C) begin", "if (nl == MAXL_C - LW'(1)) begin"),
    "min_area_strict":  (B, "({1'b0, e_c} >= mina_q);", "({1'b0, e_c} > mina_q);"),
    "eof_one_line_early": (B, "if (px_y + YC'(1) == h_q) begin", "if (px_y + YC'(2) == h_q) begin"),
    "trunc_flag_lost":  (B, "f_trunc   <= 1'b1;", "f_trunc   <= 1'b0;"),
    "pw_ignores_len":   (B, "pw   <= px_wide ? MAXW_C : px_x1;", "pw   <= MAXW_C;"),
    "tuser_every_box":  (B, "m_axis_tuser  <= first_rec;\n            m_axis_tlast  <= 1'b0;",
                         "m_axis_tuser  <= 1'b1;\n            m_axis_tlast  <= 1'b0;"),
    "out_ignores_ready": (B, "assign out_free = !m_axis_tvalid || m_axis_tready;", "assign out_free = 1'b1;"),
    "ul_not_shifted":   (B, "ul_q <= u_q;\n          u_q  <= ur_q;", "u_q  <= ur_q;"),
    "x_not_reset_eol":  (B, "x    <= '0;\n            y    <= px_y + YC'(1);", "y    <= px_y + YC'(1);"),
    # added after the independent review (C9): saturation paths and flag / state resets
    "mina_sat_truncates": (B, "assign mina_sat = (cfg_min_area >= 16'(1 << CW)) ? '1 : {1'b0, cfg_min_area[CW-1:0]};",
                           "assign mina_sat = {1'b0, cfg_min_area[CW-1:0]};"),
    "x_no_saturate":    (B, "            x  <= px_wide ? MAXW_C : px_x1;", "            x  <= px_x1;"),
    "pw_wide_from_x":   (B, "pw   <= px_wide ? MAXW_C : px_x1;", "pw   <= px_x1;"),
    "pw_not_reset_sof": (B, "              pw       <= '0;\n", ""),
    "ul_not_reset_eol": (B, "            ul_q <= '0;\n", ""),
    "wide_flag_sticky": (B, "              f_wide   <= 1'b0;\n", ""),
    "ovf_flag_sticky":  (B, "              f_ovf    <= 1'b0;\n", ""),
    "lb_we_on_wide":    (B, "lb_we     = (st == S_WB) && !px_wide;", "lb_we     = (st == S_WB);"),
    "tall_flag_never":  (B, "              f_tall   <= (cfg_h > 16'(MAX_H));", "              f_tall   <= 1'b0;"),
    "tall_ge":          (B, "              f_tall   <= (cfg_h > 16'(MAX_H));", "              f_tall   <= (cfg_h >= 16'(MAX_H));"),
}
# count saturation (15-bit field) is only reachable in the MAX_W 256 / MAX_H 160 build (stimulus big_sat)
MUTANTS_BIG = {
    "count_no_saturate": (B, "assign e_c15 = (e_c > CW'(32767)) ? 15'h7FFF : e_c[14:0];", "assign e_c15 = e_c[14:0];"),
}
STIMS = ["directed", "scen_headline", "scen_multiframe", "rand_00", "rand_01"]   # + big_sat for MUTANTS_BIG
SEEDS = [0, 1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stim", default=os.path.join(ROOT, "build", "ccl", "stim"))
    ap.add_argument("--out", default=os.path.join(ROOT, "build", "ccl", "mut"))
    ap.add_argument("--json", default=os.path.join(ROOT, "reports", "json", "ccl_mutation.json"))
    a = ap.parse_args()
    import run_ccl
    jobs = [(n, m, "-GMAX_W=64 -GMAX_H=64 -GMAX_LABELS=255", STIMS) for n, m in MUTANTS.items()] + \
           [(n, m, "-GMAX_W=256 -GMAX_H=160 -GMAX_LABELS=255", ["big_sat"]) for n, m in MUTANTS_BIG.items()]

    def one(job):
        name, (f, old, new), gparams, stims = job
        d = os.path.join(a.out, name)
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(os.path.join(d, "rtl"))
        for g in ("rtl/depth_threshold.sv", "rtl/ccl_blob.sv", "rtl/depth_ccl_chain.sv"):
            shutil.copy(os.path.join(ROOT, g), os.path.join(d, g))
        src = open(os.path.join(d, f)).read()
        assert src.count(old) == 1, f"{name}: pattern found {src.count(old)} times"
        open(os.path.join(d, f), "w").write(src.replace(old, new))
        b = subprocess.run(["verilator", "--cc", "--exe", "--build", "-j", "1", "--x-assign", "fast", "--x-initial",
                            "fast", "-Wno-fatal", "-Wno-lint", "-Wno-style", "-O1", "--top-module", "depth_ccl_chain"]
                           + gparams.split() + ["-Mdir", os.path.join(d, "obj"), "-o", "harness"]
                           + [os.path.join(d, "rtl", x) for x in ("depth_threshold.sv", "ccl_blob.sv", "depth_ccl_chain.sv")]
                           + [os.path.join(ROOT, "tb", "ccl", "harness.cpp")], capture_output=True, text=True)
        if b.returncode:
            return name, dict(file=f, detected=False, kill_type="build_error", err=b.stderr[-400:])
        t0 = time.time()
        runs = []
        for st in stims:
            for sd in SEEDS:
                try:
                    runs.append(run_ccl.run_one(os.path.join(d, "obj", "harness"), os.path.join(a.stim, st), sd, d))
                except Exception as e:   # noqa: BLE001  (timeout / crash counts as "other")
                    runs.append(dict(stim=st, seed=sd, rc=-1, mismatches=0, violations=-1, err=str(e)[-200:]))
        mis = sum(r["mismatches"] for r in runs)
        oth = sum(1 for r in runs if r["rc"] != 0 or r["violations"] != 0)
        r = dict(file=f, build=gparams, detected=bool(mis or oth),
                 kill_type="data" if mis else ("other" if oth else "survived"),
                 mismatched_records=mis, runs_with_violation_or_failure=oth,
                 killed_by_stims=sorted({r["stim"] for r in runs if r["mismatches"] or r["rc"]}),
                 secs=round(time.time() - t0, 1))
        print(f"{name:22s} {r['kill_type']:9s} mismatched records {mis:6d}  violation/failure runs {oth}", flush=True)
        return name, r

    import concurrent.futures as cf
    with cf.ThreadPoolExecutor(4) as ex:
        res = dict(ex.map(one, jobs))
    tot = len(res)
    killed = sum(r["detected"] for r in res.values())
    by_data = sum(r["kill_type"] == "data" for r in res.values())
    out = dict(generated_unix=time.time(), total=tot, killed=killed, killed_by_data=by_data, mutants=res,
               stims=STIMS, seeds=SEEDS)
    json.dump(out, open(a.json, "w"), indent=1)
    print(f"ccl mutants: {killed}/{tot} killed ({by_data} by data mismatch)")
    return 0 if killed == tot else 1


if __name__ == "__main__":
    sys.exit(main())
