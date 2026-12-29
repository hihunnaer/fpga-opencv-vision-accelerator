#!/usr/bin/env python3
"""Merge reports/json/*.json into reports/summary.json with one pass/fail per acceptance criterion.

Exit status 1 if any required criterion fails or its evidence file is missing. Informational
items (e.g. the 100 MHz stretch timing) are reported but never fail the build.
"""
import json
import os
import sys
import datetime as dt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
J = os.path.join(ROOT, "reports", "json")


def load(name):
    p = os.path.join(J, name)
    return json.load(open(p)) if os.path.exists(p) else None


def crit(cid, title, ok, measured, required=True, evidence=""):
    return dict(id=cid, title=title, pass_=bool(ok), measured=measured, required=required,
                evidence=evidence)


def flash_criteria(need):
    """Stretch 4 (added after the freeze): flash-array mode, rtl/dtof_flash_top.sv (mk/flash.mk)."""
    C = []
    bx = need("bitexact_flash.json")
    if bx:
        t = bx["totals"]
        gp = {g["P"]: g for g in bx["groups"]}
        C.append(crit("FL1", "Stretch 4 (added after the freeze): flash-array top (FLASH_P lanes of dtof_top) bit-exact vs "
                      "the per-lane golden and, re-interleaved in raster order, vs the single-pixel golden of the whole "
                      "image; P = 1, 2, 4, 8, seeds with independent per-lane gaps / output stalls",
                      bx["pass"] and t["word_mismatch"] == 0 and t["hist_mismatch"] == 0 and t["raster_mismatch"] == 0
                      and t["violations"] == 0 and t["runs"] == t["runs_pass"] and all(p in gp for p in (1, 2, 4, 8)),
                      dict(runs=f'{t["runs_pass"]}/{t["runs"]}', depth_words=t["depth_words"], mismatches=t["word_mismatch"],
                           hist_words=t["hist_words"], hist_mismatches=t["hist_mismatch"],
                           raster_mismatches=t["raster_mismatch"], violations=t["violations"],
                           readback_ok=f'{t["readback_ok"]}/{t["runs"]}'),
                      evidence="reports/bitexact_flash.md"))
    mf = need("mutation_flash.json")
    if mf:
        C.append(crit("FL2", "Stretch 4: flash glue mutants (join, lane wiring, read-lane select) all killed; the data-path "
                      "ones by a data mismatch", mf["pass"],
                      dict(killed_non_equivalent=mf.get("killed_non_equivalent"), by_data=mf["killed_by_data"],
                           sim_equivalent=mf.get("sim_equivalent"),
                           required_by_data=mf["required_data"]), evidence="reports/json/mutation_flash.json"))
    ff = need("formal_flash.json")
    if ff:
        tk = ff["tasks"]
        C.append(crit("FL3", "Stretch 4: formal — glue G1-G5 unbounded (k-induction, FLASH_P = 3 and 4, lanes abstracted); "
                      "per-lane framing through the join with 2 real lanes BOUNDED (abc bmc3) + reach witness; glue "
                      "mutants refuted", ff["pass"],
                      dict(prove_glue4=tk["prove_glue4"]["status"], prove_glue3=tk["prove_glue3"]["status"],
                           bmc_lanes=f'{tk["bmc_lanes"]["status"]} ({tk["bmc_lanes"]["kind"]})',
                           reach_step=tk["reach_lanes"].get("cover_step"), mutants=ff["mutants_killed"]),
                      evidence="reports/formal_flash.log, reports/json/formal_flash.json"))
    pf = need("ppa_flash.json")
    if pf:
        runs = pf["runs"]
        gated = [str(p) for p in (1, 2, 4)]          # what `make pnr_flash` (part of make all) produces
        ok = all(runs.get(p, {}).get("LFE5U-85F", {}).get("fits") and not runs[p].get("from_max") for p in gated) \
            and all(runs[p]["yosys"]["DP16KD"] == 3 * int(p) for p in gated) \
            and pf.get("ecp5_ebr_prediction_matches") is True
        C.append(crit("FL4", "Stretch 4: ECP5 P&R of FLASH_P = 1, 2, 4 on the 85F (built by this make all), DP16KD = 3 x P "
                      "(model); Fmax reported, not gated (P = 4 misses 75 MHz); xc7z020 RAMB18/RAMB36 estimated "
                      "analytically (NOT RUN)", ok,
                      dict({f"P{p}": dict(dp16kd=runs[p]["yosys"]["DP16KD"], mult=runs[p]["yosys"]["MULT18X18D"],
                                          fmax_85f=runs[p].get("LFE5U-85F", {}).get("fmax_mhz"),
                                          fits_25f=runs[p].get("LFE5U-25F", {}).get("fits")) for p in gated if p in runs},
                           xc7z020_ramb18_per_lane=pf["xc7z020_estimate"]["ramb18_per_lane"],
                           xc7z020_pmax_bram=pf["xc7z020_estimate"]["pmax_bram"],
                           xc7z020_pmax_dsp_at_least=pf["xc7z020_estimate"].get("pmax_dsp_at_least")),
                      evidence="reports/ppa_flash.md, docs/img/flash_ebr_budget.png"))
        mx = {p: r for p, r in runs.items() if r.get("from_max")}
        C.append(crit("FL5", "Stretch 4 (informational): P = 8 / 16 on the 85F from `make pnr_flash_max` (not rebuilt by "
                      "make all; source log date shown); P = 16 did not finish routing", bool(mx),
                      {f"P{p}": dict(routed=r.get("LFE5U-85F", {}).get("fits"), fmax_85f=r.get("LFE5U-85F", {}).get("fmax_mhz"),
                                     source_date=r.get("LFE5U-85F", {}).get("source_date"),
                                     note=r.get("LFE5U-85F", {}).get("note"))
                       for p, r in sorted(mx.items(), key=lambda x: int(x[0]))},
                      required=False, evidence="reports/ppa_flash.md"))
    return C


def main():
    C, missing = [], []

    stamp = os.path.join(ROOT, "build", ".make_all_stamp")   # touched by `make versions` (first step of all)
    t0 = os.path.getmtime(stamp) if os.path.exists(stamp) else None
    if t0 is None:
        missing.append("build/.make_all_stamp (run `make all`; summary only certifies a complete run)")
    stale = []

    def fresh_block(name, blk):
        """formal.json holds one block per runner: each block must be from this run and self-pass."""
        if blk is None:
            missing.append(f"formal.json:{name}")
            return False
        if t0 is not None and blk.get("generated_unix", 0) < t0:
            missing.append(f"formal.json:{name} (stale: older than this make all run)")
            return False
        return True

    def need(name):
        d = load(name)
        if d is None:
            missing.append(name)
        elif t0 is not None and os.path.getmtime(os.path.join(J, name)) < t0:
            stale.append(name)          # evidence from an earlier run must not count
            missing.append(name + " (stale: older than this make all run)")
            return None
        return d

    gs = need("golden_selftest.json")
    if gs:
        C.append(crit("A1", "Golden model self-test (exhaustive peak math, float cross-check)",
                      gs.get("passed"), dict(pixels=gs["cross_check"]["pixels"],
                                             max_depth_err_mm=round(gs["cross_check"]["max_depth_err_mm_mm9600"], 3)),
                      evidence="reports/golden_selftest.md"))
    be = need("bitexact.json")
    if be:
        ok = (be["mismatches"] == 0 and be["violations"] == 0 and be.get("harness_failures", 0) == 0
              and set(be["seeds"]) >= {0, 1, 2} and be["total_pixels"] > 0)
        C.append(crit("A2", "RTL bit-exact vs int64 golden, 3 handshake seeds + directed corners", ok,
                      dict(pixels=be["total_pixels"], runs=be["runs"], mismatches=be["mismatches"],
                           violations=be["violations"]), evidence="reports/bitexact.md"))
    bc = need("bitexact_coates.json")
    if bc:
        import hashlib
        cf = bc.get("config", {})
        mpath = os.path.join(ROOT, cf.get("data_manifest", "build/coates/manifest.json"))
        man_sha = hashlib.sha256(open(mpath, "rb").read()).hexdigest() if os.path.exists(mpath) else None
        cfg_ok = (cf.get("manifest_coates") is True and cf.get("build_coates_p") == [1]
                  and man_sha == cf.get("manifest_sha256")
                  and cf.get("coates_runs") == bc["runs"] and cf.get("ctrl_readback_1") == bc["runs"]
                  and cf.get("shots_readback_ok") == bc["runs"] and cf.get("coates_cases", 0) > 0
                  and cf.get("exp_hash_ok") == cf.get("coates_cases")
                  and all(((p >> 16) & 1) == 1 for p in cf.get("params_readback", [0])))
        ok = (bc["mismatches"] == 0 and bc["violations"] == 0 and bc.get("harness_failures", 0) == 0
              and set(bc["seeds"]) >= {0, 1, 2} and bc["total_pixels"] > 0 and cfg_ok
              and {"pileup", "emerge", "headline", "crlb"} <= set(bc.get("sets", {})))
        C.append(crit("S1", "Stretch (added after the freeze): RTL bit-exact with Coates enabled (CTRL=1 / SHOTS "
                      "read back from the RTL every run, Coates golden by hash) on pileup/emerge/headline/crlb, "
                      "3 seeds", ok,
                      dict(pixels=bc["total_pixels"], runs=bc["runs"], mismatches=bc["mismatches"],
                           violations=bc["violations"], sets=sorted(bc.get("sets", {})),
                           ctrl_readback_1=cf.get("ctrl_readback_1"), shots_readback_ok=cf.get("shots_readback_ok"),
                           exp_hash_ok=f'{cf.get("exp_hash_ok")}/{cf.get("coates_cases")}',
                           manifest_sha_matches=man_sha == cf.get("manifest_sha256")),
                      evidence="reports/bitexact_coates.md"))
    bn = need("bitexact_nocoates.json")
    if bn:
        cf = bn.get("config", {})
        ok = (bn["mismatches"] == 0 and bn["violations"] == 0 and bn.get("harness_failures", 0) == 0
              and set(bn["seeds"]) >= {0, 1, 2} and bn["total_pixels"] > 0
              and {"directed", "pileup"} <= set(bn.get("sets", {}))
              and cf.get("build_coates_p") == [0] and cf.get("runs_with_config") == bn["runs"]
              and cf.get("params_readback") and all(((p >> 16) & 1) == 0 for p in cf["params_readback"])
              and cf.get("ctrl_readback") == [0])
        C.append(crit("S2", "Stretch: COATES_P = 0 build (Verilator) bit-exact vs the Coates-off golden on the "
                      "directed set (incl. CTRL/SHOTS writes) + pileup, PARAMS.bit16 = 0, CTRL reads 0", ok,
                      dict(pixels=bn["total_pixels"], runs=bn["runs"], mismatches=bn["mismatches"],
                           violations=bn["violations"], params_readback=[hex(p) for p in cf.get("params_readback", [])],
                           ctrl_readback=cf.get("ctrl_readback")), evidence="reports/bitexact_nocoates.md"))
    # ---------------- stretch 2: compressive Fourier mode (added after the freeze; FOURIER_P = 1 builds)
    import hashlib as _hl
    bf = need("bitexact_fourier.json")
    if bf:
        cf = bf.get("config", {})
        mpath = os.path.join(ROOT, cf.get("data_manifest", "build/fourier/manifest.json"))
        man_sha = _hl.sha256(open(mpath, "rb").read()).hexdigest() if os.path.exists(mpath) else None
        fdir = [n for n in cf.get("directed_names", []) if n.startswith("fourier_")]
        cfg_ok = (cf.get("manifest_fourier") is True and cf.get("build_fourier_p") == [1]
                  and man_sha == cf.get("manifest_sha256") and cf.get("fourier_runs", 0) > 0
                  and cf.get("ctrl_readback_fourier") == cf.get("fourier_runs")
                  and cf.get("fourier_cases", 0) > 0 and cf.get("exp_hash_ok") == cf.get("fourier_cases")
                  and cf.get("directed_manifest_fourier_p") == 1 and len(fdir) >= 4
                  and bool(cf.get("params_readback")) and all(((p >> 17) & 1) == 1 for p in cf["params_readback"]))
        ok = (bf["mismatches"] == 0 and bf["violations"] == 0 and bf.get("harness_failures", 0) == 0
              and set(bf["seeds"]) >= {0, 1, 2} and bf["total_pixels"] > 0 and cfg_ok
              and {"headline", "emerge", "crlb", "pileup", "directed"} <= set(bf.get("sets", {}))
              and bf.get("stall_nonfirst_total", 1) == 0 and bf.get("ready_low_midpixel_total", 1) == 0)
        C.append(crit("F1", "Stretch 2 (added after the freeze): RTL bit-exact with the Fourier mode on (FOURIER_P = 1, "
                      "CTRL = 2 read back from the RTL every run, Fourier golden by hash) on headline/emerge/crlb/pileup "
                      "+ the whole directed set with the fourier_p = 1 golden (incl. fourier_* corners), 3 seeds, no "
                      "back-pressure inside a pixel", ok,
                      dict(pixels=bf["total_pixels"], runs=bf["runs"], mismatches=bf["mismatches"],
                           violations=bf["violations"], sets=sorted(bf.get("sets", {})),
                           ctrl_readback_fourier=f'{cf.get("ctrl_readback_fourier")}/{cf.get("fourier_runs")}',
                           exp_hash_ok=f'{cf.get("exp_hash_ok")}/{cf.get("fourier_cases")}', fourier_directed=fdir,
                           params_readback=[hex(p) for p in cf.get("params_readback", [])],
                           manifest_sha_matches=man_sha == cf.get("manifest_sha256")),
                      evidence="reports/bitexact_fourier.md"))
    if be:
        cf = be.get("config", {})
        fdir = [n for n in cf.get("directed_names", []) if n.startswith("fourier_")]
        ok = (cf.get("build_fourier_p") == [0] and bool(cf.get("params_readback"))
              and all(((p >> 17) & 1) == 0 for p in cf["params_readback"])
              and all((v & 2) == 0 for v in cf.get("ctrl_readback", [2])) and len(fdir) >= 4
              and cf.get("directed_manifest_fourier_p") == 0 and be["mismatches"] == 0 and be["violations"] == 0)
        C.append(crit("F2", "Stretch 2: FOURIER_P = 0 (default) build simulated: the A2 regression ran on it, incl. the "
                      "fourier_* directed streams (CTRL.bit1 written) against the fourier_p = 0 golden; PARAMS.bit17 = 0 "
                      "and CTRL.bit1 reads 0 in every run", ok,
                      dict(build_fourier_p=cf.get("build_fourier_p"), params_readback=[hex(p) for p in cf.get("params_readback", [])],
                           ctrl_readback=cf.get("ctrl_readback"), fourier_directed=fdir), evidence="reports/bitexact.md"))
    fcc = need("fourier_cocotb.json")
    fmu = need("mutation_fourier.json")
    if fcc and fmu:
        C.append(crit("F3", "Stretch 2: fourier_unit standalone cocotb (golden words, beat gaps, result back-pressure, "
                      "in-flight limit reached, overflow boundary) passes and every hand-over/back-pressure mutant is killed",
                      fcc["failed"] == 0 and fcc["passed"] >= 3 and fmu["total"] > 0 and fmu["killed"] == fmu["total"],
                      dict(tests=f'{fcc["passed"]} pass / {fcc["failed"]} fail', mutants=f'{fmu["killed"]}/{fmu["total"]} killed'),
                      evidence="reports/fourier_cocotb.log, reports/json/mutation_fourier.json"))
    tfc = need("top_fourier_cocotb.json")
    if tfc:
        C.append(crit("F10", "Stretch 2: dtof_top at FOURIER_P = 1 (cocotb, golden): reset in the middle of a pixel while "
                      "the decoder is busy / a record is held / in the final batch, then a bit-exact fresh run; deep "
                      "m_axis_depth back-pressure (in-flight count reported)",
                      tfc.get("FOURIER_P") == 1 and tfc["failed"] == 0 and tfc["passed"] >= 2,
                      dict(tests=f'{tfc["passed"]} pass / {tfc["failed"]} fail', max_inflight_system=tfc.get("max_inflight")),
                      evidence="reports/top_fourier_cocotb.log"))
    mft = need("mutation_fourier_top.json")
    if mft:
        m = mft.get("mutants", {})
        ne = [k for k, v in m.items() if isinstance(v, dict) and not v.get("equivalent")]
        C.append(crit("F9", "Stretch 2: Fourier decoder-math mutants (search compare, neighbour swap, fraction sign / "
                      "clamp, Y shift, T_DET compare, conf / depth saturation, overflow threshold, coarse step, decoder "
                      "ROM word) all killed by the FOURIER_P = 1 bit-exact regression (fourier_* directed, seeds 0, 1)",
                      bool(ne) and len(ne) == len(m) and all(m[k]["detected"] for k in ne),
                      dict(killed=sum(1 for k in ne if m[k]["detected"]), total=len(m), equivalent=mft.get("equivalent")),
                      evidence="reports/json/mutation_fourier_top.json"))
    cvf = need("coverage_fourier.json")
    if cvf:
        fu = cvf.get("per_file", {}).get("rtl/fourier_unit.sv", {}).get("line", [0, 0])
        fu_pct = 100.0 * fu[0] / fu[1] if fu and fu[1] else 0.0
        C.append(crit("F4", "Stretch 2: line coverage >= 95 % of the FOURIER_P = 1 build and of rtl/fourier_unit.sv "
                      "(toggle reported)", cvf["line_pct"] >= 95.0 and fu_pct >= 95.0 and cvf.get("failed_runs", 0) == 0,
                      dict(line_pct=cvf["line_pct"], toggle_pct=cvf["toggle_pct"], fourier_unit_line_pct=round(fu_pct, 2)),
                      evidence="reports/coverage_fourier/summary.md"))
    hc = need("hist_cocotb.json")
    if be and hc:
        tp = [be["throughput_unblocked"]] + list(hc["throughput_unblocked"].values())
        C.append(crit("A3", "1 photon/clk sustained (accepted beats / unblocked valid cycles)",
                      min(tp) >= 0.9999 and be.get("stall_nonfirst_total", 1) == 0
                      and be.get("ready_low_midpixel_total", 1) == 0 and hc.get("stall_mid_pixel_total", 1) == 0,
                      dict(top=be["throughput_unblocked"], hist=hc["throughput_unblocked"],
                           stall_nonfirst_total=be.get("stall_nonfirst_total"),
                           ready_low_midpixel_total=be.get("ready_low_midpixel_total"),
                           hist_stall_mid_pixel_total=hc.get("stall_mid_pixel_total"),
                                              pixel_period_l10_max=be.get("pixel_period_l10_max")),
                      evidence="reports/bitexact.md, reports/hist_cocotb.log"))
    fo = need("formal.json")
    if fo:
        h = fo.get("hist_unit")
        if fresh_block("hist_unit", h):
            unb = [t for t in h.get("tasks", []) if t["status"] == "PASS" and t.get("method") == "k-induction"]
            C.append(crit("A4a", "Formal: histogram increment conservation, unbounded (k-induction), B=16",
                          bool(unb) and h.get("required_ok") is True,
                          {t["task"]: t["status"] for t in h.get("tasks", [])}, evidence="reports/formal_hist.log"))
        s = fo.get("streams")
        if fresh_block("streams", s):
            C.append(crit("A4b", "Formal: AXI4-Stream / AXI4-Lite protocol (smtbmc z3 k-induction + deep BMC, covers)",
                          s.get("required_ok") is True,
                          {t["task"]: t["status"] for t in s.get("tasks", [])}, evidence="reports/formal_streams.log"))
    if fo:
        eq = fo.get("equiv_nocoates")
        if fresh_block("equiv_nocoates", eq):
            C.append(crit("S4", "Stretch: COATES_P = 0 build sequentially equivalent to the pre-Coates engine "
                          "(yosys equiv, LOG2B_P = 4)", eq.get("required_ok") is True and eq.get("unproven") == 0,
                          dict(status=eq.get("status"), proven=eq.get("proven"), unproven=eq.get("unproven")),
                          evidence="reports/formal_equiv.log"))
    if fo:
        s = fo.get("streams")
        if s and fresh_block("streams", s):
            ft = {t["task"]: t for t in s.get("tasks", [])}
            need_f = ["prove_fourier", "prove_framing_f", "bmc_f", "bmc_abc_f", "cover_f"]
            C.append(crit("F5", "Stretch 2: formal with the Fourier unit present: PROTO + Fourier hand-over invariants "
                          "(FIFO never overflows, no record collision, conservation of in-flight pixels, depth word <-> "
                          "result pairing) unbounded at FOURIER_P = 1 / COATES_P = 1; FRAMING F1-F4 unbounded at "
                          "FOURIER_P = 1 / COATES_P = 0; bounded only with both units (abc bmc3 to depth 72, past the "
                          "first depth beat); Fourier covers up to a result push (a completed Fourier decode is not "
                          "reached formally: simulation only)",
                          all(ft.get(t, {}).get("status") == "PASS" for t in need_f),
                          {t: ft.get(t, {}).get("status", "not run") for t in need_f},
                          evidence="reports/formal_streams.log"))
        eqf = fo.get("equiv_nofourier")
        if fresh_block("equiv_nofourier", eqf):
            cfgs = eqf.get("configs", [])
            got = {(c.get("LOG2B_P"), c.get("COATES_P")) for c in cfgs if c.get("status") == "PASS"
                   and c.get("unproven") == 0 and (c.get("proven") or 0) > 0}
            C.append(crit("F6", "Stretch 2: FOURIER_P = 0 (default) build sequentially equivalent to the engine before "
                          "stretch 2 (v1.1, yosys equiv) at LOG2B_P = 4 with COATES_P = 1 and with COATES_P = 0 "
                          "(LOG2B_P = 10 not attempted; that build is simulated, A2/F2)",
                          eqf.get("required_ok") is True and {(4, 1), (4, 0)} <= got,
                          dict(configs=[{k: c.get(k) for k in ("LOG2B_P", "COATES_P", "FOURIER_P", "status", "proven",
                                                                "unproven")} for c in cfgs],
                               negative_control=eqf.get("negative_control")),
                          evidence="reports/formal_equiv_fourier.log, reports/formal_equiv_fourier_c0.log"))
    li = need("lint.json")
    if li:
        C.append(crit("A5", "verilator --lint-only -Wall clean (all tops, with/without SIM_ASSERT) + yosys synth",
                      li.get("pass"), li, evidence="make lint"))
    cv = need("coverage.json")
    if cv:
        C.append(crit("A6", "Line coverage >= 95 % (toggle reported)", cv["line_pct"] >= 95.0 and cv.get("failed_runs", 0) == 0,
                      dict(line_pct=cv["line_pct"], toggle_pct=cv["toggle_pct"]), evidence="reports/coverage/"))
    tc = need("top_cocotb.json")
    if hc and tc:
        C.append(crit("A7", "cocotb suites (hist_unit, dtof_top) all pass",
                      hc["failed"] == 0 and tc["failed"] == 0 and hc["passed"] > 0 and tc["passed"] > 0,
                      dict(hist=f'{hc["passed"]} pass / {hc["failed"]} fail', top=f'{tc["passed"]} pass / {tc["failed"]} fail')))
    cc = need("coates_cocotb.json")
    mc = need("mutation_coates.json")
    if cc and mc:
        C.append(crit("S3", "Stretch: coates_unit standalone cocotb (golden per-bin C, input gaps + output "
                      "back-pressure) passes and every stall/event-logic mutant is killed",
                      cc["failed"] == 0 and cc["passed"] > 0 and mc["total"] > 0 and mc["killed"] == mc["total"],
                      dict(tests=f'{cc["passed"]} pass / {cc["failed"]} fail', mutants=f'{mc["killed"]}/{mc["total"]} killed'),
                      evidence="reports/coates_cocotb.log, reports/json/mutation_coates.json"))
    pn = need("pnr.json")
    if pn:
        e = pn["ecp5_85f_gate75"]
        u = pn["up5k_gate24"]
        ok = (pn["gate_pass"] and e["rc"] == 0 and (e["fmax_mhz"] or 0) >= 75 and u["rc"] == 0
              and (u["fmax_mhz"] or 0) >= 24 and pn.get("bit_ecp5", 0) > 0 and pn.get("bin_up5k", 0) > 0)
        C.append(crit("A8", "P&R: ECP5-85F >= 75 MHz, iCE40 UP5K >= 24 MHz @ B=1024, bitstreams packed", ok,
                      dict(ecp5_85f_mhz=e["fmax_mhz"], up5k_mhz=u["fmax_mhz"], ecp5_bit_bytes=pn.get("bit_ecp5"),
                           up5k_bin_bytes=pn.get("bin_up5k")), evidence="reports/ppa_ecp5.md, reports/ppa_up5k.md"))
        seeds = pn.get("ecp5_85f_fmax_100_seeds", [])
        C.append(crit("I1", "ECP5-85F at 100 MHz over 3 seeds (reported, not gated)",
                      bool(seeds) and min(seeds) >= 100, dict(fmax_mhz=seeds), required=False))
        C.append(crit("I2", "ECP5-25F fit (reported, not gated)", pn["ecp5_25f_fit75"]["rc"] == 0,
                      dict(fmax_mhz=pn["ecp5_25f_fit75"]["fmax_mhz"]), required=False))
    if pn:
        fz = pn.get("fourier", {})
        e5 = fz.get("ecp5_85f", {})
        u5 = fz.get("up5k", {})
        C.append(crit("F7", "Stretch 2: P&R of the FOURIER_P = 1 build on ECP5-85F completed and reported (area / Fmax); "
                      "UP5K fit attempted and reported (default-build gates: A8)",
                      bool(fz) and e5.get("rc") == 0 and (e5.get("fmax_mhz") or 0) > 0 and "fits" in u5,
                      dict(ecp5_85f_fmax_mhz=e5.get("fmax_mhz"), ecp5_meets_75=e5.get("meets_75"),
                           ecp5_comb=e5.get("util", {}).get("TRELLIS_COMB"), ecp5_dp16kd=e5.get("util", {}).get("DP16KD"),
                           ecp5_mult=e5.get("util", {}).get("MULT18X18D"), up5k_fits=u5.get("fits")),
                      evidence="reports/ppa_fourier.md"))
    q = need("quality.json")
    if q:
        g = q.get("gates", [])
        C.append(crit("A9", "Depth quality: frozen gates met by RTL output", bool(g) and all(r["ok"] for r in g),
                      {r["id"]: r["rtl"] for r in g}, evidence="reports/quality.md"))
    if q and q.get("coates"):
        rows = {r["lambda_s"]: r for r in q["coates"]["pileup"]["rows"]}
        meas = {f"lambda_s={k:g}": dict(off=rows[k]["rtl_off_bias"], rtl_coates=rows[k]["rtl_coates_bias"],
                                        float_coates=rows[k]["float_coates_bias"]) for k in (1.0, 4.0) if k in rows}
        C.append(crit("I4", "Stretch: pile-up bias with RTL Coates (reported, not gated)",
                      all(abs(v["rtl_coates"]) < abs(v["off"]) for v in meas.values()) and bool(meas), meas,
                      required=False, evidence="reports/quality.md"))
    if q:
        fq = q.get("fourier")
        ok = bool(fq) and fq.get("verify", {}).get("cases", 0) > 0 and bool(fq.get("crlb")) and bool(fq.get("emerge"))
        meas = {}
        if fq:
            for r in fq["crlb"]:
                if r["lambda_s"] in (0.05, 0.5):
                    meas[f"crlb amb={r['lambda_b']:g} ls={r['lambda_s']:g} outliers hist/fourier"] = \
                        f"{r['hist']['outlier']}/{r['fourier_rtl']['outlier']}"
            meas["memory_bits_per_px_hist_vs_k8"] = f"{16 * 1024}/{2 * fq['K_rtl'] * 24 + 14} (<= 8192 photons/px)"
        C.append(crit("F8", "Stretch 2: Fourier vs full-histogram quality comparison computed from RTL outputs verified "
                      "byte-identical to the Fourier golden (reported, frozen gates unchanged)", ok, meas,
                      evidence="reports/quality.md"))

    # ---------------- stretch 3: 4 bins/clk scan + top-2 peaks (added after the freeze; spec §4.T / §5.T)
    def t2cfg_ok(cf, runs):
        """top-2 data sets: CTRL == 4 read back from the RTL in every top-2 run, two words per pixel, expected
        files by sha256, and the manifest itself unchanged since the regression ran"""
        mpath = os.path.join(ROOT, "build", "top2", "manifest.json")
        msha = _hl.sha256(open(mpath, "rb").read()).hexdigest() if os.path.exists(mpath) else None
        return (cf.get("top2_runs", 0) > 0 and cf.get("ctrl_readback_top2") == cf.get("top2_runs")
                and cf.get("top2_two_words_ok") == cf.get("top2_runs")
                and cf.get("top2_exp_hash_ok") == cf.get("top2_cases", -1) and cf.get("top2_cases", 0) > 0
                and "top2:tworet" in cf.get("top2_sets", []) + ["top2:" + x for x in cf.get("top2_sets", [])]
                and msha is not None and msha in (cf.get("extra_manifest_sha256"), cf.get("manifest_sha256"))), msha

    def be_ok(b):
        return (b["mismatches"] == 0 and b["violations"] == 0 and b.get("harness_failures", 0) == 0
                and set(b["seeds"]) >= {0, 1, 2} and b["total_pixels"] > 0
                and b.get("stall_nonfirst_total", 1) == 0 and b.get("ready_low_midpixel_total", 1) == 0)

    bx = need("bitexact_x4.json")
    if bx:
        cf = bx.get("config", {})
        tok, _ = t2cfg_ok(cf, bx["runs"])
        t2dir = [n for n in cf.get("directed_names", []) if n.startswith("t2_")]
        sets = set(bx.get("sets", {}))
        ok = (be_ok(bx) and tok and cf.get("build_bpc_p") == [4] and cf.get("build_top2_p") == [1]
              and cf.get("build_coates_p") == [0] and bool(cf.get("params_readback"))
              and all(((p >> 18) & 3) == 3 and ((p >> 16) & 3) == 0 for p in cf["params_readback"])
              and cf.get("directed_manifest_top2_p") == 1 and cf.get("directed_manifest_coates_p") == 0
              and len(t2dir) >= 4 and {"headline", "emerge", "crlb", "pileup", "bulk", "multiframe", "directed",
                                       "top2:headline", "top2:emerge", "top2:crlb", "top2:pileup",
                                       "top2:tworet"} <= sets and cf.get("second_words_total", 0) > 0)
        C.append(crit("T1", "Stretch 3 (added after the freeze): RTL with 4 bins/clk + top-2 (BPC_P = 4, TOP2_P = 1, "
                      "COATES_P = 0) bit-exact on every data set with CTRL = 0 (the unchanged default golden), the "
                      "CTRL = 4 top-2 variants of headline/emerge/crlb/pileup + the two-return set (top2_p = 1 golden, "
                      "by hash, CTRL = 4 read back, two words per pixel) and the whole directed set incl. t2_* corners "
                      "(coates_p = 0 / top2_p = 1 golden), 3 seeds, no back-pressure inside a pixel", ok,
                      dict(depth_words=bx["total_pixels"], runs=bx["runs"], mismatches=bx["mismatches"],
                           violations=bx["violations"], second_words=cf.get("second_words_total"),
                           ctrl_readback_top2=f'{cf.get("ctrl_readback_top2")}/{cf.get("top2_runs")}',
                           exp_hash_ok=f'{cf.get("top2_exp_hash_ok")}/{cf.get("top2_cases")}',
                           params_readback=[hex(p) for p in cf.get("params_readback", [])], t2_directed=t2dir),
                      evidence="reports/bitexact_x4.md"))
    bxn = need("bitexact_x4n.json")
    if bxn:
        cf = bxn.get("config", {})
        ok = (be_ok(bxn) and cf.get("build_bpc_p") == [4] and cf.get("build_top2_p") == [0]
              and bool(cf.get("params_readback"))
              and all(((p >> 18) & 3) == 1 for p in cf["params_readback"])
              and all((v & 4) == 0 for v in cf.get("ctrl_readback", [4])) and cf.get("second_words_total", 1) == 0
              and cf.get("directed_manifest_top2_p") == 0
              and len([n for n in cf.get("directed_names", []) if n.startswith("t2_")]) >= 4
              and {"headline", "emerge", "crlb", "pileup", "bulk", "multiframe", "directed"} <= set(bxn.get("sets", {})))
        C.append(crit("T2", "Stretch 3: 4 bins/clk without top-2 (BPC_P = 4, TOP2_P = 0) bit-exact on every data set + "
                      "the directed set (CTRL.bit2 written by the t2_* cases and ignored: one word per pixel, "
                      "CTRL.bit2 reads 0, PARAMS = BPC4 only), 3 seeds", ok,
                      dict(depth_words=bxn["total_pixels"], runs=bxn["runs"], mismatches=bxn["mismatches"],
                           violations=bxn["violations"], params_readback=[hex(p) for p in cf.get("params_readback", [])],
                           ctrl_readback=cf.get("ctrl_readback")), evidence="reports/bitexact_x4n.md"))
    bt = need("bitexact_t2.json")
    if bt:
        cf = bt.get("config", {})
        tok, _ = t2cfg_ok(cf, bt["runs"])
        ok = (be_ok(bt) and tok and cf.get("build_bpc_p") == [1] and cf.get("build_top2_p") == [1]
              and cf.get("build_coates_p") == [1] and bool(cf.get("params_readback"))
              and all(((p >> 16) & 0xF) == 0x9 for p in cf["params_readback"])
              and cf.get("directed_manifest_top2_p") == 1 and cf.get("directed_manifest_coates_p") == 1
              and {"headline", "emerge", "crlb", "pileup", "tworet", "directed"} <= set(bt.get("sets", {})))
        C.append(crit("T3", "Stretch 3: top-2 at 1 bin/clk with Coates in the path (BPC_P = 1, TOP2_P = 1, COATES_P = 1; "
                      "1 -> 4 gearbox) bit-exact on the CTRL = 4 sets + two-return set (by hash, CTRL read back) and "
                      "the whole directed set (coates_p = 1 / top2_p = 1 golden: Coates + top-2 together), 3 seeds", ok,
                      dict(depth_words=bt["total_pixels"], runs=bt["runs"], mismatches=bt["mismatches"],
                           violations=bt["violations"], second_words=cf.get("second_words_total"),
                           ctrl_readback_top2=f'{cf.get("ctrl_readback_top2")}/{cf.get("top2_runs")}',
                           params_readback=[hex(p) for p in cf.get("params_readback", [])]),
                      evidence="reports/bitexact_t2.md"))
    btn = need("bitexact_t2n.json")
    if btn:
        cf = btn.get("config", {})
        ok = (be_ok(btn) and cf.get("build_bpc_p") == [1] and cf.get("build_top2_p") == [1]
              and cf.get("build_coates_p") == [0] and bool(cf.get("params_readback"))
              and all(((p >> 16) & 0xF) == 0x8 for p in cf["params_readback"])
              and cf.get("directed_manifest_top2_p") == 1 and cf.get("directed_manifest_coates_p") == 0
              and cf.get("top2_runs", 0) > 0 and cf.get("ctrl_readback_top2") == cf.get("top2_runs")
              and cf.get("top2_exp_hash_ok") == cf.get("top2_cases") and cf.get("second_words_total", 0) > 0
              and {"pileup", "directed"} <= set(btn.get("sets", {})))
        C.append(crit("T14", "Stretch 3: top-2 at 1 bin/clk without Coates (BPC_P = 1, TOP2_P = 1, COATES_P = 0) bit-exact on "
                      "the whole directed set (coates_p = 0 / top2_p = 1 golden) + the CTRL = 4 pileup set, 3 seeds", ok,
                      dict(depth_words=btn["total_pixels"], runs=btn["runs"], mismatches=btn["mismatches"],
                           violations=btn["violations"], params_readback=[hex(p) for p in cf.get("params_readback", [])],
                           ctrl_readback_top2=f'{cf.get("ctrl_readback_top2")}/{cf.get("top2_runs")}'),
                      evidence="reports/bitexact_t2n.md"))
    if be:
        cf = be.get("config", {})
        t2dir = [n for n in cf.get("directed_names", []) if n.startswith("t2_")]
        ok = (cf.get("build_bpc_p") == [1] and cf.get("build_top2_p") == [0] and bool(cf.get("params_readback"))
              and all(((p >> 18) & 3) == 0 for p in cf["params_readback"])
              and all((v & 4) == 0 for v in cf.get("ctrl_readback", [4])) and len(t2dir) >= 4
              and cf.get("directed_manifest_top2_p") == 0 and cf.get("second_words_total", 1) == 0
              and be["mismatches"] == 0 and be["violations"] == 0)
        C.append(crit("T4", "Stretch 3: default build (BPC_P = 1, TOP2_P = 0) simulated: the A2 regression ran on it incl. "
                      "the t2_* directed streams (CTRL.bit2 written) against the top2_p = 0 golden; PARAMS bits 18/19 = 0, "
                      "CTRL.bit2 reads 0, no second word in any run", ok,
                      dict(params_readback=[hex(p) for p in cf.get("params_readback", [])],
                           ctrl_readback=cf.get("ctrl_readback"), t2_directed=t2dir), evidence="reports/bitexact.md"))
    if fo:
        eqt = fo.get("equiv_notop2")
        if fresh_block("equiv_notop2", eqt):
            cfgs = eqt.get("configs", [])
            got = {(c.get("LOG2B_P"), c.get("COATES_P")) for c in cfgs if c.get("status") == "PASS"
                   and c.get("unproven") == 0 and (c.get("proven") or 0) > 0}
            C.append(crit("T5", "Stretch 3: default build (BPC_P = 1, TOP2_P = 0) sequentially equivalent to the engine "
                          "before stretch 3 (v1.2, yosys equiv) at LOG2B_P = 4 with COATES_P = 1 and 0, FOURIER_P = 0 "
                          "(LOG2B_P = 10 / FOURIER_P = 1 not attempted; simulated, A2 / F1)",
                          eqt.get("required_ok") is True and {(4, 1), (4, 0)} <= got,
                          dict(configs=[{k: c.get(k) for k in ("LOG2B_P", "COATES_P", "status", "proven", "unproven")}
                                        for c in cfgs], negative_control=eqt.get("negative_control")),
                          evidence="reports/formal_equiv_top2.log, reports/formal_equiv_top2_c0.log"))
    pp = need("pixel_period.json")
    if pp:
        per = pp.get("periods", {})

        def pm(b, k):
            return per.get(b, {}).get(k, {}).get("period_median")
        Ls = (4, 5, 6, 8, 9, 10)
        x4ok = all(pm(b, f"L{L}_n4") is not None and pm(b, f"L{L}_n4") <= (1 << L) // 4 + 2
                   for b in ("x4", "x4n", "x4_top2") for L in Ls)
        dok = all(pm("default", f"L{L}_n4") is not None and pm("default", f"L{L}_n4") <= (1 << L) + 16 for L in Ls)
        ok = bool(pp.get("pass_")) and x4ok and dok and all(
            r.get("bit_exact") for b in per.values() for r in b.values())
        C.append(crit("T6", "Stretch 3: measured pixel period (Verilator, full speed, short pixels) of the BPC_P = 4 builds "
                      "<= B/4 + 2 clk at every L (with and without top-2; default build <= B + 16), outputs bit-exact; "
                      "input-bound pixels reported", ok,
                      {f"L{L}": f'{pm("default", f"L{L}_n4")} -> {pm("x4n", f"L{L}_n4")} clk' for L in Ls}
                      | {"L10, 600 photons/px": f'{pm("default", "L10_n600")} -> {pm("x4n", "L10_n600")} clk'},
                      evidence="reports/pixel_period.md, reports/pixel_rate.md"))
    pc4 = need("peak4_cocotb.json")
    pn4 = need("peak4_netlist_cocotb.json")
    mp4 = need("mutation_peak4.json")
    if pc4 and pn4 and mp4:
        C.append(crit("T7", "Stretch 3: peak_unit4 standalone cocotb (golden words incl. second words, gaps, depth / hist "
                      "back-pressure, output-credit limit, acceptance period B/4 + 2) passes on the RTL and on its Yosys "
                      "netlist; every hand-over / back-pressure mutant killed",
                      pc4["failed"] == 0 and pc4["passed"] >= 3 and pn4["failed"] == 0 and pn4["passed"] >= 3
                      and pn4.get("netlist") is True and mp4["total"] > 0 and mp4["killed"] == mp4["total"],
                      dict(rtl=f'{pc4["passed"]} pass / {pc4["failed"]} fail', netlist=f'{pn4["passed"]} pass / {pn4["failed"]} fail',
                           mutants=f'{mp4["killed"]}/{mp4["total"]} killed'),
                      evidence="reports/peak4_cocotb.log, reports/peak4_netlist_cocotb.log, reports/json/mutation_peak4.json"))
    mx4 = need("mutation_x4.json")
    if mx4:
        m = mx4.get("mutants", {})
        ne = [k for k, v in m.items() if isinstance(v, dict) and not v.get("equivalent")]
        C.append(crit("T8", "Stretch 3: data-path mutants of peak_unit4 (lane ties, padding, window, flush, guard, local-peak "
                      "test, tie rule, TLAST, credit), hist_unit4 (lane select, scan length, clear, H1 / H2 forwarding, "
                      "bank id, drain) and the gearbox all killed by the bit-exact regression (directed, seeds 0, 1); "
                      "kill type per mutant (data mismatch vs abort / checker only) reported",
                      bool(ne) and len(ne) == len(m) and all(m[k]["detected"] for k in ne)
                      and all("kill_type" in m[k] for k in ne),
                      dict(killed=sum(1 for k in ne if m[k]["detected"]), total=len(m),
                           killed_by_data=mx4.get("killed_by_data"), of_which_without_checker_violation=mx4.get("killed_by_clean_data"),
                           killed_only_by_failure=sorted(k for k in ne if m[k].get("kill_type") == "failure"),
                           data_kill_once_assertions_removed=mx4.get("data_kill_without_asserts")),
                      evidence="reports/json/mutation_x4.json"))
    cx4 = need("coverage_x4.json")
    ct2 = need("coverage_t2.json")
    if cx4 and ct2:
        def fpct(cv, f):
            v = cv.get("per_file", {}).get(f, {}).get("line", [0, 0])
            return 100.0 * v[0] / v[1] if v and v[1] else 0.0
        files_x4 = ["rtl/hist_unit4.sv", "rtl/peak_unit4.sv", "rtl/frac_divp.sv"]
        ok = (cx4["line_pct"] >= 95.0 and ct2["line_pct"] >= 95.0 and cx4.get("failed_runs", 0) == 0
              and ct2.get("failed_runs", 0) == 0 and all(fpct(cx4, f) >= 95.0 for f in files_x4)
              and fpct(ct2, "rtl/scan_gb14.sv") >= 95.0)
        C.append(crit("T9", "Stretch 3: line coverage >= 95 % of the BPC_P = 4 / TOP2_P = 1 and BPC_P = 1 / TOP2_P = 1 builds "
                      "and of each new file (toggle reported)", ok,
                      dict(x4_line=cx4["line_pct"], x4_toggle=cx4["toggle_pct"], t2_line=ct2["line_pct"],
                           t2_toggle=ct2["toggle_pct"], files={f: round(fpct(cx4, f), 2) for f in files_x4}
                           | {"rtl/scan_gb14.sv": round(fpct(ct2, "rtl/scan_gb14.sv"), 2)}),
                      evidence="reports/coverage_x4/summary.md, reports/coverage_t2/summary.md"))
    if fo:
        s = fo.get("streams")
        if s and fresh_block("streams", s):
            ft = {t["task"]: t for t in s.get("tasks", [])}
            need_t = ["prove_x4", "prove_t2", "bmc_abc_x4", "bmc_abc_t2", "cover_x4", "reach_t2a_x4", "reach_t2b_x4",
                      "reach_t2c_t2"]
            C.append(crit("T10", "Stretch 3: formal with the new units present: PROTO + INV unbounded (k-induction) at "
                          "BPC_P = 4 / TOP2_P = 1 and at BPC_P = 1 / TOP2_P = 1 / COATES_P = 1; FRAMING with the top-2 "
                          "model (second word iff CTRL.bit2, TUSER / TLAST placement) BOUNDED only (abc bmc3) in both "
                          "builds, each to a depth past the build's first second word (witness steps); covers C1, "
                          "C3-C9 and top-2 witnesses C16 / C17 / C19",
                          all(ft.get(t, {}).get("status") == "PASS" for t in need_t)
                          and all(ft[b].get("abc_frames_clean", 0) > max([c.get("step", 10 ** 6)
                                  for c in ft.get(r, {}).get("covers_reached", [])] or [10 ** 6])
                                  for b, r in (("bmc_abc_x4", "reach_t2a_x4"), ("bmc_abc_t2", "reach_t2c_t2"))
                                  if b in ft),
                          {t: (ft.get(t, {}).get("status", "not run")
                               + (f" ({ft[t].get('abc_frames_clean')} frames)" if ft.get(t, {}).get("abc_frames_clean") else "")
                               + (f" (step {ft[t]['covers_reached'][0]['step']})" if t.startswith("reach")
                                  and ft.get(t, {}).get("covers_reached") else ""))
                           for t in need_t},
                          evidence="reports/formal_streams.log"))
    if fo:
        h = fo.get("hist_unit")
        hm = fo.get("hist_unit4_mutants")
        if fresh_block("hist_unit", h) and fresh_block("hist_unit4_mutants", hm):
            ht = {t["task"]: t for t in h.get("tasks", [])}
            ok = (ht.get("kind4", {}).get("status") == "PASS" and ht["kind4"].get("method") == "k-induction"
                  and ht.get("bmc4", {}).get("status") == "PASS" and ht.get("cover4", {}).get("status") == "PASS"
                  and hm.get("required_ok") is True and hm.get("total", 0) >= 5)
            C.append(crit("T13", "Stretch 3: hist_unit4 conservation (the hist_unit properties P1-P4 for the banked memory and "
                          "4-bin scan beats) proven unbounded by k-induction at LOG2B_P = 4 (kind4) + BMC + covers; H1 / H2 "
                          "forwarding, bank-id and drain mutants each refuted by a BMC counterexample", ok,
                          dict(kind4=ht.get("kind4", {}).get("status"), bmc4=ht.get("bmc4", {}).get("status"),
                               cover4=ht.get("cover4", {}).get("status"),
                               mutants=f'{hm.get("killed")}/{hm.get("total")} refuted'),
                          evidence="reports/formal_hist.log, reports/json/formal.json"))
    if pn:
        tz = pn.get("top2", {})
        e4 = tz.get("x4", {}).get("ecp5_85f", {})
        u4 = tz.get("x4", {}).get("up5k", {})
        u4n = tz.get("x4n", {}).get("up5k", {})
        C.append(crit("T11", "Stretch 3: P&R of the BPC_P = 4 builds on ECP5-85F completed and reported (Fmax, area); UP5K "
                      "attempted and reported (default-build gates: A8)",
                      bool(tz) and e4.get("rc") == 0 and (e4.get("fmax_mhz") or 0) > 0 and "fits" in u4 and "fits" in u4n,
                      dict(ecp5_x4_fmax=e4.get("fmax_mhz"), ecp5_x4_meets_75=e4.get("meets_75"),
                           ecp5_x4_comb=e4.get("util", {}).get("TRELLIS_COMB"), ecp5_x4_mult=e4.get("util", {}).get("MULT18X18D"),
                           ecp5_x4_dp16kd=e4.get("util", {}).get("DP16KD"),
                           ecp5_x4n_fmax=tz.get("x4n", {}).get("ecp5_85f", {}).get("fmax_mhz"),
                           up5k_x4_fits=u4.get("fits"), up5k_x4n_fits=u4n.get("fits"), up5k_x4n_fmax=u4n.get("fmax_mhz")),
                      evidence="reports/ppa_top2.md"))
    qt = need("quality_top2.json")
    if qt:
        meas = {}
        for c in qt.get("cases", []):
            for r in c["rows"]:
                if r["sep"] in (4.0, 6.0, 16.0) and r["ratio"] in (1.0, 0.25):
                    meas[f"amb {c['lambda_b']:g} sep {r['sep']:g} ratio {r['ratio']:g} resolved"] = round(r["resolved"], 3)
        C.append(crit("T12", "Stretch 3: two-return quality (second-return detection and depth error vs separation and "
                      "intensity ratio) computed from RTL outputs verified byte-identical to the golden (reported, not "
                      "gated)", qt.get("verify", {}).get("pass") is True and qt["verify"].get("cases", 0) > 0, meas,
                      evidence="reports/quality_top2.md"))
    # ---------------- stretch 5: CCL chain demo (added after the freeze; mk/ccl.mk)
    cb = need("ccl_bitexact.json")
    if cb:
        cats = cb.get("categories", {})
        ok = (cb.get("pass_") is True and cb["mismatches"] == 0 and cb["violations"] == 0
              and cb.get("harness_failures", 1) == 0 and cb.get("runs", 0) > 0
              and cb["runs"] == cb.get("runs_expected", -1) == cb.get("stimuli", 0) * len(cb["seeds"])
              and all(c.get("runs") == c.get("stimuli", 0) * len(cb["seeds"]) for c in cats.values())
              and set(cb["seeds"]) >= {0, 1, 2} and all(cats.get(k, {}).get("frames", 0) > 0
                                                       for k in ("scenario", "random", "directed", "big"))
              and sum(c.get("tall_frames", 0) for c in cats.values()) > 0
              and sum(c.get("sat_boxes", 0) for c in cats.values()) > 0
              and cb.get("scipy_cross_uneven", {}).get("frames", 0) > 0
              and cb["scipy_cross_uneven"].get("mismatches", 1) == 0
              and sum(c.get("ovf_frames", 0) for c in cats.values()) > 0
              and sum(c.get("trunc_frames", 0) for c in cats.values()) > 0
              and sum(c.get("wide_frames", 0) for c in cats.values()) > 0
              and cb.get("scipy_cross", {}).get("frames", 0) > 0 and cb["scipy_cross"].get("mismatches", 1) == 0)
        C.append(crit("CC1", "Stretch 5 (added after the freeze): CCL chain (depth_threshold + ccl_blob, 64 x 64, 255 labels) "
                      "bit-exact vs golden/ccl_ref.py on the scenario depth frames x 4 threshold settings, random + "
                      "adversarial masks (U / W / comb / spiral / checkerboard / full / empty / border pixels / label "
                      "overflow) and stream corners (truncated frame, too-wide / too-tall / uneven lines, min-area and "
                      "column-counter saturation), + a 256 x 160 build for count saturation; runs = stimuli x 3 seeds "
                      "(gaps / stalls); golden cross-checked against scipy.ndimage.label incl. uneven lines", ok,
                      dict(frames_per_seed=cb.get("frames_per_seed"), frame_runs=cb.get("frames_total"),
                           boxes_per_seed=cb.get("boxes_per_seed"), mismatches=cb["mismatches"], violations=cb["violations"],
                           overflow_frames=sum(c.get("ovf_frames", 0) for c in cats.values()),
                           truncated_frames=sum(c.get("trunc_frames", 0) for c in cats.values()),
                           too_tall_frames=sum(c.get("tall_frames", 0) for c in cats.values()),
                           saturated_counts=sum(c.get("sat_boxes", 0) for c in cats.values()),
                           runs=f'{cb.get("runs")}/{cb.get("runs_expected")}',
                           scipy_cross=cb.get("scipy_cross"), scipy_cross_uneven=cb.get("scipy_cross_uneven")),
                      evidence="reports/bitexact_ccl.md"))
        en = cb.get("engine", {})
        ecs = en.get("cases", [])
        ncase = len({e["case"] for e in ecs})
        C.append(crit("CC2", "Stretch 5: photons -> boxes through dtof_ccl_chain (engine + threshold + CCL, Verilator): "
                      "depth words inside the chain equal the engine golden, the box packets equal the CCL golden and "
                      "every frame gives one untruncated packet (on time), headline + emerge + multiframe (per-frame "
                      "register writes and cfg_h) cases, seeds 0, 1",
                      bool(ecs) and ncase >= 69 and len(ecs) == 2 * ncase and en.get("multiframe_cases", 0) >= 4
                      and en.get("pass_") is True
                      and all(e["rc"] == 0 and e["depth_match"] and e["box_match"] and e.get("on_time") for e in ecs),
                      dict(runs=len(ecs), cases=ncase, multiframe_cases=en.get("multiframe_cases"),
                           frames=en.get("frames"), packets=en.get("packets"),
                           on_time=sum(bool(e.get("on_time")) for e in ecs), depth_bitexact=sum(e["depth_match"] for e in ecs),
                           boxes_bitexact=sum(e["box_match"] for e in ecs), boxes=sum(e["boxes"] for e in ecs)),
                      evidence="reports/bitexact_ccl.md"))
    cm = need("ccl_mutation.json")
    if cm:
        C.append(crit("CC3", "Stretch 5: RTL mutants of ccl_blob / depth_threshold all killed by output-record data mismatch",
                      cm["total"] > 0 and cm["killed"] == cm["total"] and cm["killed_by_data"] == cm["total"],
                      dict(killed=f'{cm["killed"]}/{cm["total"]}', by_data=cm["killed_by_data"]),
                      evidence="reports/json/ccl_mutation.json"))
    cfm = need("ccl_formal.json")
    if cfm:
        ft = {t["task"]: t for t in cfm.get("tasks", [])}
        C.append(crit("CC4", "Stretch 5: ccl_blob formal (MAX_W 3, MAX_H 2): AXI4-Stream hold, TUSER / TLAST placement, "
                      "trailer box count == box records, n_box <= n_comp <= n_labels, box sanity, BOUNDED (abc bmc3, the gate) with "
                      "2 and 1 labels + covers (incl. too_tall), a union reached (abc bmc3 witness); abc pdr unbounded result at 2 "
                      "labels reported (not gated)", cfm.get("pass_") is True,
                      {t: f'{v["status"]}' + (f' (depth {v["depth"]})' if v.get("depth") else "")
                       + (f' covers {len(v["covers_reached"])}/{len(v["covers_reached"]) + v["covers_unreached"]}'
                          if v["task"].startswith("cover") else "")
                       + (f' at step {v["covers_reached"][0]["step"]}' if v["task"] == "reach_union" and v["covers_reached"]
                          else "") for t, v in ft.items()},
                      evidence="reports/formal_ccl.log, reports/json/ccl_formal.json"))
    cp = need("ccl_ppa.json")
    if cp:
        r1, r2 = cp["runs"].get("85f_s1", {}), cp["runs"].get("85f_s2", {})
        C.append(crit("CC5", "Stretch 5: P&R of the CCL chain (64 x 64, 255 labels) on ECP5-85F completed and reported "
                      "(LUT / FF / EBR / Fmax, 2 seeds)", cp.get("pass_") is True,
                      dict(lut4=r1.get("util", {}).get("TRELLIS_COMB"), ff=r1.get("util", {}).get("TRELLIS_FF"),
                           ebr=r1.get("util", {}).get("DP16KD"), fmax_s1=r1.get("fmax_mhz"), fmax_s2=r2.get("fmax_mhz"),
                           meets_75=cp.get("meets_75")), evidence="reports/ppa_ccl.md"))
    cfg_ = need("ccl_fig.json")
    if cfg_:
        C.append(crit("CC6", "Stretch 5: figure docs/img/ccl_boxes.png drawn from the RTL photons -> boxes run",
                      os.path.exists(os.path.join(ROOT, cfg_.get("figure", "x"))) and len(cfg_.get("cases", [])) >= 2
                      and all(c.get("boxes", 0) > 0 for c in cfg_["cases"])
                      and os.path.getmtime(os.path.join(ROOT, cfg_["figure"])) >= cfg_.get("generated_unix", 1e18) - 60,
                      dict(cases=[f'{c["case"]}: {c["boxes"]} boxes' for c in cfg_.get("cases", [])]),
                      evidence="docs/img/ccl_boxes.png"))
    mt = load("mutation_top.json")
    if mt:
        m = mt["mutants"]
        ne = [k for k, v in m.items() if not v.get("equivalent")]
        C.append(crit("I3", "Mutation: non-equivalent top-level mutants killed (reported)",
                      all(m[k]["detected"] for k in ne), dict(killed=sum(m[k]["detected"] for k in ne), total=len(ne)),
                      required=False))

    C += flash_criteria(need)            # stretch 4 (flash-array mode, mk/flash.mk)
    req_fail = [c["id"] for c in C if c["required"] and not c["pass_"]]
    ok = not req_fail and not missing
    out = dict(generated=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), pass_=ok,
               failed=req_fail, missing=missing, criteria=C)
    json.dump(out, open(os.path.join(ROOT, "reports", "summary.json"), "w"), indent=1)
    for c in C:
        tag = "PASS" if c["pass_"] else ("FAIL" if c["required"] else "info")
        print(f"  [{tag:4}] {c['id']:4} {c['title']}: {json.dumps(c['measured'])}")
    for m in missing:
        print(f"  [MISS] {m}")
    print(f"summary: {'PASS' if ok else 'FAIL'} -> reports/summary.json")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
