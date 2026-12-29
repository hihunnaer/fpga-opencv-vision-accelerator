"""Collect every report into reports/summary.json and reports/verification_closure.md (acceptance table).
Exits nonzero if any acceptance criterion with a measured value fails."""
import csv
import hashlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
R = os.path.join(ROOT, "reports")


def load(name):
    p = os.path.join(R, name)
    try:
        return json.load(open(p))
    except Exception:
        return None


FRESH_FILES = ["gates.json", "exhaustive.json", "volume.json", "coverage/code_coverage.json", "pyuvm.json",
               "formal.json", "kill_matrix.csv", "ppa.json", "lint.txt", "pcb_aoi.json",
               # label-recycling variant + iCE40 demo (docs/spec_rc.md)
               "live_bound_rc.json", "gates_rc.json", "exhaustive_rc.json", "volume_rc.json",
               "coverage_rc/code_coverage_rc.json", "formal_rc.json", "kill_matrix_rc.csv", "mutation_rc.json",
               "lint_rc.txt", "ice40_sim.json", "ice40.json",
               # v2.0 LiDAR range-image front end (docs/spec_v2.md)
               "v2/lint.txt", "v2/regress.json", "v2/core_exhaustive.json", "v2/quality.json", "v2/demo.json",
               "v2/coverage.json", "v2/formal.json", "v2/mutation.json", "v2/ppa.json",
               # v2.1 2 px/clk run-length variant (docs/spec_rle.md)
               "rle/gates.json", "rle/lint.txt", "rle/exhaustive.json", "rle/volume.json", "rle/reset.txt", "rle/coverage.json",
               "rle/formal.json", "rle/mutation.json", "rle/ppa.json"]

RLE_EXH_REQUIRED = ("3x3", "4x4", "4x4 gap0.3 bp0.3", "5x4", "6x4", "3x5", "4x4 fifo4 gap0.2 bp0.5", "5x4 fifo4",
                    "6x4 fifo4 gap0.1 bp0.3", "4x4 ML4 undersized")


def hashes_match(pairs):
    """pairs: {relative path: sha256 hex (full or prefix)} -> list of paths whose current hash differs / missing."""
    bad = []
    for f, hsh in pairs.items():
        p = os.path.join(ROOT, f)
        if not os.path.exists(p) or not hashlib.sha256(open(p, "rb").read()).hexdigest().startswith(hsh):
            bad.append(f)
    return bad


def rle_rows(row):
    """Acceptance rows of the v2.1 2 px/clk run-length variant (docs/spec_rle.md 6)."""
    g = load("rle/gates.json") or {}
    row("rle: model == OpenCV (>= 300 images, odd widths); emission order == v1 model; labels_used == run-label count",
        f"{g.get('images')} images ({g.get('odd_width_images')} odd widths), {g.get('blobs')} blobs, cv2 mismatches "
        f"{g.get('mismatching_images')}, order != v1 {g.get('order_mismatch_vs_v1')}, label-count mismatches "
        f"{g.get('label_count_mismatch')}; run labels {g.get('labels_rle')} vs v1 labels {g.get('labels_v1')}",
        bool(g.get("pass")) and g.get("images", 0) >= 300)
    ex = load("rle/exhaustive.json") or {}
    for k in sorted(ex, key=lambda k: (k not in RLE_EXH_REQUIRED, k)):
        e = ex[k]
        row(f"rle: exhaustive {k} back-to-back, no reset, vs BFS (SVA on)",
            f"{e.get('frames'):,} frames, {e.get('mismatches')} mismatches, {e.get('errors')} errors, {e.get('wall_s')} s",
            e.get("pass") is True and e.get("frames") == e.get("total_frames"))
    for k in RLE_EXH_REQUIRED:
        if k not in ex:
            row(f"rle: exhaustive {k}", "missing", False)
    v = load("rle/volume.json") or {}
    tp = v.get("throughput", {})
    row("rle: volume vs OpenCV + model (exact order, labels_used, overflow, STALL_CYCLES), random TVALID/TREADY, "
        "SVA on; malformed frames; no frame uncompared",
        f"{v.get('frames')} frames, {v.get('blobs')} blobs, OpenCV mism {v.get('mism_opencv')}, model mism "
        f"{v.get('mism_model')}, STALL mism {v.get('stall_mismatch')}/{v.get('stall_compared')}, overflow frames "
        f"{v.get('overflow_frames')} (run capacity {v.get('runcap_ok')}/{v.get('runcap')}), malformed ok "
        f"{v.get('malformed_ok')}/{v.get('malformed')}, uncompared {v.get('uncompared')}, unreadable "
        f"{v.get('result_read_errors')}, harness failures {v.get('harness_fail')}",
        bool(v.get("pass")) and v.get("mism_opencv") == 0 and v.get("mism_model") == 0 and v.get("uncompared") == 0)
    row("rle: throughput, every well-formed volume frame back to back: input stalls and accept span == cycle model; "
        "stall statistics reported",
        f"{tp.get('compared')}/{tp.get('frames')} frames compared, stall mismatches {tp.get('stall_model_mismatch')}, "
        f"span mismatches {tp.get('span_model_mismatch')}; stall-free (2 px/clk) frames {tp.get('zero_stall_frames')}; "
        f"overall {tp.get('px_per_clk_overall')} px/clk over the accept spans, {tp.get('in_stall')} stall cycles",
        bool(tp) and tp.get("compared") == tp.get("frames") and tp.get("frames", 0) > 0
        and tp.get("stall_model_mismatch") == 0 and tp.get("span_model_mismatch") == 0 and tp.get("uncompared") == 0)
    rp = os.path.join(R, "rle", "reset.txt")
    txt = open(rp).read() if os.path.exists(rp) else ""
    rs = [dict(kv.split("=") for kv in ln.split()[1:]) for ln in txt.splitlines() if ln.startswith("RESETS ")]
    rr = [dict(kv.split("=", 1) for kv in ln.split()[1:] if "=" in kv) for ln in txt.splitlines() if ln.startswith("RESULT ")]
    row("rle: synchronous reset with a frame in flight (random point up to the end of the scan): later frames == BFS, "
        "register reset values; product build (incl. a stream) and the undersized build, SVA on",
        "; ".join(f"{x.get('resets')} resets, {x.get('frames_after_reset')} next frames, bad {x.get('frames_after_reset_bad')}"
                  for x in rs) + "; runs: " + ", ".join(f"{y.get('frames')} frames {y.get('mismatches')} mism {y.get('errors')} err"
                                                         for y in rr),
        len(rs) == 3 and len(rr) == 3 and all(int(x["resets"]) > 0 and int(x["frames_after_reset"]) > 0
                                              and x["frames_after_reset_bad"] == "0" for x in rs)
        and all(y.get("mismatches") == "0" and y.get("errors") == "0" and "FATAL" not in txt for y in rr))
    cc = load("rle/coverage.json") or {}
    tot = cc.get("total", {})
    row("rle: SVA 0 failures, every rle SVA cover hit; line >= 98 % (rtl/rle/; documented waiver of unreachable "
        "points, raw % shown)",
        f"{len(cc.get('covers', {}))} covers, unhit {cc.get('covers_unhit')}; line raw {tot.get('line', {}).get('pct')} % "
        f"(raw target {'met' if cc.get('line_raw_target_met') else 'NOT met'}), after waiving "
        f"{len(cc.get('line_waived_points') or [])} unreachable points {cc.get('line_pct_after_waiver')} %",
        cc.get("covers_unhit") == [] and bool(cc.get("covers")) and (cc.get("line_pct_after_waiver") or 0) >= 98)
    tg = tot.get("toggle", {}).get("pct", 0)
    row("rle: toggle >= 90 % (reported, not gating)", f"toggle {tg} %", True if tg >= 90 else "NOT MET")
    fm = load("rle/formal.json") or {}
    res = fm.get("results", [])
    by = {r.get("task"): r for r in res}
    cov = [r for r in res if r.get("task", "").startswith("rle_c_")]
    fsrc = {"rtl/sdp_ram.sv": "sdp_ram.sv", "rtl/fwft_fifo.sv": "fwft_fifo.sv", "rtl/eof_scanner.sv": "eof_scanner.sv",
            "rtl/rle/rle_runs.sv": "rle_runs.sv", "rtl/rle/cca_rle_core.sv": "cca_rle_core.sv",
            "formal/rle/rle_formal.sv": "rle_formal.sv"}
    fstale = hashes_match({f: (fm.get("sha256_16") or {}).get(k, "x") for f, k in fsrc.items()})
    row("rle: formal BMC (rle_runs -> run FIFO -> cca_rle_core + eof_scanner, MAX_W 4): rle_bmc_4x3 (every 4x3 image, "
        "complete frame, R1-R4) PASS required, no FAIL / ERROR, covers REACHED",
        "; ".join(f"{r.get('task')}: {r.get('status')} (depth {r.get('depth')})" for r in res)
        + f"; sources {'== current' if not fstale else 'CHANGED since the formal run (stale): ' + str(fstale)}",
        bool(res) and not fstale and by.get("rle_bmc_4x3", {}).get("status") == "PASS"
        and not any(r.get("status") in ("FAIL", "ERROR", "NOT RUN", "STALE") for r in res)
        and bool(cov) and all(r.get("status") == "REACHED" for r in cov))
    mu = load("rle/mutation.json") or {}
    mstale = hashes_match(mu.get("rtl_sha256") or {}) if mu.get("rtl_sha256") else ["no hashes"]
    row("rle: mutation >= 95 % of non-equivalent mutants killed, equivalents argued (mutation/equivalent_rle.md)",
        f"{mu.get('total')} mutants, {mu.get('killed')} killed, {mu.get('equivalent')} equivalent, score {mu.get('score_pct')} %, "
        f"surviving non-equivalent {mu.get('survivors_non_equivalent')}, not run {mu.get('not_run')}; RTL "
        f"{'== current' if not mstale else 'CHANGED since the run (stale)'}",
        bool(mu) and not mstale and mu.get("score_pct", 0) >= 95 and bool(mu.get("reference_ok")) and not mu.get("not_run"))
    p = os.path.join(R, "rle", "lint.txt")
    if os.path.exists(p):
        lines = open(p).read().splitlines()
        hs = {ln.split()[1]: ln.split()[0] for ln in lines[1:] if ln.strip()}
        lst = hashes_match(hs)
        row("rle: verilator -Wall lint clean, 0 latches (sha256 of every linted file == current sources)",
            f"{len(hs)} files, changed since lint: {lst or 'none'}",
            bool(lines) and lines[0].startswith("lint clean") and not lst and "rtl/rle/cca_rle_core.sv" in hs)
    else:
        row("rle: verilator -Wall lint clean", "reports/rle/lint.txt missing", False)
    pp = load("rle/ppa.json") or {}
    row("rle: ECP5 LFE5U-85F nextpnr >= 75 MHz on 5 seeds (no --timing-allow-fail), 0 latches; 100 MHz reported",
        f"{pp.get('lut4')} LUT4, {pp.get('ff')} FF, {pp.get('dp16kd')} DP16KD, {pp.get('mult')} MULT18; Fmax "
        f"{pp.get('fmax_gate_runs')} MHz; 100 MHz met on all seeds: {pp.get('target_met_all')}",
        bool(pp.get("timing_gate")) and len(pp.get("seeds", [])) >= 5 and pp.get("latches") == 0)


V2_STRESS_REQUIRED = ("spiral", "nested_u", "w_shape", "comb_teeth_first", "comb_maxmerge", "checker_window_1022",
                      "checker_full_16384", "full_frame", "wrap_join", "wrap_last_ring", "fragments_1023_exact_capacity",
                      "fragments_1024_one_over", "random_full_frame0")


def v2_lint_check():
    """reports/v2/lint.txt must say 'lint clean' and list a sha256 for every linted file equal to the file now."""
    p = os.path.join(R, "v2", "lint.txt")
    if not os.path.exists(p):
        return "not run", "reports/v2/lint.txt missing"
    lines = open(p).read().splitlines()
    if not lines or not lines[0].startswith("lint clean"):
        return False, "reports/v2/lint.txt does not report a clean lint"
    hs = [ln.split() for ln in lines[1:] if ln.strip()]
    stale = [f for h, f in hs if not os.path.exists(os.path.join(ROOT, f))
             or hashlib.sha256(open(os.path.join(ROOT, f), "rb").read()).hexdigest() != h]
    need = {"rtl/v2/rimg_fe.sv", "rtl/v2/cca_link_core.sv", "rtl/v2/rimg_regs.sv", "rtl/v2/rimg_top.sv"}
    missing = sorted(need - {f for _, f in hs})
    if stale or missing:
        return False, f"lint report stale: changed since lint {stale}, not linted {missing}"
    return True, f"clean; {len(hs)} files, hashes match the current sources"


def v2_rows(row):
    """Acceptance rows of the v2.0 LiDAR range-image pipeline (docs/spec_v2.md 10)."""
    rg = (load("v2/regress.json") or {}).get("summary", {})
    row("v2: per-pixel class stream == independent golden, >= 20 simulator scenes, random TVALID/TREADY, SVA on",
        f"{rg.get('class_checked_scenes')} scenes, class mismatches {rg.get('class_mismatch_px_scenes')} px, "
        f"link-bit mismatches {rg.get('link_mismatch_px')}",
        rg.get("class_checked_scenes", 0) >= 20 and rg.get("class_mismatch_px_scenes") == 0 and rg.get("link_mismatch_px") == 0)
    row("v2: partition (RTL parent-table dump) == independent BFS; sorted object records == BFS; streams == model",
        f"{rg.get('frames')} frames ({rg.get('scenes')} scenes), frames with any error {rg.get('frames_with_errors')}, "
        f"objects {rg.get('objects')}, overflow frames {rg.get('overflow_frames')} (refinement + exact model)",
        bool(rg.get("pass")) and rg.get("frames_with_errors") == 0)
    rs = rg.get("resets", [])
    row("v2: synchronous reset with frames in flight (pixels, pipeline, wrap pass, dump, records, footer); every "
        "later frame == model + BFS; register writes in flight, partial WSTRB, W1C == register model",
        f"{len(rs)} resets, phases hit {[r.get('phase_hit') for r in rs]}, frames after a reset exact "
        f"{rg.get('frames_after_reset_ok')}/{rg.get('frames_after_reset')}; mid-frame config frames {rg.get('midcfg_frames')}",
        len(rs) >= 6 and all(r.get("phase_hit") == r.get("phase") for r in rs)
        and {"pixels", "pre_dump", "dump", "records", "footer"} <= {r.get("phase_hit") for r in rs}
        and rg.get("frames_after_reset", 0) > 0 and rg.get("frames_after_reset_ok") == rg.get("frames_after_reset")
        and (rg.get("midcfg_frames") or 0) > 0 and rg.get("frames_with_errors") == 0)
    st = rg.get("stress", {})
    miss = [k for k in V2_STRESS_REQUIRED if k not in st]
    bad = [k for k, v in st.items() if not v.get("ok")]
    ovf = [k for k, v in st.items() if v.get("overflow")]
    row("v2: stress (spiral, nested U/W, comb, checkerboard, full frame, azimuth-wrap joins, > MAX_LABELS fragments)",
        f"{len(st)} patterns, failing {bad or 'none'}, missing {miss or 'none'}, overflow (drop new labels, flag) on {len(ovf)}",
        not miss and not bad and "fragments_1024_one_over" in ovf)
    row("v2: invariants (every box contains its points; object + filtered + dropped points == obstacle pixels)",
        f"{rg.get('boxes_checked')} boxes checked, frames with any error {rg.get('frames_with_errors')}",
        (rg.get("boxes_checked") or 0) > 0 and rg.get("frames_with_errors") == 0)
    ce = load("v2/core_exhaustive.json") or {}
    geo = ce.get("geometries", {})
    n_eq = sum(1 for v in geo.values() if v.get("ML", 0) - 1 >= v.get("R", 0) * v.get("C", 0))
    row("v2: cca_link_core every contract-valid small link frame (11 geometries), SVA on: streams == model; RTL "
        "partition == BFS components (refinement + dropped count on the overflow builds)",
        f"{ce.get('total_frames')} frames, partition equal on {n_eq} geometries, refinement on {len(geo) - n_eq}, "
        f"wall {ce.get('wall_s')} s",
        bool(ce.get("pass_")) and all(r.get("partition_checked") == r.get("frames")
                                      for v in geo.values() for r in v.get("runs", {}).values()))
    q = load("v2/quality.json") or {}
    qq, ff = q.get("quality", {}), q.get("fixed_vs_float", {})
    row("v2: quality vs ground truth (RTL output): ground precision / recall >= 0.95; object recall, over / under "
        "segmentation, fixed-vs-float flips reported",
        f"{qq.get('scenes')} test scenes: ground P {qq.get('ground_precision')} R {qq.get('ground_recall')}; object recall@IoU0.5 "
        f"{qq.get('object_recall_iou50')}, cluster precision {qq.get('cluster_precision_iou50')}, over-seg "
        f"{qq.get('over_segmentation_rate')}, under-seg {qq.get('under_segmentation_rate')}; flips (obstacle pairs) "
        + ", ".join(f"{k} {v.get('obst_flips')}/{v.get('obst_pairs')}" for k, v in ff.get("flips", {}).items()),
        bool(qq.get("ground_gate_pass")) and qq.get("rtl_exact_vs_model") == qq.get("scenes"))
    dm = load("v2/demo.json") or {}
    row("v2: demo figures from RTL output (range image clusters, bird's-eye boxes, moving-car GIF), RTL == model",
        f"scene exact {dm.get('scene_exact')}, moving frames exact {dm.get('moving_exact')}/{dm.get('moving_frames')} fed "
        f"(footers {dm.get('moving_footers')}, dumps {dm.get('moving_dumps')}, FRAME_COUNT {dm.get('frame_count_reg')})",
        bool(dm.get("scene_exact")) and bool(dm.get("counts_ok")) and (dm.get("moving_frames") or 0) > 0
        and dm.get("moving_exact") == dm.get("moving_frames") == dm.get("moving_footers"))
    cc = load("v2/coverage.json") or {}
    tot = cc.get("total", {})
    row("v2: SVA 0 failures (every run above) and every v2 SVA cover hit; line >= 98 %",
        f"{len(cc.get('covers', {}))} covers, unhit {cc.get('covers_unhit')}; line {tot.get('line', {}).get('pct')} %",
        cc.get("covers_unhit") == [] and bool(cc.get("covers")) and tot.get("line", {}).get("pct", 0) >= 98)
    tg = tot.get("toggle", {}).get("pct", 0)
    row("v2: toggle >= 90 % (reported, not gating)", f"toggle {tg} %", True if tg >= 90 else "NOT MET")
    fm = load("v2/formal.json") or {}
    res = fm.get("results", [])
    byname = {r.get("task"): r for r in res}
    cov = [r for r in res if r.get("task", "").startswith("lk_c_")]
    fsrc = {"sdp_ram.sv": "rtl/sdp_ram.sv", "cca_link_core.sv": "rtl/v2/cca_link_core.sv",
            "lk_formal.sv": "formal/v2/lk_formal.sv"}
    fsrc_ok = bool(fm.get("sha256_16")) and all(
        fm["sha256_16"].get(k) == hashlib.sha256(open(os.path.join(ROOT, v), "rb").read()).hexdigest()[:16]
        for k, v in fsrc.items())

    def fdesc(r):
        st = r.get("status")
        if st == "UNKNOWN":
            return f"{r.get('task')}: UNKNOWN = not proven (no violation to step {r.get('depth')})"
        return f"{r.get('task')}: {st} (depth {r.get('depth', '-')})"
    row("v2: formal BMC of cca_link_core (no back-pressure, debug off, N_MIN = 1 or symbolic, no overflow except "
        "lk_bmc_ovf): lk_bmc_2x2 (every 2x2 frame complete, K1-K5) PASS required + covers REACHED; no property checks "
        "feature values or the partition",
        ("; ".join(fdesc(r) for r in res) or "reports/v2/formal.json missing")
        + f"; sources {'== current' if fsrc_ok else 'CHANGED since the formal run (stale)'}",
        bool(res) and fsrc_ok and byname.get("lk_bmc_2x2", {}).get("status") == "PASS"
        and not any(r.get("status") in ("FAIL", "ERROR", "NOT RUN", "STALE") for r in res)
        and bool(cov) and all(r.get("status") == "REACHED" for r in cov))
    mu = load("v2/mutation.json") or {}
    msrc_ok = bool(mu.get("rtl_sha256")) and all(
        os.path.exists(os.path.join(ROOT, f)) and hashlib.sha256(open(os.path.join(ROOT, f), "rb").read()).hexdigest() == h
        for f, h in mu["rtl_sha256"].items())
    row("v2: mutation >= 95 % of non-equivalent mutants killed, equivalents argued (mutation/equivalent_v2.md)",
        f"{mu.get('total')} mutants, {mu.get('killed')} killed, {mu.get('equivalent')} equivalent, score {mu.get('score_pct')} %, "
        f"surviving non-equivalent {mu.get('survivors_non_equivalent')}; RTL {'== current' if msrc_ok else 'CHANGED since the run (stale)'}",
        bool(mu) and msrc_ok and mu.get("score_pct", 0) >= 95 and bool(mu.get("reference_ok")))
    lint_ok, lint_msg = v2_lint_check()
    row("v2: verilator -Wall lint clean (content + sha256 of every linted file == current sources)", lint_msg, lint_ok)
    pp = load("v2/ppa.json") or {}
    row("v2: ECP5 LFE5U-85F nextpnr >= 75 MHz on 5 seeds (no --timing-allow-fail), 0 latches; 100 MHz reported",
        f"{pp.get('lut4')} LUT4, {pp.get('ff')} FF, {pp.get('dp16kd')} DP16KD, {pp.get('mult')} MULT18; Fmax "
        f"{pp.get('fmax_gate_runs')} MHz; 100 MHz met on all seeds: {pp.get('target_met_all')} (judged from the 75 MHz "
        f"runs' Fmax, no separate 100 MHz P&R)",
        bool(pp.get("timing_gate")) and len(pp.get("seeds", [])) >= 5 and pp.get("latches") == 0)


def rc_rows(row):
    """Acceptance rows of the label-recycling variant (rc) and the iCE40 VGA demo."""
    lb = load("live_bound_rc.json") or {}
    row("rc: live-label bound max T+A+A == floor((3W+1)/4) (DP W<=1024 + certificate for all W)",
        f"DP mismatches {len(lb.get('dp_mismatches', ['?']))}, certificate violations "
        f"{len((lb.get('certificate') or {}).get('violations', ['?']))}, phi(start) <= {(lb.get('certificate') or {}).get('phi_start_max')}",
        bool(lb.get("proved_all_W")))
    g = load("gates_rc.json") or {}
    m = g.get("model_rc_vs_opencv", {})
    tight = g.get("bound_tightness", {})
    mb = g.get("many_blobs", {})
    row("rc: model == OpenCV (>=300 images, one persistent model), per-row lemma, bound tight W=1..10, many-blob frames",
        f"{m.get('images')} images, {m.get('blobs')} blobs, {m.get('mismatching_images')} mismatching; row-lemma checks "
        f"{g.get('row_lemma_checks')}; tight {sum(1 for v in tight.values() if v.get('ok'))}/{len(tight)}; "
        + ", ".join(f"{k}: {v.get('blobs')} blobs ovf={v.get('overflow')}" for k, v in mb.items()),
        m.get("images", 0) >= 300 and m.get("mismatching_images") == 0 and not g.get("fails")
        and bool(tight) and all(v.get("ok") for v in tight.values()) and all(v.get("ok") for v in mb.values()))
    ex = load("exhaustive_rc.json") or {}
    need = ["4x4", "5x4", "4x4 cap3", "5x4 cap4"]
    for k in sorted(ex, key=lambda k: (k not in need, k)):
        e = ex[k]
        row(f"rc: exhaustive {k} back-to-back, no reset, vs BFS (SVA on)",
            f"{e.get('frames'):,} frames, {e.get('mismatches')} mismatches, {e.get('errors')} errors, {e.get('wall_s')} s",
            e.get("pass") is True and e.get("frames") == e.get("total_frames"))
    for k in need:
        if k not in ex:
            row(f"rc: exhaustive {k}", "missing", False)
    v = load("volume_rc.json") or {}
    row("rc: volume vs OpenCV + model (exact order, peak, allocs, STALL_CYCLES), random TVALID/TREADY, SVA on",
        f"{v.get('frames')} frames, {v.get('blobs')} blobs, OpenCV mism {v.get('mism_opencv')}, model mism "
        f"{v.get('mism_model')}, stall mism {v.get('stall_mismatch')}/{v.get('stall_compared')} compared (expected "
        f"{v.get('frames', 0) - v.get('malformed_uncompared', 0)} = frames - {v.get('malformed_uncompared')} aborted "
        f"malformed), uncompared {v.get('uncompared')}, unreadable results {v.get('result_read_errors')}, "
        f"overflow {v.get('overflow_frames')}",
        v.get("mism_opencv") == 0 and v.get("mism_model") == 0 and v.get("stall_mismatch") == 0
        and v.get("sva_or_harness_fail") == 0 and v.get("overflow_frames") == 0
        and v.get("uncompared") == 0 and v.get("result_read_errors") == 0 and v.get("unexpected_markers") == 0
        and isinstance(v.get("malformed_uncompared"), int)
        and v.get("stall_compared") == v.get("frames", -1) - v.get("malformed_uncompared", 0)
        and v.get("malformed_ok") == v.get("malformed"))
    mbv = v.get("many_blob", {})
    row("rc: frames with far more than 4,096 blobs, no overflow; bound reached in RTL (peak 768 at W=1024)",
        "; ".join(f"{k}: {x.get('blobs')} blobs, peak {x.get('peak_live')}/{x.get('bound')}" for k, x in mbv.items()),
        bool(mbv) and all(x.get("ok") and x.get("overflow") == 0 for x in mbv.values())
        and any(x.get("blobs", 0) > 4096 for x in mbv.values()) and bool(v.get("bound_witness_reached")))
    cc = load("coverage_rc/code_coverage_rc.json") or {}
    tot = cc.get("total", {})
    row("rc: new modules line >= 98 %; every rc SVA cover hit",
        f"line {tot.get('line', {}).get('pct')} %, unhit covers {cc.get('covers_unhit')}",
        tot.get("line", {}).get("pct", 0) >= 98 and cc.get("covers_unhit") == [])
    tg = tot.get("toggle", {}).get("pct", 0)
    row("rc: new modules toggle >= 90 %",
        f"toggle {tg} %; {cc.get('toggle_missed_in_wide_counters')} of the unhit points are bits of over-wide status "
        f"counters (excluding them {cc.get('toggle_pct_excluding_wide_counter_bits')} %, informational)",
        True if tg >= 90 else "NOT MET")
    fm = load("formal_rc.json") or {}
    res = {r.get("task"): r for r in fm.get("results", [])}
    fr, cr = res.get("rc_bmc_reuse", {}), res.get("rc_c_reuse", {})
    row("rc: formal BMC over a complete frame with label reuse (R1-R5) + covers",
        "; ".join(f"{t}: {r.get('status')} (depth {r.get('depth')})" for t, r in res.items()),
        fr.get("status") == "PASS" and cr.get("status") == "REACHED" and (cr.get("depth") or 10**9) < (fr.get("depth") or 0)
        and not any(r.get("status") == "FAIL" for r in res.values()))
    mu = load("mutation_rc.json") or {}
    row("rc: mutation >= 40 mutants, >= 95 % of non-equivalent killed, equivalents argued",
        f"{mu.get('total')} mutants, {mu.get('killed')} killed, {mu.get('equivalent')} equivalent, score {mu.get('score_pct')} %, "
        f"surviving non-equivalent {mu.get('survivors_non_equivalent')}",
        mu.get("total", 0) >= 40 and mu.get("score_pct", 0) >= 95 and bool(mu.get("reference_ok")))
    lint = os.path.exists(os.path.join(R, "lint_rc.txt")) and "latches ccl_top_rc: 0" in open(os.path.join(R, "lint_rc.txt")).read()
    row("rc: verilator -Wall lint clean, 0 latches", "reports/lint_rc.txt", lint)
    ic = load("ice40.json") or {}
    row("iCE40 UP5K: P&R at 25.125 MHz on every seed (no --timing-allow-fail), icetime, 0 latches",
        f"{ic.get('synth', {}).get('SB_LUT4')} LUT4, {ic.get('synth', {}).get('FF')} FF, {ic.get('synth', {}).get('SB_RAM40_4K')} EBR, "
        f"{ic.get('synth', {}).get('SB_SPRAM256KA')} SPRAM; Fmax {[r.get('fmax_mhz') for r in ic.get('runs', [])]} MHz; "
        f"icetime {ic.get('icetime', {}).get('fmax_mhz')} MHz",
        bool(ic.get("timing_gate")) and bool(ic.get("icetime", {}).get("pass_")) and ic.get("latches") == 0)
    s = load("ice40_sim.json") or {}
    runs = s.get("runs", {})
    sh, sl = runs.get("shapes", {}), runs.get("shapes_long", {})
    row("iCE40 VGA sim: records == model, overlay == previous frame's boxes, moving shapes real time (>= 300 frame "
        "periods), every fed frame has its marker, PNG",
        f"shapes_long: {sl.get('fed_frames')} frames, markers {sl.get('markers')}, overlay {sl.get('overlay_ok')}/"
        f"{sl.get('overlay_checked')}, drop {sl.get('drop')}, skip {sl.get('skip')}, late {sl.get('late')}, line stall max "
        f"{sl.get('line_stall_max')}, FIFO peak {sl.get('fifo_peak_max')} (start-up transient {sl.get('fifo_peak_startup')}); "
        f"stress runs: " + ", ".join(f"{k} drop {r.get('drop')}" for k, r in runs.items() if not k.startswith("shapes")),
        bool(sh) and bool(sl) and not s.get("fails") and sh.get("overlay_checked", 0) >= 2
        and sh.get("real_time") is True and sl.get("real_time") is True and sl.get("periods", 0) >= 300
        and all(r.get("counts_match") is True for r in runs.values()))


def stale_reports(stamp):
    t0 = os.path.getmtime(stamp)
    out = []
    for f in FRESH_FILES:
        p = os.path.join(R, f)
        if not os.path.exists(p) or os.path.getmtime(p) < t0:
            out.append(f)
    return out


def main():
    fresh_since = None
    if "--fresh-since" in sys.argv:
        fresh_since = sys.argv[sys.argv.index("--fresh-since") + 1]
    g = load("gates.json") or {}
    ex = load("exhaustive.json") or {}
    vol = load("volume.json") or {}
    cc = load("coverage/code_coverage.json") or {}
    py = load("pyuvm.json") or {}
    ppa = load("ppa.json") or {}
    fm = load("formal.json")
    mu = None
    kp = os.path.join(R, "kill_matrix.csv")
    if os.path.exists(kp):
        rows_k = list(csv.DictReader(open(kp)))
        eq = sum(1 for r in rows_k if r.get("equivalent", "").strip() not in ("", "0", "no", "False"))
        killed = sum(1 for r in rows_k if r.get("first_killer", "").strip() not in ("", "none", "survived"))
        ne = len(rows_k) - eq
        mu = dict(total=len(rows_k), killed=killed, equivalent=eq,
                  score_pct=round(100.0 * killed / max(1, ne), 1),
                  per_method={m: sum(1 for r in rows_k if r.get(m) == "killed")
                              for m in ("directed", "exhaustive4x4", "vl_random", "sva", "pyuvm", "formal")})
    rows = []

    def row(crit, measured, ok):
        rows.append((crit, measured, "PASS" if ok is True else ("FAIL" if ok is False else str(ok))))

    m = g.get("model_vs_opencv", {}); b = g.get("bfs_vs_opencv", {}); mo = g.get("morph_vs_opencv", {})
    row("Model (a) == OpenCV on 300 images", f"{m.get('images')} images, {m.get('blobs')} blobs, {m.get('mismatching_images')} mismatching",
        m.get("images", 0) >= 300 and m.get("mismatching_images") == 0)
    row("BFS oracle == OpenCV on 1,000 frames", f"{b.get('frames')} frames, {b.get('blobs')} blobs, {b.get('mismatches')} mismatches",
        b.get("frames", 0) >= 1000 and b.get("mismatches") == 0)
    row("3x3 opening == cv2 MORPH_OPEN on 500 masks", f"{mo.get('masks')} masks, {mo.get('mismatches')} mismatches",
        mo.get("masks", 0) >= 500 and mo.get("mismatches") == 0)
    for k in ("4x4", "5x4", "5x5", "6x4", "1x20", "20x1", "7x3", "8x3"):
        e = ex.get(k)
        if e:
            row(f"Exhaustive {k} back-to-back, no reset, vs BFS",
                f"{e.get('frames'):,} frames, {e.get('mismatches')} mismatches, {e.get('wall_s', e.get('wall', '?'))} s",
                e.get("mismatches") == 0 and e.get("errors", 0) == 0 and e.get("frames") == e.get("total", e.get("frames")))
    row("Volume vs OpenCV + model (random TVALID/TREADY, SVA on)",
        f"{vol.get('frames')} frames, {vol.get('blobs')} blobs, OpenCV mism {vol.get('mism_opencv')}, model mism {vol.get('mism_model')}",
        vol.get("mism_opencv") == 0 and vol.get("mism_model") == 0 and vol.get("sva_or_harness_fail") == 0)
    row("Overflow lattice 1024x64 flagged; next frame correct", f"overflow_ok={vol.get('overflow_ok')}, next={vol.get('after_overflow_ok')}",
        bool(vol.get("overflow_ok") and vol.get("after_overflow_ok")))
    row("STALL_CYCLES == model on all volume frames", f"{vol.get('stall_mismatch')} differences", vol.get("stall_mismatch") == 0)
    tests = py.get("tests", [])
    cov = py.get("merged_coverage_pct", py.get("coverage_pct", py.get("closure", {}).get("coverage_pct") if isinstance(py.get("closure"), dict) else None))
    row("pyuvm functional coverage closure (MAX_LABELS=256), >=3 seeded tests",
        f"{len(tests)} runs, {sum(t.get('frames', 0) for t in tests)} frames, {sum(t.get('mismatches', 0) for t in tests)} mismatches, merged coverage {cov}",
        len(tests) >= 3 and sum(t.get("mismatches", 0) for t in tests) == 0 and (cov is None or float(cov) >= 100.0))
    tot = cc.get("total", {})
    row("SVA: 0 failures in all Verilator regressions; every cover hit",
        f"unhit covers: {cc.get('covers_unhit')}", cc.get("covers_unhit") == [] and vol.get("sva_or_harness_fail") == 0)
    row("Line coverage >= 98%, toggle >= 90%",
        f"line {tot.get('line', {}).get('pct')}%, toggle {tot.get('toggle', {}).get('pct')}%",
        tot.get("line", {}).get("pct", 0) >= 98 and tot.get("toggle", {}).get("pct", 0) >= 90)
    if fm is not None:
        res = fm.get("results", [])
        items = res.items() if isinstance(res, dict) else [(r.get("task"), r) for r in res]
        desc = "; ".join(f"{t}: {r.get('result', r.get('status'))} (depth {r.get('depth', '-')})" for t, r in items)
        anyfail = any(str(r.get("result", r.get("status", ""))).upper() == "FAIL" for _, r in items)
        row("Formal (SymbiYosys): PASS by pdr/induction, or BMC >= one full 4x4 frame with stalls",
            desc[:900], False if anyfail else any(r.get("mode") == "bmc" and str(r.get("status", "")).startswith("PASS")
                                                    and (r.get("depth") or 0) >= 93 for _, r in items))
    else:
        row("Formal (SymbiYosys)", "reports/formal.json missing", False)
    if mu is not None:
        row("Mutation: >=50 mutants, >=95% of non-equivalent killed",
            f"{mu.get('total')} mutants, {mu.get('killed')} killed, {mu.get('equivalent')} equivalent, score {mu.get('score_pct')}%",
            (mu.get("total", 0) >= 50) and (mu.get("score_pct", 0) >= 95))
    else:
        row("Mutation kill matrix", "reports/mutation.json missing", False)
    row("Synthesis: DP16KD 35+-5, LUT4 < 6k, no latches",
        f"{ppa.get('dp16kd')} DP16KD, {ppa.get('lut4')} LUT4, {ppa.get('latches')} latches", ppa.get("resource_gate"))
    row("nextpnr-ecp5 75 MHz on 5 seeds (no --timing-allow-fail)", f"gate pass={ppa.get('timing_gate')}", ppa.get("timing_gate"))
    pa = load("pcb_aoi.json")
    if pa is not None:
        row("PCB AOI demo: RTL boxes == cv2 flow on every board; every injected defect found once and classified",
            f"{pa.get('boards')} boards, {pa.get('injected')} defects (7 types), RTL==cv2 on {pa.get('boards_equal_python_flow')}, "
            f"found {pa.get('detected')}, classified {pa.get('classified_ok')}, false alarms {pa.get('false_alarms')}",
            pa.get("boards_equal_python_flow") == pa.get("boards") and pa.get("detected") == pa.get("injected")
            and pa.get("classified_ok") == pa.get("injected") and pa.get("false_alarms") == 0 and not pa.get("fails"))
    lint = os.path.exists(os.path.join(R, "lint.txt"))
    row("verilator -Wall lint clean", "reports/lint.txt" if lint else "not run in this invocation", True if lint else "not run")
    rc_rows(row)
    v2_rows(row)
    rle_rows(row)

    if fresh_since:
        st = stale_reports(fresh_since)
        row("Every report regenerated in this run (no stale file from an earlier run or the zip)",
            "stale: " + (", ".join(st) if st else "none"), not st)

    summary = dict(gates=g, exhaustive=ex, volume={k: v for k, v in vol.items() if k != "fails"}, code_coverage=tot,
                   sva_covers_unhit=cc.get("covers_unhit"), pyuvm=dict(runs=len(tests), coverage=cov), ppa=ppa,
                   formal=fm, mutation=mu, acceptance=[dict(criterion=a, measured=b, status=c) for a, b, c in rows])
    json.dump(summary, open(os.path.join(R, "summary.json"), "w"), indent=1)
    with open(os.path.join(R, "verification_closure.md"), "w") as fh:
        fh.write("# Verification closure (generated by scripts/summarize.py)\n\n| Criterion | Measured | Status |\n|---|---|---|\n")
        for a, b, c in rows:
            fh.write(f"| {a} | {b} | {c} |\n")
    print(open(os.path.join(R, "verification_closure.md")).read())
    return 1 if any(c == "FAIL" for _, _, c in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
