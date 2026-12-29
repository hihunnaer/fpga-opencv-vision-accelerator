"""Collect every report under build/ into build/reports/summary.md and exit nonzero
if any gate is missing or failed. Run last in `make all`."""
import glob, json, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
R = os.path.join(ROOT, "build", "reports")
rows, ok_all = [], True


def load(p):
    try:
        return json.load(open(p))
    except Exception:
        return None


def add(name, ok, detail):
    global ok_all
    ok_all &= bool(ok)
    rows.append((name, "PASS" if ok else "FAIL", detail))


g = load(f"{R}/golden_vs_cv2.json")
add("golden FAST vs cv2 " + (g or {}).get("cv2_version", "?"), g and g["mismatch_combos"] == 0,
    g and f"{g['combos']} image/t/NMS/IPP combos, {g['keypoints']:,} keypoints, {g['mismatch_combos']} mismatching")
g = load(f"{R}/golden_selftest.json")
add("golden self-tests", g and all(v for k, v in g.items() if k.endswith("ok") or k.startswith("smooth")),
    g and f"smooth==cv2.filter2D, {g['brief_scalar_checked']} scalar BRIEF, {g['admit_vs_cycle_sim_cases']} drop-model cases, Hamming==cv2")
g = load(f"{R}/golden_v2.json")
add("v2 golden: pyrDown & FAST-on-pyramid vs cv2", g and g.get("pass"),
    g and f"pyrDown {g['pyr_cases']} cases / {g['pyr_mismatch']} mism; FAST on levels {g['fast_on_pyr_cases']} cases, "
          f"{g['fast_on_pyr_keypoints']:,} kps / {g['fast_on_pyr_mismatch']} mism; bin vs cv2.ORB within+-1 {g['orb_angle_within1']:.4f}")
g = load(f"{R}/pyr_unit.json")
add("v2 unit: streaming pyrDown RTL vs cv2.pyrDown", g and g.get("pass") and g["mismatches"] == 0 and g["frames"] >= 800,
    g and f"{g['frames']} frames, L1 {g['level1_pixels']:,} px, L2 {g['level2_pixels']:,} px, {g['mismatches']} mismatches")
g = load(f"{R}/orb_unit.json")
add("v2 unit: orientation + steered BRIEF RTL vs golden", g and g["mismatches"] == 0 and g["counter_mismatches"] == 0 and g["frames"] >= 195,
    g and f"{g['frames']} frames, {g['keypoints']:,} records, {g['valid_desc']:,} valid desc, {g['mismatches']} mismatches")
g = load(f"{R}/knn_golden.json")
add("kNN/ratio golden vs cv2 knnMatch", g and g.get("pass"), g and f"{g['queries']} queries, dist mismatch {g['dist_mismatch']}")
g = load(os.path.join(ROOT, "build/fast_unit/report.json"))
add("unit: FAST+NMS RTL", g and g["mismatch"] == 0 and g["pin_err"] == 0 and g["runs"] >= 5440,
    g and f"{g['runs']} frame-runs, {g['kps']:,} keypoints, {g['mismatch']} mismatches, LAT={g['lat']}")
log = os.path.join(ROOT, "build/brief_unit.log")
txt = open(log).read() if os.path.exists(log) else ""
add("unit: BRIEF RTL (25, 31)", txt.rstrip().endswith("PASS"),
    " ; ".join(l.strip() for l in txt.splitlines() if "PATCH=" in l and "descriptors compared" in l))
# minimum frame counts of a FULL (non --quick) regression; a --quick run fails here
MIN_FRAMES = {"parity": 4320, "descriptors": 48, "drops": 71, "stalls": 280, "errors": 756,
              "reset": 270, "tiny": 285, "coverage": 300}
for gate in ["parity", "descriptors", "drops", "stalls", "errors", "reset", "tiny", "coverage"]:
    g = load(f"{R}/{gate}.json")
    ok = g and g["mismatching_frames"] == 0 and not g["failures"] and g["frames"] >= MIN_FRAMES[gate]
    if gate == "coverage" and g:
        ok = ok and g["line_coverage_pct"] >= 95.0
    add(f"system: {gate}", ok, g and g["summary"])
txt = open(os.path.join(ROOT, "build/cocotb.log")).read() if os.path.exists(os.path.join(ROOT, "build/cocotb.log")) else ""
import re as _re
_m = _re.search(r"PASS cocotb: (\d+) tests, 0 failures", txt)
add("cocotb (Icarus): regs, ingress errors, W1C priority", bool(_m) and int(_m.group(1)) >= 3,
    _m.group(0) if _m else "missing/failed")
st = {os.path.basename(d): open(f"{d}/status").read().split()[0] if os.path.exists(f"{d}/status") else "MISSING"
      for d in sorted(glob.glob(os.path.join(ROOT, "build/formal/score_miter_*"))) if os.path.isdir(d)}
need = ["arc0", "arc1", "win", "cmb0", "cmb1", "tail", "hold", "seq"]
fok = all(st.get(f"score_miter_{t}") == "PASS" for t in need)
add("formal: score tree == naive 16x9", fok, ", ".join(f"{t}:{st.get('score_miter_'+t, 'MISSING')}" for t in need))
s = load(f"{R}/synth.json")
if s:
    for b, v in s["builds"].items():
        c = v.get("yosys_cells", {})
        fm = {g: p.get("fmax_mhz") for g, p in v.get("pnr", {}).items()}
        det = (f"LUT4 {c.get('LUT4')}, FF {c.get('TRELLIS_FF')}, DP16KD {c.get('DP16KD')}, "
               f"MULT18 {c.get('MULT18X18D')}; Fmax " +
               ", ".join(f"-{g}: {f:.1f} MHz" for g, f in fm.items() if f))
        gate = all(str(p.get("rc")) == "0" for p in v.get("pnr", {}).values()) and len(fm) > 0
        add(f"synth {b}" + (" (75 MHz gate)" if b == "fast_only" else " (exploratory)"),
            gate if b == "fast_only" else str(v.get("yosys_rc")) == "0", det)
else:
    add("synth", False, "missing")
g = load(f"{R}/match_unit.json")
add("stretch: HW Hamming matcher vs knn golden + cv2 knnMatch",
    g and g.get("mismatches") == 0 and g.get("cv2_dist_mismatch") == 0,
    g and f"{g.get('frames')} frames, {g.get('queries')} queries, mismatches {g.get('mismatches')}, cv2 dist mismatch {g.get('cv2_dist_mismatch')}")
g = load(f"{R}/match_synth.json")
ok = g is not None and all(float(p.get("fmax_mhz", 0)) >= 75.0 for p in g.get("pnr", {}).values()) and len(g.get("pnr", {})) >= 2
add("stretch: matcher synth >= 75 MHz (registered wrapper)", ok,
    g and f"LUT4 {g['yosys_cells']['LUT4']}, FF {g['yosys_cells']['TRELLIS_FF']}, DP16KD {g['yosys_cells']['DP16KD']}; Fmax " +
    ", ".join(f"-{k}: {v.get('fmax_mhz')} MHz" for k, v in g.get("pnr", {}).items()))
# v2 system gates (fbe_top_v2, NLEV=3): minimum frame counts of a full (non --quick) run
MIN_V2 = {"parity": 310, "rotation": 144, "drops": 71, "stalls": 192, "errors": 624, "tiny": 412, "coverage": 300}
for gate, mn in MIN_V2.items():
    g = load(f"{R}/v2_{gate}.json")
    ok = g and g["mismatching_frames"] == 0 and not g["failures"] and g["frames"] >= mn and g.get("result") == "PASS"
    if gate == "coverage" and g:
        ok = ok and g["line_coverage_pct"] >= 95.0
    add(f"v2 system: {gate}", ok, g and g["summary"])
s = load(f"{R}/synth_v2.json")
if s:
    for b, v in s["builds"].items():
        c = v.get("yosys_cells", {})
        for spd, p in sorted(v.get("pnr", {}).items()):
            det = (f"LUT4 {c.get('LUT4')}, FF {c.get('TRELLIS_FF')}, DP16KD {c.get('DP16KD')}, MULT18 {c.get('MULT18X18D')}; "
                   f"-{spd}: {p.get('fmax_mhz', 0):.2f} MHz, nextpnr seed {p.get('seed', 1)}, rc {p.get('rc')}")
            add(f"v2 synth {b} speed -{spd} (75 MHz, no --timing-allow-fail)", str(p.get("rc")) == "0", det)
        need = {"6", "8"} - set(v.get("pnr", {}))
        if need:
            add(f"v2 synth {b}", False, f"missing P&R speeds {sorted(need)}")
else:
    add("v2 synth", False, "missing")
# v3 matcher engine (fbe_bfm): G1 golden vs cv2.BFMatcher, G2 RTL vs golden, ECP5 P&R of the engine
g = load(f"{R}/bfm_golden.json")
add("v3 G1: BFMatcher golden vs cv2.BFMatcher (match/knn2/crossCheck/ratio)",
    g and g.get("pass") and g["mismatches"] == 0 and g["random_cases"] >= 1000 and g["real_cases"] >= 20
    and sum(g["ratio_exhaustive"]["mismatches"].values()) == 0,
    g and f"{g['total_cases']} cases ({g['random_cases']} random, {g['real_cases']} real v2/ORB), "
          f"{g['mismatches']} mismatches, ratio form exhaustive {sum(g['ratio_exhaustive']['mismatches'].values())} mism, cv2 {g['cv2_version']}")
g = load(f"{R}/bfm_unit.json")
_ok = (g is not None and g.get("pass") and g["mismatches"] == 0 and g["cv2_mismatches"] == 0 and not g["sim_errors"]
       and g["cases"] >= 1000 and all(g["per_lanes"].get(L, {}).get("cases", 0) >= 300 for L in ("1", "4", "16"))
       and g["reset_runs"] >= 3 and g["manual_swap_runs"] >= 3 and g["overflow_cases"] >= 3 and g["max_N"] >= 1024
       and g["max_M"] >= 1024 and not g.get("quick"))
add("v3 G2: fbe_bfm RTL vs bfm_frame golden (LANES 1/4/16) + cv2 direct", _ok,
    g and f"{g['cases']} cases / {g['runs']} runs, {g['beats']:,} beats, {g['mismatches']} mismatches; cv2 direct "
          f"{g['cv2_cases']} cases / {g['cv2_mismatches']} mism; per LANES {({k: v['cases'] for k, v in g['per_lanes'].items()})}")
st3 = {os.path.basename(d): open(f"{d}/status").read().split()[0] if os.path.exists(f"{d}/status") else "MISSING"
       for d in sorted(glob.glob(os.path.join(ROOT, "build/formal/bfm_*"))) if os.path.isdir(d)}
need3 = ["merge", "bq", "q1", "q2", "l1", "l1k3", "l2", "l4", "l1g", "ovf", "stall", "symb", "ratio"]
# the proved RTL must be the current RTL: every fbe_bfm*.sv copied into a task's src/ must equal rtl/
_rtl_diff = []
for d in glob.glob(os.path.join(ROOT, "build/formal/bfm_*/src")):
    for f in glob.glob(os.path.join(d, "fbe_bfm*.sv")):
        r = os.path.join(ROOT, "rtl", os.path.basename(f))
        if not os.path.exists(r) or open(f, "rb").read() != open(r, "rb").read():
            _rtl_diff.append(os.path.relpath(f, ROOT))
add("v3 G3 formal: single-pass crossCheck == two-pass definition, ties -> smallest index (sby)",
    all(st3.get(f"bfm_{t}") == "PASS" for t in need3) and not _rtl_diff,
    ", ".join(f"{t}:{st3.get('bfm_' + t, 'MISSING')}" for t in need3)
    + ("; proved RTL differs from rtl/: " + ", ".join(sorted(_rtl_diff)[:4]) if _rtl_diff else "; proved RTL == rtl/"))
s3 = load(f"{R}/bfm_synth.json")
for b, spds in (("bfm_l16", ("6", "8")),):
    v = (s3 or {}).get("builds", {}).get(b)
    for spd in spds:
        p = (v or {}).get("pnr", {}).get(spd)
        c = (v or {}).get("yosys_cells") or {}
        add(f"v3 synth fbe_bfm LANES=16 speed -{spd} (75 MHz, no --timing-allow-fail)",
            p is not None and str(p.get("rc")) == "0" and float((s3 or {}).get("target_mhz") or 0) >= 75.0
            and p.get("fmax_mhz", 0) >= 75.0,
            p and f"LUT4 {c.get('LUT4')}, FF {c.get('TRELLIS_FF')}, DP16KD {c.get('DP16KD')}; -{spd}: "
                  f"{p.get('fmax_mhz', 0):.2f} MHz, seed {p.get('seed', 1)}, rc {p.get('rc')}" or "missing")
# v3 integrated top fbe_top_v3 (NLEV=2, LANES as placed & routed by syn/synth_v3.sh): G4 end-to-end + stalls /
# errors / capacity; the simulated build must be the placed & routed one
MIN_V3 = {"e2e": 240, "stalls": 192, "errors": 750, "capacity": 24}
for gate, mn in MIN_V3.items():
    g = load(f"{R}/v3_{gate}.json")
    ok = (g is not None and g.get("result") == "PASS" and g["mismatching_frames"] == 0 and not g["failures"]
          and g["frames"] >= mn and g["cv2_mismatches"] == 0)
    if g:
        _tl = ((load(f"{R}/synth_v3.json") or {}).get("builds", {}).get("top_v3") or {}).get("lanes")
        ok = ok and g.get("build") == f"fbe_top_v3 NLEV=2 LANES={_tl}"
    if gate == "e2e" and g:
        ok = ok and len(g.get("seeds", [])) >= 2 and len(g.get("per_config", {})) >= 5
    if gate == "capacity" and g:
        ok = ok and g["frames_over_1024"] >= 8 and g["t_ovf_frames"] >= 6 and g["q_ovf_frames"] >= 8
    add(("v3 G4 system: e2e (beats == golden, records == cv2.BFMatcher)" if gate == "e2e" else f"v3 system: {gate}"),
        ok, g and g["summary"])
s5 = load(f"{R}/synth_v3.json")
for b, spds in (("top_v3", ("6", "8")), ("bfm_l16", ("6", "8"))):
    v = (s5 or {}).get("builds", {}).get(b)
    c = (v or {}).get("yosys_cells") or {}
    for spd in spds:
        for seed in (1, 2, 3):
            p = next((r for r in (v or {}).get("runs", []) if str(r["speed"]) == spd and r["seed"] == seed), None)
            nm = ("fbe_top_v3 NLEV=2 LANES=%s" % (v or {}).get("lanes")) if b == "top_v3" else "fbe_bfm LANES=16"
            # declared target: 75 MHz, except the integrated top at -6 (50 MHz; 75 MHz fails on all seeds,
            # documented in synth_v3.md / spec_v3.md 2.1); a lower target than that is never accepted
            need = 50.0 if (b == "top_v3" and spd == "6") else 75.0
            tgt = (p or {}).get("target_mhz", 0)
            add(f"v3 G5 synth {nm} speed -{spd} seed {seed} ({need:g} MHz, no --timing-allow-fail)",
                p is not None and str(p.get("rc")) == "0" and tgt >= need,
                (p and f"LUT4 {c.get('LUT4')}, FF {c.get('TRELLIS_FF')}, DP16KD {c.get('DP16KD')}; "
                       f"Fmax {p.get('fmax_mhz', 0):.2f} MHz, rc {p.get('rc')}") or "missing")
g = load(f"{R}/eval_v2.json")
add("v2 evaluation (rotation/scale vs v1 and cv2.ORB, features from RTL)",
    g is not None and g.get("meta", {}).get("v2_source") == "rtl", g and f"v2 source={g.get('meta', {}).get('v2_source')}")
q = load(f"{R}/quality.json")
add("quality vs ORB (features from RTL)", q is not None and q["meta"].get("feature_source") == "rtl",
    q and f"source={q['meta'].get('feature_source')}")

# freshness: every report must be newer than the newest RTL/model/tb source
src = [f for pat in ("rtl/*.sv", "rtl/*.svh", "model/*.py", "tb/**/*.py", "tb/**/*.cpp", "tb/**/*.sv",
                    "formal/*.sv", "formal/*.sby", "syn/*", "Makefile")
       for f in glob.glob(os.path.join(ROOT, pat), recursive=True)
       if os.path.isfile(f) and "__pycache__" not in f]   # syn/__pycache__ is created by parse_v2.py itself
newest = max(os.path.getmtime(f) for f in src)
outs = (glob.glob(f"{R}/*.json") + [os.path.join(ROOT, p) for p in
        ("build/fast_unit/report.json", "build/brief_unit.log", "build/cocotb.log")] +
        glob.glob(os.path.join(ROOT, "build/formal/score_miter_*/status")) +
        glob.glob(os.path.join(ROOT, "build/formal/bfm_*/status")))
stale = [os.path.relpath(f, ROOT) for f in outs if not os.path.exists(f) or os.path.getmtime(f) < newest]
add("reports newer than sources", not stale, "stale: " + ", ".join(stale) if stale else "all fresh")

md = ["| check | result | detail |", "|---|---|---|"] + [f"| {a} | {b} | {c} |" for a, b, c in rows]
open(f"{R}/summary.md", "w").write("\n".join(md) + "\n")
print("\n".join(f"{b}  {a}: {c}" for a, b, c in rows))
print("ALL PASS" if ok_all else "SOME CHECKS FAILED")
sys.exit(0 if ok_all else 1)
