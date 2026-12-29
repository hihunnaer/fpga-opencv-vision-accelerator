#!/usr/bin/env python3
"""Mutation check of the 4 bins/clk scan and the top-2 peak search against the bit-exact regression.

Each mutant is a one-line change of rtl/peak_unit4.sv, rtl/hist_unit4.sv or rtl/scan_gb14.sv. The
peak_unit4 / hist_unit4 mutants are built like the BPC_P = 4 regression harness (BPC_P = 4, TOP2_P = 1,
COATES_P = 0) and run on the t2_* + peaks_edges + ties_flat + log2b_sweep + back_to_back directed cases of
build/directed_x4; the gearbox mutants are built like the BPC_P = 1 / TOP2_P = 1 harness (COATES_P = 1) and
run on the same cases of build/directed_t2 (+ coates_rand). Seeds 0 and 1 (seed 1: input gaps and output
back-pressure). A mutant is killed by any depth/hist mismatch, checker violation, SIM_ASSERT failure or
harness failure. Writes reports/json/mutation_x4.json; part of `make verilator_x4`.

Kill classification (per run: case x seed): `clean_mismatch` = the harness completed with no checker violation
and its depth / hist output differs from the golden; `checker` = completed with checker violations; `aborted` =
no end-of-run stats ($fatal of a SIM_ASSERT, crash, timeout). A mutant's kill_type is "data" if at least one
completed run (not aborted) has depth / hist output that differs from the golden (classes.clean_mismatch counts
those without any checker violation; lost histogram increments also trip the harness's sum-of-bins check, so
the hazard mutants are data kills "with checker"), "failure" if only aborts / checker violations killed it.
Mutants not killed by data are rebuilt WITHOUT SIM_ASSERT / --assert and rerun (field no_assert) to show
whether their effect reaches the data.
usage: tb/verilator/mutate_x4.py [mutant ...]
"""
import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
W = os.path.join(ROOT, "build", "mutation_x4")
P4, H4, GB = "peak_unit4.sv", "hist_unit4.sv", "scan_gb14.sv"
EQUIV = set()
X4, T2 = "x4", "t2"
MUTS = {
    # lane compares non-strict: a tie across lanes picks the later lane (group maximum, prefix maxima, peak test)
    "p4_lane_tie": (X4, P4, "gt_n[4*i+j] = yp_q[j] > yp_q[i];", "gt_n[4*i+j] = yp_q[j] >= yp_q[i];"),
    # first maximum across groups: a later equal group maximum replaces the primary
    "p4_newmax_ge": (X4, P4, "assign newmax = t1_first || (t1_gy > y1);", "assign newmax = t1_first || (t1_gy >= y1);"),
    # left neighbour of bin 0 not zero (y[-1] = 0 padding). (yprev3 <= yp_q[3] would be equivalent: yp_q
    # then holds the previous pixel's pad group, which is all zero.)
    "p4_prev3": (X4, P4, "        yprev3 <= 27'd0;", "        yprev3 <= y4[3];"),
    # pad group not forced to 0 (y[B] = 0 padding): outer pre-add keeps the last group's bins
    # (the centre / inner pre-adds of the pad group read zero groups anyway)
    "p4_pad": (X4, P4, "s3[l] <= pad0 ? 17'd0 : {1'b0, w[l]}   + {1'b0, w[l+6]};", "s3[l] <= {1'b0, w[l]}   + {1'b0, w[l+6]};"),
    # FIR window off by one bin on the left
    "p4_window": (X4, P4, "for (int i = 0; i < 3; i++) w[i] = x_q[16*(i+1) +: 16];",
                  "for (int i = 0; i < 3; i++) w[i] = x_q[16*i +: 16];"),
    # only one flush group (no pad group: the last group is never processed)
    "p4_flush1": (X4, P4, "        fl_cnt  <= 2'd2;", "        fl_cnt  <= 2'd1;"),
    # top-2: left candidate taken from the whole previous prefix (ignores the guard)
    "t2_left_guard": (X4, P4, "left  <= t1_first ? '0 : pm[t1_gml];", "left  <= t1_first ? '0 : pm[3];"),
    # top-2: the group after the primary contributes all lanes (ignores the guard)
    "t2_right_guard": (X4, P4, "rsel    = nf ? t1_sfxg : t1_sfx0; ", "rsel    = t1_sfx0; "),
    # top-2: local peak test of lane 1 without its left condition (a rising flank becomes a peak)
    "t2_peak_left": (X4, P4, "cv[1] = gtf(sa_gt, 2'd0, 2'd1) && !gtf(sa_gt, 2'd1, 2'd2);", "cv[1] = !gtf(sa_gt, 2'd1, 2'd2);"),
    # top-2: last maximum instead of the first among equal candidates
    "t2_better_ge": (X4, P4, "(b[R_Y +: 27] > a[R_Y +: 27])", "(b[R_Y +: 27] >= a[R_Y +: 27])"),
    # top-2: TLAST also on the primary word of a top-2 pixel
    "t2_tlast": (X4, P4, "o_word <= {1'b0, g_eol && !g_t2, g_sof,", "o_word <= {1'b0, g_eol, g_sof,"),
    # top-2: depth2 not zeroed when no second peak exists (the not-found record is all zero, so conf2 would
    # be 0 anyway, but depth2 = clamp(OFF))
    "t2_found": (X4, P4, "g_found ? h_depth : 16'd0", "h_depth"),
    # top-2: credit of one output word for a two-word pixel
    "t2_credit": (X4, P4, "(fl_cnt == 2'd0) && (t2_in ? cr2_q : cr1_q);", "(fl_cnt == 2'd0) && cr1_q;"),
    # debug serialiser accepts a group while busy (bins lost)
    "p4_hs_ready": (X4, P4, "assign hs_ready      = !hs_v;", "assign hs_ready      = 1'b1;"),
    # hist_unit4: RMW base read from lane 0 of the bank instead of the photon's lane
    "h4_lane": (X4, H4, "assign s1_sel = {s1_bk, s1_bin[1:0]};", "assign s1_sel = {s1_bk, 2'b00};"),
    # hist_unit4: last group of a scan off by a factor of two
    "h4_gmask": (X4, H4, "one = {{GW{1'b0}}, 1'b1} << (l - 4'd2);", "one = {{GW{1'b0}}, 1'b1} << (l - 4'd3);"),
    # hist_unit4: the scan does not clear the bins (stale counts two pixels later)
    "h4_noclear": (X4, H4, "assign we  = init_q || sel || clr[b];", "assign we  = init_q || sel;"),
    # hist_unit4: H1 forwarding off (distance-1 same-bin photons lose an increment)
    "h4_h1": (X4, H4, "assign h1     = w1_v && (w1_bk == s2_bk) && (w1_bin == s2_bin);", "assign h1     = 1'b0;"),
    # hist_unit4: H2 forwarding off (distance-2 same-bin photons read during the write)
    "h4_h2": (X4, H4, "assign h2     = w2_v && (w2_bk == s2_bk) && (w2_bin == s2_bin);", "assign h2     = 1'b0;"),
    # hist_unit4: bank id dropped from the H1 compare (H4: a previous pixel's write forwarded into the new pixel)
    "h4_bank_h1": (X4, H4, "assign h1     = w1_v && (w1_bk == s2_bk) && (w1_bin == s2_bin);",
                   "assign h1     = w1_v && (w1_bin == s2_bin);"),
    # hist_unit4: bank id dropped from the H2 compare
    "h4_bank_h2": (X4, H4, "assign h2     = w2_v && (w2_bk == s2_bk) && (w2_bin == s2_bin);",
                   "assign h2     = w2_v && (w2_bin == s2_bin);"),
    # hist_unit4: scan of a retired bank starts before its last photons are written (H5 drain check off)
    "h4_drain": (X4, H4, "assign drain_ok = !(s1_v && (s1_bk != act)) && !(s2_v && (s2_bk != act));",
                 "assign drain_ok = 1'b1;"),
    # gearbox: group first flag from the last lane (peak_unit4 starts a scan from its own fe_busy, not from
    # sc_first, so this is visible only to the SIM_ASSERT check: a failure kill, survives without assertions)
    "gb_first": (T2, GB, "if (lane == 2'd0) asm_first <= in_first;", "asm_first <= in_first;"),
    # gearbox: accepts input while the full output group is stalled (overwrites it)
    "gb_ready": (T2, GB, "assign in_ready = !complete || !out_valid || out_ready;", "assign in_ready = 1'b1;"),
    # gearbox: lane order of a group reversed
    "gb_lanes": (T2, GB, "out_data  <= {in_data, asm_q};", "out_data  <= {asm_q, in_data};"),
}
CFG = {X4: (["-GCOATES_P=0", "-GBPC_P=4", "-GTOP2_P=1"], "-DCOATES_P=0 -DBPC_P=4 -DTOP2_P=1", "directed_x4"),
       T2: (["-GCOATES_P=1", "-GBPC_P=1", "-GTOP2_P=1"], "-DCOATES_P=1 -DBPC_P=1 -DTOP2_P=1", "directed_t2")}
CASES = ("t2_corners", "t2_toggle", "t2_short", "t2_rand", "peaks_edges", "ties_flat", "log2b_sweep", "back_to_back",
         "rmw_patterns", "h4_hazards", "coates_rand")


def build(d, gs, ds, srcs, asserts):
    obj = os.path.join(d, "obj" if asserts else "obj_noassert")
    r = subprocess.run(["verilator", "--cc", "--exe", "--build", "-j", "4", "-O1", "--x-assign", "fast",
                        "--x-initial", "fast", "-Wno-fatal", "-Wno-lint", "-Wno-style", "--top-module", "dtof_top",
                        "-GLOG2B_P=10"] + gs + ["-CFLAGS", ds] + (["-DSIM_ASSERT", "--assert"] if asserts else [])
                       + ["-Mdir", obj, "-o", "harness"] + srcs, capture_output=True, text=True)
    return None if r.returncode else os.path.join(obj, "harness")


def run_cases(d, tag, harness, dsrc, man, keep):
    """Runs the kept directed cases (seeds 0, 1) and classifies every run (see the module doc)."""
    dd = os.path.join(d, "directed_" + tag)
    shutil.rmtree(dd, ignore_errors=True)
    os.makedirs(dd)
    for c in keep:
        for ext in (".evt", ".regs", ".exp", ".hexp"):
            shutil.copy(os.path.join(dsrc, c["name"] + ext), os.path.join(dd, c["name"] + ext))
    json.dump(dict(man, cases=keep), open(os.path.join(dd, "manifest.json"), "w"))
    subprocess.run([sys.executable, os.path.join(ROOT, "tb", "verilator", "run_regress.py"), "--harness", harness,
                    "--data", os.path.join(ROOT, "build", "data"), "--directed", dd, "--only-set", "directed",
                    "--seeds", "0,1", "--report", os.path.join(d, f"r_{tag}.md"), "--json",
                    os.path.join(d, f"r_{tag}.json")], capture_output=True, text=True)
    j = json.load(open(os.path.join(d, f"r_{tag}.json")))
    cls = dict(runs=0, clean_mismatch=0, mismatch_with_checker=0, checker_only=0, aborted=0, ok=0)

    def rd(p):
        return open(p, "rb").read() if os.path.exists(p) else None
    for c in keep:
        b = os.path.join(dd, c["name"])
        for sd in (0, 1):
            cls["runs"] += 1
            st = rd(f"{b}.s{sd}.json")
            if st is None:
                cls["aborted"] += 1
                continue
            viol = int(json.loads(st).get("violations", 0))
            diff = rd(f"{b}.s{sd}.out") != rd(b + ".exp") or rd(f"{b}.s{sd}.hout") != rd(b + ".hexp")
            if diff and viol == 0:
                cls["clean_mismatch"] += 1
            elif diff:
                cls["mismatch_with_checker"] += 1
            elif viol:
                cls["checker_only"] += 1
            else:
                cls["ok"] += 1
    kt = ("data" if (cls["clean_mismatch"] or cls["mismatch_with_checker"])
          else "failure" if (cls["aborted"] or cls["checker_only"]) else "survived")
    return dict(detected=not j["pass"], kill_type=kt, runs=j["runs"], mismatches=j["mismatches"],
                violations=j["violations"], harness_failures=j["harness_failures"], classes=cls)


def main():
    names = sys.argv[1:] or list(MUTS)
    res = {}
    for n in names:
        cfg, f, a, b = MUTS[n]
        gs, ds, dname = CFG[cfg]
        dsrc = os.path.join(ROOT, "build", dname)
        man = json.load(open(os.path.join(dsrc, "manifest.json")))
        if man.get("top2_p") != 1:
            sys.exit(f"build/{dname} is not a top2_p = 1 directed set (run make top2_data)")
        keep = [c for c in man["cases"] if c["name"] in CASES and (cfg == T2 or c["name"] != "coates_rand")]
        d = os.path.join(W, n)
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(os.path.join(d, "rtl"))
        for x in os.listdir(os.path.join(ROOT, "rtl")):
            if x.endswith(".sv"):
                shutil.copy(os.path.join(ROOT, "rtl", x), os.path.join(d, "rtl", x))
        s = open(os.path.join(d, "rtl", f)).read()
        if s.count(a) != 1:
            sys.exit(f"mutant {n}: pattern found {s.count(a)} times in {f} (must be exactly 1)")
        open(os.path.join(d, "rtl", f), "w").write(s.replace(a, b))
        srcs = sorted(os.path.join(d, "rtl", x) for x in os.listdir(os.path.join(d, "rtl"))) + [
            os.path.join(ROOT, "tb", "verilator", "dtof_chk.sv"), os.path.join(ROOT, "tb", "verilator", "harness.cpp")]
        h = build(d, gs, ds, srcs, True)
        if h is None:
            res[n] = "BUILD FAIL"
            print(n, "build fail")
            continue
        res[n] = dict(file=f, build=cfg, equivalent=n in EQUIV, **run_cases(d, "assert", h, dsrc, man, keep))
        if res[n]["kill_type"] != "data":
            h2 = build(d, gs, ds, srcs, False)
            res[n]["no_assert"] = run_cases(d, "noassert", h2, dsrc, man, keep) if h2 else "BUILD FAIL"
        print(n, {k: res[n][k] for k in ("detected", "kill_type", "classes")},
              res[n].get("no_assert", {}).get("kill_type", "") if isinstance(res[n].get("no_assert"), dict) else "",
              flush=True)
    out = os.path.join(ROOT, "reports", "json", "mutation_x4.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    ok = [v for v in res.values() if isinstance(v, dict)]
    json.dump(dict(mutants=res, cases=list(CASES), seeds=[0, 1],
                   killed=sum(1 for v in ok if v["detected"]), total=len(res),
                   killed_by_data=sum(1 for v in ok if v["detected"] and v["kill_type"] == "data"),
                   killed_by_clean_data=sum(1 for v in ok if v["detected"] and v["classes"]["clean_mismatch"] > 0),
                   killed_by_failure_only=sum(1 for v in ok if v["detected"] and v["kill_type"] == "failure"),
                   data_kill_without_asserts=sorted(k for k, v in res.items() if isinstance(v, dict)
                                                    and isinstance(v.get("no_assert"), dict)
                                                    and v["no_assert"]["kill_type"] == "data"),
                   equivalent=sorted(EQUIV & set(res))), open(out, "w"), indent=1)
    bad = [k for k, v in res.items() if not isinstance(v, dict) or (not v["detected"] and k not in EQUIV)]
    print("4 bins/clk + top-2 mutation: survivors (non-equivalent):", bad or "none")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
