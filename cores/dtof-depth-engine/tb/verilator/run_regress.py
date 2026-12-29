#!/usr/bin/env python3
"""Verilator bit-exact regression of dtof_top.

Runs the C++ harness on every case of build/data/manifest.json and build/directed/manifest.json
for each seed (parallel), byte-compares the outputs with the golden (scripts/compare.py), and writes
reports/bitexact.md + reports/json/bitexact.json. Exit 1 on any mismatch, harness violation,
harness failure, or if the data manifest is missing.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import hashlib
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import compare  # noqa: E402


def load_cases(data_dir, directed_dir, extra_dir=None):
    cases = []
    if extra_dir:
        # a second data manifest (e.g. build/top2); its sets are reported with the prefix "top2:"
        with open(os.path.join(extra_dir, "manifest.json")) as f:
            mx = json.load(f)
        for c in mx["cases"]:
            prefix = c.get("prefix") or os.path.join(extra_dir, c["set"], c["name"])
            if not os.path.isabs(prefix):
                prefix = os.path.join(ROOT, prefix)
            cases.append(dict(set="top2:" + c["set"], name=c["name"], base=prefix, meta=c))
    man = os.path.join(data_dir, "manifest.json")
    if not os.path.exists(man):
        print(f"ERROR: {man} missing", file=sys.stderr)
        sys.exit(1)
    with open(man) as f:
        m = json.load(f)
    for c in m["cases"]:
        prefix = c.get("prefix") or os.path.join(data_dir, c["set"], c["name"])
        if not os.path.isabs(prefix):
            prefix = os.path.join(ROOT, prefix)
        cases.append(dict(set=c["set"], name=c["name"], base=prefix, meta=c))
    dman = os.path.join(directed_dir, "manifest.json")
    if os.path.exists(dman):
        with open(dman) as f:
            d = json.load(f)
        for c in d["cases"]:
            cases.append(dict(set="directed", name=c["name"], base=os.path.join(directed_dir, c["name"])))
    return cases


def run_one(harness, case, seed):
    b = case["base"]
    cmd = [harness, "--evt", b + ".evt", "--out", f"{b}.s{seed}.out", "--hout", f"{b}.s{seed}.hout",
           "--seed", str(seed), "--stats", f"{b}.s{seed}.json"]
    if os.path.exists(b + ".regs"):
        cmd += ["--regs", b + ".regs"]
    t0 = time.time()
    p = subprocess.run(cmd, capture_output=True, text=True)
    st = {}
    try:
        with open(f"{b}.s{seed}.json") as f:
            st = json.load(f)
    except (OSError, ValueError):
        pass
    return dict(case=case, seed=seed, rc=p.returncode, out=p.stdout + p.stderr, wall=time.time() - t0, stats=st)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--harness", required=True)
    ap.add_argument("--data", required=True)
    ap.add_argument("--directed", required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--report", default=os.path.join(ROOT, "reports", "bitexact.md"))
    ap.add_argument("--json", default=os.path.join(ROOT, "reports", "json", "bitexact.json"))
    ap.add_argument("--only-set", default="")
    ap.add_argument("--extra-data", default="", help="second data manifest directory (cases added as sets top2:<set>)")
    ap.add_argument("--title", default="", help="suffix of the report title (e.g. the register setup)")
    a = ap.parse_args(argv)
    a.harness = os.path.abspath(a.harness)
    seeds = [int(s) for s in a.seeds.split(",")]
    cases = load_cases(a.data, a.directed, a.extra_data or None)
    if a.only_set:
        cases = [c for c in cases if c["set"] in a.only_set.split(",")]
    # biggest first for better load balance
    def size(c):
        try:
            return os.path.getsize(c["base"] + ".evt") + 2000 * os.path.getsize(c["base"] + ".exp")
        except OSError:
            return 0
    jobs = [(c, s) for c in sorted(cases, key=size, reverse=True) for s in seeds]
    print(f"regress: {len(cases)} cases x {len(seeds)} seeds = {len(jobs)} runs on {a.jobs} workers")
    t0 = time.time()
    results = []
    with cf.ThreadPoolExecutor(a.jobs) as ex:
        futs = [ex.submit(run_one, a.harness, c, s) for c, s in jobs]
        for i, f in enumerate(cf.as_completed(futs)):
            r = f.result()
            results.append(r)
            if r["rc"] != 0:
                print(f"FAIL harness rc={r['rc']} {r['case']['base']} seed {r['seed']}\n{r['out'][-3000:]}")
            if (i + 1) % 50 == 0:
                print(f"  {i + 1}/{len(jobs)} runs done, {time.time() - t0:.0f} s")
    wall = time.time() - t0

    # compare
    rows = {}
    for c in cases:
        for row in compare.compare_case(c["base"], seeds, 10):
            rows[(c["base"], row["seed"])] = row
    by_set = {}
    harness_fail = 0
    total_viol = 0
    for r in results:
        c, s = r["case"], r["seed"]
        row = rows[(c["base"], s)]
        st = r["stats"]
        viol = int(st.get("violations", 0)) if st else 1
        if r["rc"] != 0:
            harness_fail += 1
        total_viol += viol
        e = by_set.setdefault(c["set"], dict(cases=set(), seeds=set(), runs=0, pixels=0, mismatches=0,
                                             hist_beats=0, hist_mismatches=0, violations=0, harness_fail=0,
                                             cycles=0, beats=0))
        e["cases"].add(c["name"]); e["seeds"].add(s); e["runs"] += 1
        e["pixels"] += row["pixels"]; e["mismatches"] += row["mismatches"]
        e["hist_beats"] += row["hist_beats"]; e["hist_mismatches"] += row["hist_mismatches"]
        e["violations"] += viol; e["harness_fail"] += int(r["rc"] != 0)
        e["cycles"] += int(st.get("cycles", 0)); e["beats"] += int(st.get("accepted", 0))

    def stat_of(name, seed, set_=None):
        for r in results:
            if r["case"]["name"] == name and r["seed"] == seed and (set_ is None or r["case"]["set"] == set_):
                return r["stats"]
        return {}

    # performance figures (seed 0 = full speed)
    # pixel period per L from the directed `log2b_sweep` case is not single-L; per data set (all L = 10):
    per_set_period = {}
    for r in results:
        if r["seed"] == 0 and r["stats"] and r["case"]["set"] not in ("directed", "multiframe"):
            per_set_period.setdefault(r["case"]["set"], []).append(r["stats"].get("period_median", 0))
    thr = stat_of("throughput", 0, "directed")
    # pixel period at L=10: median over all data cases at seed 0
    # (data sets with a single LOG2B = 10 frame; multiframe/directed change LOG2B between frames)
    per = sorted(r["stats"].get("period_median", 0) for r in results
                 if r["seed"] == 0 and r["case"]["set"] not in ("directed", "multiframe") and r["stats"])
    per_med = per[len(per) // 2] if per else 0
    per_max = per[-1] if per else 0
    b2b = stat_of("back_to_back", 0, "directed")
    full = [r["stats"] for r in results if r["seed"] == 0 and r["stats"]]
    tot_cycles = sum(s.get("cycles", 0) for s in full)
    tot_beats = sum(s.get("accepted", 0) for s in full)
    tot_stall = sum(s.get("stall_cycles", 0) for s in full)
    tot_nonfirst = sum(s.get("stall_nonfirst", 0) for s in full)
    # over every run (all seeds): stalls on a non-first beat are harness violations (spec §5)
    stall_nonfirst_total = sum(int(r["stats"].get("stall_nonfirst", 0)) for r in results if r["stats"])
    ready_low_mid_total = sum(int(r["stats"].get("ready_low_midpixel", 0)) for r in results if r["stats"])

    # ---- configuration evidence: what the RTL was built / programmed with (AXI-Lite read-back at
    # the end of every run) and which expected files were compared (manifest + per-case hashes)
    man_path = os.path.join(a.data, "manifest.json")
    man = json.load(open(man_path))
    man_coates = bool(man.get("coates", False))
    cfg = dict(data_manifest=os.path.relpath(os.path.abspath(man_path), ROOT),
               manifest_sha256=hashlib.sha256(open(man_path, "rb").read()).hexdigest(),
               manifest_coates=man_coates,
               build_coates_p=sorted({int(r["stats"]["coates_p"]) for r in results
                                      if r["stats"] and "coates_p" in r["stats"]}),
               build_fourier_p=sorted({int(r["stats"]["fourier_p"]) for r in results
                                       if r["stats"] and "fourier_p" in r["stats"]}),
               manifest_fourier=bool(man.get("fourier", False)),
               directed_names=sorted(c["name"] for c in cases if c["set"] == "directed"),
               directed_manifest_fourier_p=(json.load(open(os.path.join(a.directed, "manifest.json"))).get("fourier_p")
                                            if os.path.exists(os.path.join(a.directed, "manifest.json")) else None),
               params_readback=sorted({int(r["stats"]["rb_params"]) for r in results
                                       if r["stats"] and "rb_params" in r["stats"]}),
               ctrl_readback=sorted({int(r["stats"]["rb_ctrl"]) for r in results
                                     if r["stats"] and "rb_ctrl" in r["stats"]}),
               runs_with_config=sum(1 for r in results if r["stats"] and "rb_params" in r["stats"]))
    if man_coates:
        n_chk = ctrl_ok = shots_ok = 0
        for r in results:
            m = r["case"].get("meta")
            if not m:
                continue
            n_chk += 1
            st = r["stats"] or {}
            ctrl_ok += int(st.get("rb_ctrl") == 1)
            shots_ok += int(st.get("rb_shots") == int(m["coates_shots"]))
        exp_ok = 0
        for c in cases:
            m = c.get("meta")
            if m and hashlib.sha256(open(c["base"] + ".exp", "rb").read()).hexdigest() == m.get("exp_sha256") \
                  and hashlib.sha256(open(c["base"] + ".hexp", "rb").read()).hexdigest() == m.get("hexp_sha256"):
                exp_ok += 1
        cfg.update(coates_runs=n_chk, ctrl_readback_1=ctrl_ok, shots_readback_ok=shots_ok,
                   coates_cases=sum(1 for c in cases if c.get("meta")), exp_hash_ok=exp_ok,
                   expected_generated_with=man.get("golden_config"))
    # top-2 data sets (CTRL = 4 programmed; meta "top2_ctrl"): CTRL read back, expected files by hash,
    # second words emitted (two depth words per pixel)
    t2c = [c for c in cases if c.get("meta") and "top2_ctrl" in c["meta"]]
    if t2c:
        n_chk = ctrl_ok = words_ok = 0
        for r in results:
            m = r["case"].get("meta")
            if not m or "top2_ctrl" not in m:
                continue
            n_chk += 1
            st = r["stats"] or {}
            ctrl_ok += int(st.get("rb_ctrl") == int(m["top2_ctrl"]) and (int(m["top2_ctrl"]) >> 2) & 1 == 1)
            words_ok += int(st.get("depth_words") == int(m["n_depth_words"]) == 2 * int(m["n_pixels"])
                            and st.get("second_words") == int(m["n_pixels"]))
        exp_ok = 0
        for c in t2c:
            m = c["meta"]
            if hashlib.sha256(open(c["base"] + ".exp", "rb").read()).hexdigest() == m.get("exp_sha256") \
                  and hashlib.sha256(open(c["base"] + ".hexp", "rb").read()).hexdigest() == m.get("hexp_sha256"):
                exp_ok += 1
        if a.extra_data:
            xm = os.path.join(a.extra_data, "manifest.json")
            cfg.update(extra_manifest=os.path.relpath(os.path.abspath(xm), ROOT),
                       extra_manifest_sha256=hashlib.sha256(open(xm, "rb").read()).hexdigest())
        cfg.update(top2_runs=n_chk, ctrl_readback_top2=ctrl_ok, top2_two_words_ok=words_ok, top2_cases=len(t2c),
                   top2_exp_hash_ok=exp_ok, top2_sets=sorted({c["set"] for c in t2c}))
    cfg.update(build_bpc_p=sorted({int(r["stats"]["bpc_p"]) for r in results if r["stats"] and "bpc_p" in r["stats"]}),
               build_top2_p=sorted({int(r["stats"]["top2_p"]) for r in results if r["stats"] and "top2_p" in r["stats"]}),
               directed_manifest_top2_p=(json.load(open(os.path.join(a.directed, "manifest.json"))).get("top2_p")
                                         if os.path.exists(os.path.join(a.directed, "manifest.json")) else None),
               directed_manifest_coates_p=(json.load(open(os.path.join(a.directed, "manifest.json"))).get("coates_p")
                                           if os.path.exists(os.path.join(a.directed, "manifest.json")) else None),
               second_words_total=sum(int(r["stats"].get("second_words", 0)) for r in results if r["stats"]),
               pixel_period_by_set={k: sorted(v)[len(v) // 2] for k, v in per_set_period.items()})
    if man.get("fourier", False):
        # Fourier data sets: every run must read back CTRL == the programmed value (FOURIER_EN set),
        # and every case's expected files must be the ones generated with fourier_p = 1 (sha256)
        n_chk = ctrl_ok = 0
        for r in results:
            m = r["case"].get("meta")
            if not m:
                continue
            n_chk += 1
            st = r["stats"] or {}
            ctrl_ok += int(st.get("rb_ctrl") == int(m["fourier_ctrl"]) and (int(m["fourier_ctrl"]) >> 1) & 1 == 1)
        exp_ok = 0
        for c in cases:
            m = c.get("meta")
            if m and hashlib.sha256(open(c["base"] + ".exp", "rb").read()).hexdigest() == m.get("exp_sha256") \
                  and hashlib.sha256(open(c["base"] + ".hexp", "rb").read()).hexdigest() == m.get("hexp_sha256"):
                exp_ok += 1
        cfg.update(fourier_runs=n_chk, ctrl_readback_fourier=ctrl_ok,
                   fourier_cases=sum(1 for c in cases if c.get("meta")), exp_hash_ok=exp_ok,
                   expected_generated_with=man.get("golden_config"))
    total_pix = sum(e["pixels"] for e in by_set.values())
    total_mm = sum(e["mismatches"] + e["hist_mismatches"] for e in by_set.values())
    ok = total_mm == 0 and total_viol == 0 and harness_fail == 0

    os.makedirs(os.path.dirname(a.report), exist_ok=True)
    os.makedirs(os.path.dirname(a.json), exist_ok=True)
    order = sorted(by_set, key=lambda k: (k == "directed", k))
    L = []
    L.append("# Bit-exact regression: dtof_top (Verilator) vs golden/dtof_ref.py" + (f" — {a.title}" if a.title else "") + "\n")
    L.append(f"Generated by `make verilator` (tb/verilator/run_regress.py). LOG2B_P = 10. "
             f"Seeds: {', '.join(map(str, seeds))} (0 = full speed, no gaps/stalls; 1, 2 = seeded random "
             f"TVALID gaps, m_axis_depth/m_axis_hist TREADY stalls and AXI-Lite AW/W order/delays). "
             f"Every output file is byte-compared with the golden `.exp` / `.hexp`.\n")
    L.append(f"**Result: {'PASS' if ok else 'FAIL'}** — {total_pix:,} depth words compared, "
             f"{total_mm} mismatches, {total_viol} checker violations, {harness_fail} harness failures "
             f"({len(results)} runs, {wall:.0f} s wall on {a.jobs} workers).\n")
    L.append("| set | cases | seeds | runs | pixels compared | depth mismatches | hist beats compared | hist mismatches | checker violations | simulated cycles |")
    L.append("|---|---:|---|---:|---:|---:|---:|---:|---:|---:|")
    for k in order:
        e = by_set[k]
        L.append(f"| {k} | {len(e['cases'])} | {','.join(map(str, sorted(e['seeds'])))} | {e['runs']} | "
                 f"{e['pixels']:,} | {e['mismatches']} | {e['hist_beats']:,} | {e['hist_mismatches']} | "
                 f"{e['violations'] + e['harness_fail']} | {e['cycles']:,} |")
    L.append("")
    L.append("## Configuration evidence\n")
    L.append(f"- Expected files: `{cfg['data_manifest']}` (sha256 {cfg['manifest_sha256'][:16]}…), "
             f"Coates manifest: {cfg['manifest_coates']}, Fourier manifest: {cfg['manifest_fourier']}; "
             f"RTL built with COATES_P = {cfg['build_coates_p']}, FOURIER_P = {cfg['build_fourier_p']}; "
             f"PARAMS read back: {[hex(x) for x in cfg['params_readback']]}.")
    if man_coates:
        L.append(f"- Coates: {cfg['coates_runs']} runs; end-of-run AXI-Lite read-back CTRL == 1 in "
                 f"{cfg['ctrl_readback_1']}, SHOTS == case shots in {cfg['shots_readback_ok']}; "
                 f"{cfg['exp_hash_ok']}/{cfg['coates_cases']} cases' .exp/.hexp match the sha256 recorded when "
                 f"they were generated ({cfg['expected_generated_with']}).")
    if man.get("fourier", False):
        L.append(f"- Fourier: {cfg['fourier_runs']} runs; end-of-run AXI-Lite read-back CTRL == programmed "
                 f"value (FOURIER_EN = 1) in {cfg['ctrl_readback_fourier']}; {cfg['exp_hash_ok']}/{cfg['fourier_cases']} "
                 f"cases' .exp/.hexp match the sha256 recorded when they were generated "
                 f"({cfg['expected_generated_with']}).")
    if t2c:
        L.append(f"- Top-2: {cfg['top2_runs']} runs on {cfg['top2_cases']} cases ({', '.join(cfg['top2_sets'])}); "
                 f"end-of-run AXI-Lite read-back CTRL == 4 in {cfg['ctrl_readback_top2']}; two depth words per pixel "
                 f"(second words == pixels) in {cfg['top2_two_words_ok']}; {cfg['top2_exp_hash_ok']}/{cfg['top2_cases']} "
                 f"cases' .exp/.hexp match the sha256 recorded when they were generated.")
    L.append(f"- Build: BPC_P = {cfg['build_bpc_p']}, TOP2_P = {cfg['build_top2_p']}; directed golden generated with "
             f"coates_p = {cfg['directed_manifest_coates_p']}, top2_p = {cfg['directed_manifest_top2_p']}; second "
             f"(top-2) words compared: {cfg['second_words_total']:,}.")
    L.append("")
    L.append("## Performance (seed 0, full speed)\n")
    if thr: L.append(f"- Throughput (directed `throughput`, 1 photon/clk, pixels longer than a scan): accepted beats / "
             f"cycles while not blocked by a scan = **{thr.get('throughput_unblocked', 0):.6f}** "
             f"({thr.get('accepted', 0)} beats, {thr.get('stall_nonfirst', 0)} stall cycles on non-first beats).")
    L.append(f"- Over all seed-0 runs: {tot_beats:,} beats accepted in {tot_cycles:,} cycles; "
             f"{tot_stall:,} TVALID&&!TREADY cycles, of which {tot_nonfirst} on a non-first beat of a pixel "
             f"(all stalls are on the first beat of a pixel: bank-swap waits"
             + (", the Fourier first-beat gate (decoder busy with a record waiting, or 16 pixels in flight)"
                if 1 in cfg.get("build_fourier_p", []) else "")
             + " or the post-reset clear).")
    L.append(f"- Over all {len(results)} runs (all seeds): {stall_nonfirst_total} TVALID&&!TREADY cycles on a "
             f"non-first beat and {ready_low_mid_total} TREADY=0 cycles inside a pixel; either is a harness "
             f"violation (back-pressure is allowed only on the first beat of a pixel).")
    L.append(f"- Measured pixel period at L=10 (per-case median TLAST-to-TLAST interval, single-frame data "
             f"sets): median **{per_med:.0f} clk**, worst case {per_max:.0f} clk; spec bound (1<<L)+16 = 1040.")
    if b2b:
        L.append(f"- Back-to-back 1..3-beat pixels (`back_to_back`, L=10 then L=4): "
                 f"{b2b.get('cycles', 0)} cycles for {b2b.get('pixels', 0)} pixels.")
    L.append("")
    L.append("## Checks performed by the harness on every run\n")
    L.append("- accepted beats == generated beats; depth words == pixels; end-of-run AXI-Lite read-back of "
             "CNT_FRAMES / CNT_PHOTONS / CNT_SAT / CNT_PIXELS / ERR_FLAGS / CNT_STALL against values computed "
             "from the stimulus (skipped only for cases that write CNT_CLR);")
    L.append("- per pixel (bind checker `tb/verilator/dtof_chk.sv`): sum of scanned bins == photons accepted "
             "(when no bin saturated), sc_pc == min(photons, 2^20-1), scan length == 1<<L, sc_l == pixel L; "
             "coates_unit output: 1<<L beats per pixel in scan order, and for pixels with Coates disabled "
             "each beat == its scanned count (bit-identical bypass);")
    L.append("- AXI4-Stream: TDATA/TUSER/TLAST stable and TVALID held while TVALID && !TREADY on m_axis_depth "
             "and m_axis_hist (C++ monitor + SVA); one TUSER per input SOF pixel; TLAST exactly every W_eff "
             "beats; H_eff lines per complete frame;")
    L.append("- s_axis_evt: TREADY never 0 inside a pixel (a stall on a non-first beat is a violation); after the "
             "last output both output TREADYs are held high for 2*(1<<LOG2B_P)+64 cycles and no further "
             "output beat may appear (nor during the read-back);")
    L.append("- AXI-Lite (seeds >= 1): random byte strobes (logical writes split into two complementary-WSTRB "
             "writes whose disabled lanes carry ~value) and phantom CNT_CLR writes with lane 0 disabled; "
             "unaligned addresses in the directed `unaligned_addr` case;")
    L.append("- AXI4-Lite: OKAY responses, BVALID/RVALID held until handshake, RDATA stable, no response "
             "without request; RTL `SIM_ASSERT` immediate assertions (peak_unit / hist_unit / dtof_top).")
    L.append("")
    fails = [r for r in results if r["rc"] != 0]
    mm = [row for row in rows.values() if not row["ok"]]
    if fails or mm:
        L.append("## Failures\n")
        for r in fails[:50]:
            L.append(f"- harness rc={r['rc']}: `{r['case']['base']}` seed {r['seed']}")
        for row in mm[:50]:
            L.append(f"- mismatch: `{row['case']}` seed {row['seed']}: {row['mismatches']} depth, "
                     f"{row['hist_mismatches']} hist")
        L.append("")
    with open(a.report, "w") as f:
        f.write("\n".join(L) + "\n")
    js = dict(pass_=ok, total_pixels=total_pix, mismatches=total_mm, violations=total_viol,
              harness_failures=harness_fail, runs=len(results), seeds=seeds,
              throughput_unblocked=thr.get("throughput_unblocked", 0),
              stall_nonfirst_total=stall_nonfirst_total, config=cfg, ready_low_midpixel_total=ready_low_mid_total, pixel_period_l10_median=per_med, pixel_period_l10_max=per_max,
              sets={k: dict(cases=len(v["cases"]), runs=v["runs"], pixels=v["pixels"],
                            mismatches=v["mismatches"], hist_beats=v["hist_beats"],
                            hist_mismatches=v["hist_mismatches"], violations=v["violations"],
                            harness_failures=v["harness_fail"], cycles=v["cycles"]) for k, v in by_set.items()})
    js["pass"] = js.pop("pass_")
    with open(a.json, "w") as f:
        json.dump(js, f, indent=1)
    print("\n".join(L[:12 + len(order)]))
    print(f"regress: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
