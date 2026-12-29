#!/usr/bin/env python3
"""Build + run the hist_unit cocotb suite on Icarus for several parameter sets.

Writes reports/json/hist_cocotb.json and reports/hist_cocotb.log. Exits non-zero on any failure.
"""
import json
import os
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from cocotb_tools.runner import get_runner

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
BUILD = ROOT / "build" / "cocotb_hist"
REPORTS = ROOT / "reports"

# name, LOG2B_P, CNT_W, CFG_W, tests (None = all)
CONFIGS = [
    ("b6_c16", 6, 16, 64, None),
    ("b4_c16_sat", 4, 16, 8, ["test_saturation_65k", "test_saturation_small_counters",
                              "test_same_bin_every_cycle", "test_random"]),
    ("b6_c4", 6, 4, 8, ["test_saturation_small_counters", "test_same_bin_every_cycle",
                        "test_distance_patterns", "test_random", "test_alternating_bins"]),
    ("b10_c16", 10, 16, 64, ["test_forwarding_stress_throughput", "test_random",
                             "test_small_L", "test_back_to_back_pixels",
                             "test_backpressure_stalled_scan", "test_empty_pixels"]),
]


def parse_results(xml_path):
    res = []
    root = ET.parse(xml_path).getroot()
    for tc in root.iter("testcase"):
        if tc.get("name") is None:
            continue
        status = "pass"
        if tc.find("failure") is not None or tc.find("error") is not None:
            status = "fail"
        elif tc.find("skipped") is not None:
            status = "skip"
        res.append(dict(name=tc.get("name"), status=status,
                        sim_time_ns=float(tc.get("sim_time_ns", 0) or 0)))
    return res


def main():
    only = sys.argv[1:]
    BUILD.mkdir(parents=True, exist_ok=True)
    (REPORTS / "json").mkdir(parents=True, exist_ok=True)
    stats_file = BUILD / "stats.jsonl"
    if stats_file.exists():
        stats_file.unlink()
    runner = get_runner("icarus")
    summary = dict(block="hist_unit", simulator="icarus", configs=[], passed=0, failed=0,
                   skipped=0)
    log_lines = []
    t_all = time.time()
    for name, lg, cw, fw, tests in CONFIGS:
        if only and name not in only:
            continue
        bdir = BUILD / name
        params = dict(LOG2B_P=lg, CNT_W=cw, CFG_W=fw)
        rtl = Path(os.environ.get("HIST_RTL", ROOT / "rtl" / "hist_unit.sv"))
        runner.build(sources=[rtl], hdl_toplevel="hist_unit",
                     parameters=params, defines={"SIM_ASSERT": 1}, build_dir=bdir,
                     build_args=["-g2012"], always=True, timescale=("1ns", "1ps"))
        t0 = time.time()
        env = dict(HIST_LOG2B_P=str(lg), HIST_CNT_W=str(cw), HIST_CFG_W=str(fw),
                   HIST_STATS=str(stats_file), PYTHONPATH=str(HERE))
        os.environ.update(env)
        xml = bdir / "results.xml"
        if xml.exists():
            xml.unlink()
        sys.path.insert(0, str(HERE))
        try:
            runner.test(test_module="test_hist", hdl_toplevel="hist_unit", build_dir=bdir,
                        test_dir=bdir, results_xml=str(xml), extra_env=env,
                        test_filter=("|".join(rf"\.{t}(/|$)" for t in tests) if tests else None),
                        log_file=bdir / "sim.log")
        except Exception as e:  # runner raises on failure in some versions; xml decides
            log_lines.append(f"[{name}] runner exception: {e}")
        res = parse_results(xml) if xml.exists() else []
        if not any(r["status"] == "pass" for r in res):
            res.append(dict(name="<no test passed in this config>", status="fail"))
        c = dict(name=name, params=params, wall_s=round(time.time() - t0, 1), tests=res)
        for r in res:
            summary[{"pass": "passed", "fail": "failed", "skip": "skipped"}[r["status"]]] += 1
            log_lines.append(f"[{name}] {r['status'].upper():4s} {r['name']}")
        summary["configs"].append(c)
        with open(bdir / "sim.log") as f:
            sl = [ln.rstrip() for ln in f]
        # SIM_ASSERT immediate assertions print via $error and do not stop Icarus: count them
        nerr = sum("hist_unit:" in ln and "ERROR" in ln for ln in sl)
        c["sim_assert_errors"] = nerr
        if nerr:
            summary["failed"] += 1
            log_lines.append(f"[{name}] FAIL {nerr} SIM_ASSERT error(s) in sim.log")
        log_lines.append(f"---- {name} sim.log ----")
        log_lines += sl
    stats = []
    if stats_file.exists():
        stats = [json.loads(ln) for ln in open(stats_file)]
    summary["stats"] = stats
    thr = [s for s in stats if s["test"] == "forwarding_stress_throughput"]
    summary["throughput_unblocked"] = {f"LOG2B_P={s['config']['LOG2B_P']}":
                                       s["throughput_unblocked"] for s in thr}
    # in_ready low inside a pixel (each occurrence also fails its test); sum over every run
    summary["stall_mid_pixel_total"] = sum(int(s.get("stall_mid_pixel", 0)) for s in stats)
    summary["blocked_first_total"] = sum(int(s.get("blocked_first", 0)) for s in stats)
    summary["utilisation"] = {f"{s['config']['LOG2B_P']}/{s['test']}": round(s["utilisation"], 4)
                              for s in stats}
    if summary["stall_mid_pixel_total"]:
        summary["failed"] += 1
        log_lines.append(f"FAIL stall_mid_pixel_total = {summary['stall_mid_pixel_total']}")
    summary["wall_s"] = round(time.time() - t_all, 1)
    no_report = bool(os.environ.get("HIST_NO_REPORT"))  # mutation runs keep the real reports
    if not no_report:
        (REPORTS / "json" / "hist_cocotb.json").write_text(json.dumps(summary, indent=1) + "\n")
    head = [f"hist_unit cocotb: {summary['passed']} passed, {summary['failed']} failed, "
            f"{summary['skipped']} skipped ({summary['wall_s']} s)",
            f"forwarding-stress throughput (accepted beats / valid cycles not waiting on a "
            f"first-beat swap): {summary['throughput_unblocked']}; in_ready low inside a pixel: "
            f"{summary['stall_mid_pixel_total']} cycles (all runs)"]
    for s in stats:
        head.append(f"  {s['config']} {s['test']}: beats={s['beats']} cycles={s['cycles']} "
                    f"blocked={s['blocked_cycles']} mid_pixel={s.get('stall_mid_pixel')} thr_unblocked={s['throughput_unblocked']} "
                    f"util={s['utilisation']:.3f} sat_pulses={s['sat_pulses']} "
                    f"max_period_overhead={s['max_period_overhead']}")
    if not no_report:
        (REPORTS / "hist_cocotb.log").write_text("\n".join(head + [""] + log_lines) + "\n")
    print("\n".join(head[:2]))
    for ln in log_lines:
        if ln.startswith("[") and ("FAIL" in ln or "exception" in ln):
            print(ln)
    ok = summary["failed"] == 0 and summary["passed"] > 0
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
