"""Aggregate every report into reports/summary.json and fail (exit 1) if any gate fails."""
import json
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from scripts.rtl_hash import rtl_sha256  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
R = os.path.join(ROOT, "reports")


def load(p):
    p = os.path.join(R, p)
    return json.load(open(p)) if os.path.exists(p) else None


def main():
    s = {}
    gates = {}
    g = load("golden_check.json")
    gates["golden_vs_naive_0_mismatch"] = bool(g and g["golden_vs_naive_mismatch"] == 0 and g["golden_vs_naive_frames"] >= 50)
    gates["gray_matches_cv2"] = bool(g and g["gray_vs_cv2_mismatch"] == 0)
    gates["median_matches_cv2"] = bool(g and g["median_vs_cv2_mismatch"] == 0)
    s["golden_check"] = g
    for name, need in [("random_d16", 100), ("motorcycle_d64", 8), ("procedural_d64", 10), ("errors_d16", 6),
                       ("regs_d16", 1), ("corners", 6)]:
        d = load(f"sim/{name}.json")
        sm = d["summary"] if d else None
        s[name] = sm
        ok = bool(sm and sm["all_pass"] and sm["pixel_mismatches"] == 0 and sm["shadow_violations"] == 0)
        if name in ("random_d16", "procedural_d64"):
            ok = ok and sm["frames"] >= need
        if name in ("errors_d16", "corners"):
            ok = ok and sm["jobs"] >= need
        if name == "motorcycle_d64":     # 6 scenarios (incl. median on) + 2 back-to-back frames
            ok = ok and sm["frames"] >= need and sm["jobs"] >= 7
        gates[f"sim_{name}"] = ok
    # stretch features and the II=2 build (bit-exact against the golden, like the MVP suites)
    for name, need in [("stretch", 10), ("random_d16_ii2", 100), ("errors_d16_ii2", 6), ("regs_d16_ii2", 1),
                       ("stretch_ii2", 10)]:
        d = load(f"sim/{name}.json")
        sm = d["summary"] if d else None
        s[name] = sm
        gates[f"sim_{name}"] = bool(sm and sm["all_pass"] and sm["pixel_mismatches"] == 0 and sm["shadow_violations"] == 0
                                    and (sm["frames"] >= need if name.startswith("random") else sm["jobs"] >= (need if name.startswith("stretch") else 1)))
    # stretch 5: census 7x7 and D = 128 builds
    for name, need in [("random_d16_c7", 100), ("errors_d16_c7", 6), ("motorcycle_d64_c7", 8),
                       ("bigd_d128", 9), ("bigd_d128_c7", 9)]:
        d = load(f"sim/{name}.json")
        sm = d["summary"] if d else None
        s[name] = sm
        gates[f"sim_{name}"] = bool(sm and sm["all_pass"] and sm["pixel_mismatches"] == 0 and sm["shadow_violations"] == 0
                                    and (sm["frames"] >= need if not name.startswith("errors") else sm["jobs"] >= need))
    s5 = load("stretch5_quality.json")
    s["stretch5_quality"] = s5 and s5["rows"]
    gates["stretch5_rtl_equals_golden"] = bool(s5 and s5["all_rtl_equal_golden"])
    st = load("stretch_quality.json")
    s["stretch_quality"] = st and st["rows"]
    gates["stretch_rtl_equals_golden"] = bool(st and st["all_rtl_equal"])
    cov = load("coverage/line_coverage.json")
    rc = load("sim/random_d16_cov.json")
    s["line_coverage"] = cov and dict(pct=cov["line_coverage_pct"], found=cov["lines_found"], hit=cov["lines_hit"])
    gates["line_coverage_ge_95"] = bool(cov and cov["line_coverage_pct"] >= 95.0)
    bins = rc["summary"]["bins"] if rc else None
    s["functional_bins"] = bins
    gates["functional_bins_hit"] = bool(bins and bins["wta_tie_pixels"] > 0 and bins["x_lt_d_pixels_checked_raw"] > 0
                                        and len(bins["p1p2_extremes_hit"]) == 2 and bins["min_width"] == 16
                                        and bins["max_width"] == 1024 and len(bins["profiles"]) >= 8)
    c = load("cocotb.json")
    s["cocotb"] = c and dict(passed=c.get("passed"), failures=c.get("failures"), tap_totals=c.get("tap_totals"))
    gates["cocotb_taps"] = bool(c and c.get("passed") and not c.get("failures"))
    f = load("formal.json")
    s["formal"] = f
    import glob as _g
    import hashlib as _h
    cur = {os.path.basename(p): _h.sha256(open(p, "rb").read()).hexdigest()
           for p in _g.glob(os.path.join(ROOT, "rtl", "*.sv")) + _g.glob(os.path.join(ROOT, "rtl", "*.svh"))}
    formal_fresh = bool(f) and all(cur.get(k) == v for k, v in f.get("rtl_files_sha256", {}).items()) \
        and set(f.get("rtl_files_sha256", {})) >= {k for k in cur if k != "pnr_wrapper.sv"}
    # The required proofs and their expected outcomes are fixed here, independently of
    # formal/run_formal.sh, so reclassifying or dropping an entry there cannot keep the gate green.
    REQUIRED_FORMAL = {
        "bound_h_d8": "PASS", "bound_h_d4": "PASS", "bound_h_d4_eq": "PASS", "bound_h_d8_eq_kind": "PASS",
        "bound_h_neg": "FAIL", "bound_diag_d4_t": "PASS", "bound_diag_d8_t": "PASS", "bound_diag_d8_tl": "PASS",
        "bound_diag_d8_tr": "PASS", "bound_diag_neg": "FAIL", "bound_s": "PASS", "bound_s_pdr": "PASS",
        "bound_s_neg": "FAIL", "wta_miter_re2_bmc": "PASS", "wta_miter_re0_bmc": "PASS",
        "wta_miter_re2_prove": "PASS", "wta_miter_re0_prove": "PASS", "wta_miter_neg": "FAIL",
        "axis_tready_comb": "PASS", "axis_props_cover_abs": "PASS", "axis_props_bmc_abs": "PASS",
        "axis_props_prove": "PASS", "axis_props_neg_skid": "FAIL"}
    got = {x["name"]: x.get("status") for x in (f or {}).get("proofs", [])}
    formal_set_ok = all(got.get(k) == v for k, v in REQUIRED_FORMAL.items())
    fcur = {os.path.basename(p): _h.sha256(open(p, "rb").read()).hexdigest()
            for p in sorted(_g.glob(os.path.join(ROOT, "formal", "*.sv")) + _g.glob(os.path.join(ROOT, "formal", "*.sby"))
                            + _g.glob(os.path.join(ROOT, "formal", "*.ys")) + [os.path.join(ROOT, "formal", "run_formal.sh")])}
    harness_fresh = bool(f) and f.get("formal_files_sha256") == fcur
    s["formal_required_status"] = {k: got.get(k) for k in REQUIRED_FORMAL}
    gates["formal"] = bool(f and formal_set_ok and harness_fresh and f.get("all_required_ok") is True and not f.get("partial_run")
                           and not f.get("missing_required") and formal_fresh
                           and sum(1 for x in f.get("proofs", []) if x.get("required")) >= 5)
    q = load("quality.json")
    s["quality_gates"] = q and q["gates"]
    qfile = os.path.join(R, "quality.json")
    npys = [os.path.join(ROOT, "build", "rtl_out", n) for n in os.listdir(os.path.join(ROOT, "build", "rtl_out"))] \
        if os.path.isdir(os.path.join(ROOT, "build", "rtl_out")) else []
    fresh = bool(npys) and os.path.getmtime(qfile) >= max(os.path.getmtime(n) for n in npys)
    gates["quality_and_radiometric"] = bool(q and q["gates"]["all_pass"] and "rtl_out" in q["rtl_source"] and fresh)
    m = load("mutation.json")
    s["mutation"] = m and dict(mutants=m["mutants"], caught=m["caught"])
    gates["mutants_all_caught"] = bool(m and m["caught"] == m["mutants"] and m.get("control_passes"))
    lint = open(os.path.join(R, "lint.txt")).read() if os.path.exists(os.path.join(R, "lint.txt")) else ""
    gates["lint_clean"] = bool(lint) and "WARNINGS" not in lint and "FAILED" not in lint
    p = load("ppa.json")
    s["ppa"] = p and p["rows"]
    gates["ppa_gate_20mhz_3_seeds"] = bool(p and p["rows"][0]["gate_all_seeds_met"] and p["rows"][0]["seeds"] == 3)
    # stretch 1: II=2 must meet 50 MHz on 3 seeds without --timing-allow-fail
    ii2 = [r for r in (p["rows"] if p else []) if r.get("variant") == "ii2"]
    gates["ppa_ii2_gate_50mhz_3_seeds"] = bool(ii2 and ii2[0]["gate_all_seeds_met"] and ii2[0]["seeds"] == 3
                                               and float(os.environ.get("II2_GATE_MHZ", "50")) >= 50.0)
    gates["ppa_matches_current_rtl"] = bool(p and p.get("rtl_sha256_all_runs") == rtl_sha256())
    gates["ppa_no_dsp_dp16kd_le_80"] = bool(p and p["rows"][0]["mult"] == 0 and p["rows"][0]["dp16kd"] <= 80)
    gates["bitstream"] = bool(p and p["bitstream"]["exists"])
    # ---- v2.0: rectification ----
    rg = load("rectify_golden.json")
    s["rectify_golden"] = rg
    gates["v2_golden_remap_equals_cv2"] = bool(rg and rg["images"] >= 20 and rg["mismatch_cv_dense_map"] == 0
                                               and rg["mismatch_hw_map"] == 0 and rg["mismatch_random_map"] == 0
                                               and rg["cv2"].startswith(rg["cv2_pinned"]))
    gates["v2_map_error_le_1_8_px"] = bool(rg and all(r["max_err_32nds"] <= 4 for r in rg["map_error"] if r["cell"] == 16))
    for name, need in [("rect_random", 20), ("rect_variants", 20), ("rect_miss", 16), ("rect_errors", 27), ("rect_regs", 1), ("rect_limits", 7), ("rect_fuzz", 500),
                       ("rect_full", 20), ("rect_motorcycle", 6)]:
        d = load(f"sim/{name}.json")
        sm = d["summary"] if d else None
        s[name] = sm
        gates[f"v2_sim_{name}"] = bool(sm and sm["all_pass"] and sm["pixel_mismatches"] == 0 and sm["shadow_violations"] == 0
                                       and sm["shadow_reads"] > 0 and sm["frames"] >= need)
    rq = load("rectify_quality.json")
    s["rectify_quality"] = rq
    gates["v2_rtl_disparity_equals_golden"] = bool(rq and rq["pass"])
    gates["v2_rectification_needed_and_works"] = bool(rq and rq["bad2"]["rtl_rectified"]["main"]
                                                      < 0.25 * rq["bad2"]["unrectified"]["best_constant_shift"])
    # full rate: measured frame period == W (H + Dn + 1) + 2 H (741 x 500, Dn = 15), a few clocks of latency allowed
    rm = load("sim/rect_motorcycle.json")
    per = [r["frame_period_clocks"] for r in rm["runs"] if "frame_period_clocks" in r] if rm else []
    gates["v2_frame_period"] = bool(per and 0 <= per[0] - (741 * (500 + 15 + 1) + 2 * 500) <= 8)
    mr = load("mutation_rect.json")
    gates["v2_mutants_all_caught"] = bool(mr and mr["control_passes"] and mr["mutants"] >= 20 and mr["caught"] == mr["mutants"])
    rcv = load("coverage/rect_coverage.json")
    gates["v2_line_coverage_ge_95"] = bool(rcv and rcv["line_coverage_pct"] >= 95.0)
    pv = {r["variant"]: r for r in (p["rows"] if p else [])}
    gates["v2_ppa_rect_20mhz_3_seeds"] = bool("rect" in pv and pv["rect"]["gate_all_seeds_met"] and pv["rect"]["seeds"] == 3)
    gates["v2_ebr_equals_derivation"] = bool("rect" in pv and pv["rect"]["dp16kd"] - p["rows"][0]["dp16kd"] == 2 * (16 + 4))
    gates["v2_bitstream"] = bool(p and p.get("bitstream_rect", {}).get("exists"))
    s["rtl_sha256"] = rtl_sha256()
    # every simulation / evaluation report must come from the current RTL, not from an earlier run
    cur_sha = rtl_sha256()
    stale = [k for k, v in s.items() if isinstance(v, dict) and "pixels_checked" in v and v.get("rtl_sha256") != cur_sha]
    stale += [n for n, d in (("rectify_quality", rq), ("mutation_rect", mr), ("rect_coverage", rcv)) if not d or d.get("rtl_sha256") != cur_sha]
    s["stale_reports"] = stale
    gates["reports_match_current_rtl"] = not stale
    s["gates"] = gates
    s["all_pass"] = all(gates.values())
    json.dump(s, open(os.path.join(R, "summary.json"), "w"), indent=1)
    for k, v in gates.items():
        print(f"{'PASS' if v else 'FAIL'}  {k}")
    print("ALL PASS" if s["all_pass"] else "SOME GATES FAILED")
    sys.exit(0 if s["all_pass"] else 1)


if __name__ == "__main__":
    main()
