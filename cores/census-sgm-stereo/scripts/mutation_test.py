"""Mutation test: plant known bugs in a copy of the RTL and check the regression catches each one.

Guards against a false pass (a testbench that compares nothing, or a golden that is
wrong in the same way as the RTL). Each mutant is built at D=16 and run on a short
random job; every mutant must FAIL. Writes reports/mutation.json.
"""
import json
import os
import shutil
import subprocess
import sys

import numpy as np

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
import scripts.run_rtl as rr  # noqa: E402

MUTANTS = [
    ("wta_tie_high_index", "argmin_tree.sv", "(b[W-1:0] < a[W-1:0]) ? b : a", "(b[W-1:0] <= a[W-1:0]) ? b : a"),
    ("census_le", "census5x5.sv", "cnew[bitp] = (nb < ctr);", "cnew[bitp] = (nb <= ctr);"),
    ("cost_x_le_d", "cost_unit.sv", "(x < d) ? 5'd24 : pc", "(x <= d) ? 5'd24 : pc"),
    ("no_tl_restart", "path_diag.sv", "((DX < 0) && (xb == 11'd0)) ||", "1'b0 ||"),
    ("no_tr_restart", "path_diag.sv", "((DX > 0) && (xb == W - 11'd1));", "1'b0;"),
    ("p1_p2_swapped_diag", "path_diag.sv", "mq, p1, p2);", "mq, p2, p1);"),
    ("h_p2_replaced_by_p1", "path_h.sv", "{4'd0, c} + {3'd0, p2}", "{4'd0, c} + {3'd0, p1}"),
    ("h_lp1_off_by_one", "path_h.sv", "{1'b0, lnew[d*6 +: 6]} + {1'b0, p1}", "{1'b0, lnew[d*6 +: 6]} + {1'b0, p1} + 7'd1"),
    ("median_stage_b_skip_swap", "median3x3.sv", "            if (p4 > p2) begin t = p4; p4 = p2; p2 = t; end\n            med9_b = p4;", "            med9_b = p4;"),
    ("h_no_restart", "sgm_core.sv", ".restart(xb == 11'd0)", ".restart(1'b0)"),
    ("median_no_bottom_clamp", "median3x3.sv", "jnew[5:4] = (y_in == $signed({1'b0, H})) ? 2'd1 : 2'd0;", "jnew[5:4] = 2'd0;"),
    ("median_no_top_clamp", "median3x3.sv", "jnew[1:0] = (y_in == 13'sd1) ? 2'd1 : 2'd2;", "jnew[1:0] = 2'd2;"),
    ("census_no_right_clamp", "census5x5.sv", "wc[4*40 +: 40] = sf2[3] ? s2 : sf2[2] ? s1 : s0;", "wc[4*40 +: 40] = sf2[3] ? s2 : s0;"),
    ("median_flag_wrong", "median3x3.sv", "sf0 <= {(x0 == W - 11'd1), (x0 == 11'd0)};", "sf0 <= {(x0 == W - 11'd2), (x0 == 11'd0)};"),
    ("rowbuf_write_wrong_addr", "path_diag.sv", "assign waddr = xc[AW-1:0];", "assign waddr = xc[AW-1:0] + 1'b1;"),
    ("inval_off_by_one", "sgm_top.sv", "({21'd0, x_m} < D)", "({21'd0, x_m} <= D)"),
    ("skid_drop_second", "sgm_top.sv", "else e1 <= push_d;", "else e1 <= e1;"),
    ("census_bottom_clamp_only_tall", "census5x5.sv", "wire b0 = (yc == $signed(hc0)), b1 = (yc == $signed(hc1));",
     "wire b0 = (yc == $signed(hc0)) && (H > 12'd7), b1 = (yc == $signed(hc1)) && (H > 12'd7);"),
    ("census_top_clamp_row1_wrong", "census5x5.sv", "jnew[0*3 +: 3] = t0 ? 3'd2 : t1 ? 3'd3 : 3'd4;",
     "jnew[0*3 +: 3] = t0 ? 3'd2 : t1 ? 3'd4 : 3'd4;"),
    ("short_line_check_skips_first_pixel", "frame_guard.sv", "wire e_short = pix_tick && tlast_now && !last_col;",
     "wire e_short = run_tick && tlast_now && !last_col;"),
    ("p2_clamp_off_by_one", "axil_regs.sv", "if (wd > 39) p2 <= 6'd39;", "if (wd > 40) p2 <= 6'd39;"),
    # stretch RTL (LRU=1 SUBPIX=1 build, frames with LR / uniqueness / sub-pixel on)
    ("lr_diff_off_by_one", "post_wta.sv", "({8'd0, diff} > {{(DB+6){1'b0}}, lr_thr})", "({8'd0, diff} > {{(DB+6){1'b0}}, lr_thr} + 1)", ("-GLRU=1", "-GSUBPIX=1")),
    ("lr_no_row_mask", "post_wta.sv", "if ((k <= x_d) && (S_d[k*8 +: 8] < acc[k-1][DB +: 8]))", "if ((S_d[k*8 +: 8] < acc[k-1][DB +: 8]))", ("-GLRU=1", "-GSUBPIX=1")),
    ("lr_tie_high", "post_wta.sv", "(S_d[k*8 +: 8] < acc[k-1][DB +: 8])", "(S_d[k*8 +: 8] <= acc[k-1][DB +: 8])", ("-GLRU=1", "-GSUBPIX=1")),
    ("uniq_le", "post_wta.sv", "(lhs < rhs)", "(lhs <= rhs)", ("-GLRU=1", "-GSUBPIX=1")),
    ("uniq_adjacent_not_excluded", "post_wta.sv", "((d > disp_e + 1) || (d + 1 < disp_e))", "((d > disp_e) || (d < disp_e))", ("-GLRU=1", "-GSUBPIX=1")),
    ("subpix_round_down", "post_wta.sv", "num32 <= $signed({3'd0, a1, 5'd0}) - $signed({3'd0, b1, 5'd0}) + $signed({5'd0, den});",
     "num32 <= $signed({3'd0, a1, 5'd0}) - $signed({3'd0, b1, 5'd0});", ("-GLRU=1", "-GSUBPIX=1")),
    ("median_flag_dropped", "median3x3.sv", "cf0 <= cflag; cf1 <= cf0;", "cf0 <= 1'b0; cf1 <= cf0;", ("-GLRU=1", "-GSUBPIX=1")),
    # II=2 build
    ("ii2_cp2_uses_p1", "path_h.sv", "{2'd0, c} + {1'b0, p2}", "{2'd0, c} + {1'b0, p1}", ("-GII=2",)),
    ("ii2_min_before_p1_wrong_side", "path_h.sv", "assign lohi = {1'b0, ((hi < lo) ? hi : lo)} + {1'b0, p1};",
     "assign lohi = {1'b0, ((hi < lo) ? lo : hi)} + {1'b0, p1};", ("-GII=2",)),
    ("ii2_uc_from_tick_cycle", "path_h.sv", "if (ce_b) begin\n                    uc  <= ucnew;",
     "if (ce) begin\n                    uc  <= ucnew;", ("-GII=2",)),
    ("ii2_diag_captured_on_tick", "path_diag.sv", "always @(posedge clk) if (ce_b) begin\n                lqr <= lq;",
     "always @(posedge clk) if (ce) begin\n                lqr <= lq;", ("-GII=2",)),
    ("ii2_diag_p2_not_added", "path_diag.sv", "mpr <= {1'b0, mq} + {1'b0, p2};", "mpr <= {1'b0, mq} + {1'b0, p1};", ("-GII=2",)),
    ("ii2_median_split_ctr_skew", "median3x3.sv", "ctr_q <= ctr_a; cf_q <= cfa;", "ctr_q <= s1[1*DB +: DB]; cf_q <= cfa;",
     ("-GII=2",)),
    ("c7_cost_round_up", "cost_unit.sv", "(CB == 48) ? pcf[5:1]", "(CB == 48) ? (pcf[5:1] + {4'd0, pcf[0]})",
     ("-GCENSUS_R=3",)),
    ("c7_right_clamp_off_by_one", "census_win.sv", "if (k < e && sf[R][R + k]) wc[kx] = s[R - k];",
     "if (k + 1 < e && sf[R][R + k]) wc[kx] = s[R - k];", ("-GCENSUS_R=3",)),
    ("c7_left_clamp_missing", "census_win.sv", "if (k < -e && sf[R][k]) wc[kx] = s[R + k];",
     "if (k < -e - 1 && sf[R][k]) wc[kx] = s[R + k];", ("-GCENSUS_R=3",)),
    ("c7_flush_live_one_row_short", "frame_guard.sv", "CENSUS_R[12:0] + 13'd1", "CENSUS_R[12:0]", ("-GCENSUS_R=3",)),
    ("flush_ticks_always_live", "frame_guard.sv",
     "assign t_live = !((st == S_FLUSH) && (yi >= $signed({1'b0, H}) + $signed(LIVE_ROWS)));", "assign t_live = 1'b1;"),
]


# Mutants that are (nearly) equivalent by construction: reported, not counted in the gate.
NEAR_EQUIVALENT = {
    "lr_no_row_mask": ("Removing the same-row mask lets a right-view entry of the previous row take candidates "
                       "(S(x,k), k) with k > x from the next row. For k > x the cost is C = 24 on every path, so "
                       "S >= 4*24 = 96, and it only wins if the previous row's partial minimum is above 96. "
                       "No such case occurred in any test frame or on Motorcycle; the mask is kept because the "
                       "golden definition (xr + d < W) requires it."),
}


def rng2():
    return np.random.default_rng(1234)


def main():
    out_json = os.path.join(ROOT, "reports", "mutation.json")
    if os.path.exists(out_json):
        os.remove(out_json)          # never leave a stale result behind if this run crashes
    rng = np.random.default_rng(11)
    frames = []
    # A 1024-wide frame first: it fills row-buffer address 1023, which is what TL reads at
    # x = 0 (address x-1 wraps). With a zero-initialised RAM the missing TL restart would
    # be masked (a zero previous-row word makes the step return exactly C).
    l, r = rr.textured(rng, 6, 1024, 16)
    frames.append((l, r, 4, 24, False, False))
    for i in range(8):
        h, w = 6 + 4 * i, int(rng.integers(16, 60))      # heights grow frame to frame
        l, r = rr.textured(rng, h, w, 16)
        frames.append((l, r, int(rng.integers(0, 64)), int(rng.integers(0, 40)), i % 3 != 2, bool(i % 3 != 0)))
    results = []
    base_rtl = os.path.join(ROOT, "rtl")
    for m in [("control_unmutated", "sgm_top.sv", "", ""), ("control_unmutated_lru_subpix", "sgm_top.sv", "", "", ("-GLRU=1", "-GSUBPIX=1")),
              ("control_unmutated_ii2", "sgm_top.sv", "", "", ("-GII=2",)),
              ("control_unmutated_c7", "sgm_top.sv", "", "", ("-GCENSUS_R=3",))] + MUTANTS:
        name, fn, a, b = m[:4]
        extra = list(m[4]) if len(m) > 4 else []
        stretch = "-GLRU=1" in extra
        rr.GOLDEN_KW.clear()
        if "-GCENSUS_R=3" in extra:
            rr.GOLDEN_KW["census_radius"] = 3
        mdir = os.path.join(ROOT, "build", "mut", name)
        shutil.rmtree(mdir, ignore_errors=True)
        shutil.copytree(base_rtl, os.path.join(mdir, "rtl"))
        p = os.path.join(mdir, "rtl", fn)
        s = open(p).read()
        assert a in s, (name, a)
        if a:
            open(p, "w").write(s.replace(a, b, 1))
        srcs = [os.path.join(mdir, "rtl", f) for f in rr.RTL_FILES]
        bd = os.path.join(mdir, "obj")
        cmd = ["verilator", "--cc", "--exe", "--build", "-O1", "--x-assign", "fast", "--x-initial", "fast",
               "-Wno-fatal", "-Wno-lint", "-DSIM_ASSERT", "-GD=16", "-GPATHS=4"] + extra + ["--top-module", "sgm_top",
               "-I" + os.path.join(mdir, "rtl"), "--Mdir", bd, "-j", "4"] + srcs + [
               os.path.join(ROOT, "tb/verilator/rowbuf_shadow.sv"), os.path.join(ROOT, "tb/verilator/tb_main.cpp")]
        b_ok = subprocess.run(cmd, capture_output=True, text=True).returncode == 0
        if not b_ok:
            raise SystemExit(f"mutant {name} failed to build: fix the mutation, a build failure is not a catch")
        if b_ok:
            job = rr.Job(5, rr.PROFILES[2])
            for fi, (l, r, P1, P2, med, inv) in enumerate(frames):
                if stretch:
                    job.frame(l, r, P1, P2, med, inv, 16, 4, lr_thr=[1, 0, 2, None][fi % 4], uniq=[10, 0, 25, 5][fi % 4],
                              subpix=True, lru_hw=True)
                else:
                    job.frame(l, r, P1, P2, med, inv, 16, 4)
            if stretch:
                # directed frame for the right-view row mask: uncorrelated left/right noise with the
                # largest penalties makes the right-edge pixel's single d=0 candidate expensive (S > 96),
                # so a candidate leaking in from the next row (d > x, C = 24, S >= 96) would win
                # (seed found by an offline search: 5 left pixels reference a right-view entry that changes)
                nrng = np.random.default_rng(0)
                nh, nw = int(nrng.integers(4, 14)), int(nrng.integers(16, 30))
                ln = nrng.integers(0, 256, size=(nh, nw), dtype=np.uint8)
                rn = nrng.integers(0, 256, size=(nh, nw), dtype=np.uint8)
                job.frame(ln, rn, 63, 39, False, False, 16, 4, lr_thr=0, uniq=0, subpix=True, lru_hw=True)
            # a short frame (H = 3) and an injected error: SOF + TLAST on the very first pixel
            l, r = rr.textured(rng2(), 3, 20, 16)
            job.frame(l, r, 4, 24, True, True, 16, 4, subpix=stretch, lru_hw=stretch)
            d, f = rr.frame_beats(l, r)
            d, f = d.ravel().copy(), f.ravel().copy()
            f[0] |= 2
            job.wait_outputs(job.n_out())
            job.write("STATUS", 0xFF, force=True)
            job.beats(d[:1], f[:1])
            job.beats(d[1:30], np.zeros(29, np.uint8))
            job.expect.append((20, 3, None))
            job.frame(l, r, 4, 24, False, True, 16, 4, subpix=stretch, lru_hw=stretch)
            job.wait_outputs(job.n_out())
            job.read("STATUS")
            job.write("P2", 40, force=True)          # clamp boundary: must read back 39
            job.read("P2")
            res, _ = rr.run_job(os.path.join(bd, "Vsgm_top"), job, "mut_" + name)
            st = [int(x.split()[2], 16) for x in res["reads"]]
            status_ok = len(st) >= 2 and (st[-2] & 0xF) == 0x2 and st[-1] == 39
            caught = (not res["pass"]) or (not status_ok)
            detail = dict(pixel_mismatches=res["pixel_mismatches"], framing_errors=res["framing_errors"],
                          shadow_violations=res["shadow_violations"], rc=res["rc"], status_ok=status_ok)
        results.append(dict(mutant=name, file=fn, caught=caught, detail=detail))
        print(name, "CAUGHT" if caught else "MISSED", detail)
        shutil.rmtree(os.path.join(mdir, "obj"), ignore_errors=True)
    controls = [r for r in results if r["mutant"].startswith("control_")]
    for r in results:
        if r["mutant"] in NEAR_EQUIVALENT:
            r["near_equivalent"] = NEAR_EQUIVALENT[r["mutant"]]
    muts = [r for r in results if not r["mutant"].startswith("control_") and r["mutant"] not in NEAR_EQUIVALENT]
    out = dict(control_passes=all(not c["caught"] for c in controls), controls=len(controls), mutants=len(muts),
               caught=sum(r["caught"] for r in muts), near_equivalent=sorted(NEAR_EQUIVALENT), results=results)
    with open(out_json, "w") as f:
        json.dump(out, f, indent=1)
    sys.exit(0 if (out["caught"] == out["mutants"] and out["control_passes"]) else 1)


if __name__ == "__main__":
    main()
