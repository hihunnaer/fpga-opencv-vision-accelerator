#!/usr/bin/env python3
"""Parse syn/synth_v3.sh outputs into build/reports/synth_v3.{json,md} (G5): per-seed P&R table of the integrated
top fbe_top_v3 and of the standalone fbe_bfm LANES=16, plus throughput figures.

Throughput model (fbe_bfm, measured in tb/bfm_unit perf suite, build/reports/bfm_unit.json `perf`):
  cycles(query set) = N * max(4, ceil(M / P)) + 15 + log2(P)  (+ N + 6 crossCheck replay)
pairs/s = P x Fmax (peak, M a multiple of P and >= 4P); frame pairs/s at N = M = 500 = Fmax / cycles.
End-to-end frame rate of the integrated top at 640x480 is bound by the v2 pipeline:
  cycles/frame = 656 x 481 padded level-0 pins x cycles/pin (v2_parity.json, NLEV=3 build, 640x480 frames)
and, measured directly on the simulated fbe_top_v3 (v3_e2e.json `big_640x480`, back-to-back frames).
"""
import argparse
import json
import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from parse_reports import yosys_stats  # noqa: E402

R = os.path.join(ROOT, "build", "reports")


def load(p):
    try:
        return json.load(open(p))
    except Exception:
        return None


def pnr_run(d, g, s):
    p = os.path.join(d, f"pnr_s{g}_seed{s}")
    if not os.path.exists(p + ".rc"):
        return None
    r = {"speed": g, "seed": s, "rc": int(open(p + ".rc").read().strip() or 1)}
    if os.path.exists(p + ".sec"):
        r["seconds"] = int(open(p + ".sec").read().strip())
    if os.path.exists(p + ".json"):
        try:
            j = json.load(open(p + ".json"))
            u = j.get("utilization", {})
            r["util"] = {k: {"used": v.get("used"), "available": v.get("available"),
                             "pct": round(100.0 * v["used"] / v["available"], 1) if v.get("available") else None}
                         for k, v in u.items() if k in ("TRELLIS_COMB", "TRELLIS_FF", "DP16KD", "MULT18X18D",
                                                       "TRELLIS_IO")}
            fm = j.get("fmax", {})
            if fm:
                r["fmax_mhz"] = min(v.get("achieved", 0) for v in fm.values())
        except Exception as e:
            r["report_error"] = str(e)
    if os.path.exists(p + ".log"):
        txt = open(p + ".log", errors="replace").read()
        ms = re.findall(r"Max frequency for clock\s+'([^']+)':\s+([\d.]+) MHz \((PASS|FAIL) at ([\d.]+) MHz\)", txt)
        if ms:
            r.setdefault("fmax_mhz", float(ms[-1][1]))
            r["timing"] = ms[-1][2]
            r["target_mhz"] = float(ms[-1][3])
    if "target_mhz" not in r and os.path.exists(p + ".freq"):
        r["target_mhz"] = float(open(p + ".freq").read().strip())
        e = re.findall(r"ERROR:.*", txt)
        if e:
            r["error"] = e[-1][:300]
    return r


def bfm_cycles(n, m, p, cross):
    g = max(4, math.ceil(m / p))
    return n * g + 15 + int(math.log2(p)) + ((n + 6) if cross else 0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=os.path.join(ROOT, "build", "syn_v3"))
    ap.add_argument("--freq", type=float, default=75)
    ap.add_argument("--out", default=os.path.join(R, "synth_v3"))
    ap.add_argument("--info-dir", nargs="*", default=[os.path.join(ROOT, "build", "syn_v3_l8"),
                                                      os.path.join(ROOT, "build", "syn_v3_attempts")],
                    help="informational (not gated) runs: the LANES=8 attempt, earlier LANES=4 netlists")
    a = ap.parse_args()
    res = {"tool": {"yosys": "0.33 (apt)", "nextpnr": "nextpnr-ecp5 0.6 (apt)"}, "device": "LFE5U-85F CABGA381",
           "target_mhz": a.freq,
           "gate": "every listed run: nextpnr --freq target WITHOUT --timing-allow-fail, rc 0 (fits, meets timing)",
           "builds": {}}
    res["informational"] = {}
    dirs = [(a.dir, b, "builds") for b in (sorted(os.listdir(a.dir)) if os.path.isdir(a.dir) else [])]
    for idir in a.info_dir:
        dirs += [(idir, b, "informational") for b in (sorted(os.listdir(idir)) if os.path.isdir(idir) else [])]
    for base, b, where in dirs:
        d = os.path.join(base, b)
        if not os.path.isdir(d):
            continue
        pt = open(os.path.join(d, "params.txt")).read().strip() if os.path.exists(os.path.join(d, "params.txt")) else ""
        m = re.search(r"LANES=(\d+)", pt)
        e = {"params": pt, "lanes": int(m.group(1)) if m else None,
             "yosys_rc": open(os.path.join(d, "yosys.rc")).read().strip() if os.path.exists(os.path.join(d, "yosys.rc")) else "?",
             "yosys_cells": yosys_stats(d, b), "runs": []}
        for fn in sorted(os.listdir(d)):
            mm = re.match(r"pnr_s(\d)_seed(\d+)\.rc$", fn)
            if mm:
                r = pnr_run(d, int(mm.group(1)), int(mm.group(2)))
                if r:
                    e["runs"].append(r)
        e["runs"].sort(key=lambda r: (r["speed"], r["seed"]))
        if where == "informational":
            e["dir"] = os.path.relpath(d, ROOT)
            res["informational"][os.path.relpath(d, ROOT)] = e
        else:
            res["builds"][b] = e

    # ------------------------------------------------------------------ throughput
    thr = {}
    for b, e in res["builds"].items():
        P = e.get("lanes")
        if not P:
            continue
        for g in sorted({r["speed"] for r in e["runs"]}):
            fm = [r.get("fmax_mhz") or 0 for r in e["runs"] if r["speed"] == g]
            ok = [r.get("fmax_mhz") or 0 for r in e["runs"] if r["speed"] == g and r["rc"] == 0]
            f_min = min(fm) if fm else 0
            # the gated clock (declared target of this build/speed): every rc-0 run meets it
            f_clk = min((r.get("target_mhz") or a.freq) for r in e["runs"] if r["speed"] == g)
            row = dict(target_mhz=f_clk, lanes=P, fmax_min_mhz=f_min, fmax_max_mhz=max(fm) if fm else 0, passing_seeds=len(ok),
                       seeds=len(fm))
            for tag, f in (("at_target", f_clk), ("at_min_fmax", f_min)):
                c_m = bfm_cycles(500, 500, P, False)
                c_x = bfm_cycles(500, 500, P, True)
                row[tag] = dict(clock_mhz=round(f, 2), pairs_per_s=P * f * 1e6,
                                cycles_500x500_match=c_m, cycles_500x500_cross=c_x,
                                frame_pairs_per_s_match=round(f * 1e6 / c_m, 1),
                                frame_pairs_per_s_cross=round(f * 1e6 / c_x, 1))
            thr[f"{b} -{g}"] = row
    v2p = load(os.path.join(R, "v2_parity.json")) or {}
    cpp = sorted(x["cycles_per_pin"] for x in v2p.get("throughput_640x480", []))
    e2e = load(os.path.join(R, "v3_e2e.json")) or {}
    big = e2e.get("big_640x480") or []
    pins = 656 * 481
    fr = {}
    if cpp:
        med = cpp[len(cpp) // 2]
        fr["v2_parity_cycles_per_pin"] = dict(min=cpp[0], median=med, max=cpp[-1], frames=len(cpp))
        fr["fps_at_75MHz_from_v2_parity"] = dict(best=round(75e6 / (pins * cpp[0]), 1),
                                                 median=round(75e6 / (pins * med), 1),
                                                 worst=round(75e6 / (pins * cpp[-1]), 1))
    if big:
        cyc = sorted(x["cycles"] for x in big)
        fr["v3_measured_640x480"] = dict(build=e2e.get("build"), frames=len(cyc), cycles_median=cyc[len(cyc) // 2], cycles=cyc,
                                         valid_desc=[x["valid_desc"] for x in big],
                                         fps_at_75MHz=round(75e6 / cyc[len(cyc) // 2], 1),
                                         fps_at_50MHz=round(50e6 / cyc[len(cyc) // 2], 1),
                                         cycles_per_pin=round(cyc[len(cyc) // 2] / pins, 3))
    res["throughput"] = dict(model="cycles = N*max(4, ceil(M/P)) + 15 + log2(P) (+ N + 6 crossCheck); "
                                   "pairs/s = P x f", matcher=thr, end_to_end_640x480=fr)
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    json.dump(res, open(a.out + ".json", "w"), indent=1)

    # ------------------------------------------------------------------ markdown
    L = ["# v3 ECP5 synthesis / P&R (G5)", "",
         "Yosys 0.33 `synth_ecp5`, nextpnr-ecp5 0.6, LFE5U-85F CABGA381, `--freq <target>` WITHOUT "
         "`--timing-allow-fail`; gate = nextpnr exit code of EVERY run (each speed x seed). `top_v3` = fbe_top_v3 "
         "(fbe_top_v2 NLEV=2 + adapter + fbe_bfm, MAX_T = MAX_Q = 1024); `bfm_l16` = standalone fbe_bfm LANES=16 "
         "in the registered wrapper syn/bfm_syn_wrap.sv (the bfm_synth.sh netlist). Target 75 MHz everywhere except "
         "top_v3 at -6, which is gated at 50 MHz: at 75 MHz it failed on all 3 seeds (52.80 / 56.66 / 74.37 MHz, see the "
         "informational build/syn_v3_attempts/top_v3_86f6bed_75MHz rows); its critical paths are routing-dominated "
         "(10-17 ns of routing on 2-4 LUT levels) and land in a different module per seed (fbe_top_v2 output arbiter, "
         "fbe_bfm credit/issue logic, the adapter FIFO count).", "",
         "| build | LANES | LUT4 (yosys) | FF | DP16KD | speed | seed | target (MHz) | TRELLIS_COMB (%) | DP16KD used (%) | Fmax (MHz) | P&R s | rc |",
         "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for b, e in res["builds"].items():
        c = e["yosys_cells"] or {}
        for r in e["runs"]:
            u = r.get("util") or {}

            def f(k):
                v = u.get(k)
                return f"{v['used']} ({v.get('pct')}%)" if v else "-"
            fm = f"{r['fmax_mhz']:.2f}" if r.get("fmax_mhz") else "-"
            L.append(f"| {b} | {e['lanes']} | {c.get('LUT4', '-')} | {c.get('TRELLIS_FF', '-')} | {c.get('DP16KD', '-')} | "
                     f"-{r['speed']} | {r['seed']} | {r.get('target_mhz', a.freq):g} | {f('TRELLIS_COMB')} | {f('DP16KD')} | {fm} | {r.get('seconds', '-')} | "
                     f"{r['rc']}{' (' + r['error'][:60] + ')' if r.get('error') and r['rc'] else ''} |")
    if res["informational"]:
        L += ["", "Informational, NOT gated (attempts kept for the record):", "",
              "| build | LANES | LUT4 | DP16KD | speed | seed | target (MHz) | TRELLIS_COMB (%) | Fmax (MHz) | P&R s | rc |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
        for b, e in res["informational"].items():
            c = e["yosys_cells"] or {}
            for r in e["runs"]:
                u = (r.get("util") or {}).get("TRELLIS_COMB")
                fm = f"{r['fmax_mhz']:.2f}" if r.get("fmax_mhz") else "-"
                L.append(f"| {e['dir']} | {e['lanes']} | {c.get('LUT4', '-')} | {c.get('DP16KD', '-')} | -{r['speed']} | "
                         f"{r['seed']} | {r.get('target_mhz', a.freq):g} | {u['used'] if u else '-'} ({u.get('pct') if u else '-'}%) | {fm} | "
                         f"{r.get('seconds', '-')} | {r['rc']} |")
    L += ["", "## Throughput", "",
          "Matcher: cycles per query set = N x max(4, ceil(M/P)) + 15 + log2(P), crossCheck + N + 6 (replay) -- the "
          "formula reproduces the tb/bfm_unit perf measurements exactly. Peak pairs/s = P x f.", "",
          "| build / speed | P | gated clock (MHz) | Fmax min..max over seeds (MHz) | pairs/s @ gated clock | pairs/s @ min Fmax | 500x500 cycles match / cross | frame pairs/s @ gated clock match / cross | @ min Fmax match / cross |",
          "|---|---:|---:|---|---:|---:|---|---|---|"]
    for k, r in thr.items():
        t, m = r["at_target"], r["at_min_fmax"]
        L.append(f"| {k} | {r['lanes']} | {r['target_mhz']:g} | {r['fmax_min_mhz']:.2f}..{r['fmax_max_mhz']:.2f} | {t['pairs_per_s'] / 1e9:.2f} G | "
                 f"{m['pairs_per_s'] / 1e9:.2f} G | {t['cycles_500x500_match']} / {t['cycles_500x500_cross']} | "
                 f"{t['frame_pairs_per_s_match']} / {t['frame_pairs_per_s_cross']} | "
                 f"{m['frame_pairs_per_s_match']} / {m['frame_pairs_per_s_cross']} |")
    if fr:
        L += ["", "End-to-end frame rate at 640x480 (bound by the v2 pipeline, not the matcher):"]
        if "v2_parity_cycles_per_pin" in fr:
            c = fr["v2_parity_cycles_per_pin"]
            p = fr["fps_at_75MHz_from_v2_parity"]
            L.append(f"* v2_parity.json (NLEV=3, {c['frames']} frames 640x480, t 5..80): {c['min']}/{c['median']}/{c['max']} "
                     f"cycles per padded level-0 pin (min/median/max) -> {p['best']}/{p['median']}/{p['worst']} frames/s at 75 MHz.")
        if "v3_measured_640x480" in fr:
            v = fr["v3_measured_640x480"]
            L.append(f"* measured on {v['build']} (crossCheck, t=20, v3_e2e.json): median {v['cycles_median']} "
                     f"cycles/frame back to back ({v['cycles_per_pin']} cycles/pin, valid descriptors {v['valid_desc']}) -> "
                     f"{v['fps_at_75MHz']} frames/s at 75 MHz (-8 gated clock), {v['fps_at_50MHz']} frames/s at 50 MHz "
                     f"(-6 gated clock). These frames exceed MAX_Q = MAX_T = 1024 valid descriptors (overflow flagged "
                     f"in the matcher footer), so the matcher work per frame is capped at 1024 x 1024.")
            L.append("* 500x500 in the matcher table above means N = M = 500 descriptors per frame pair.")
    open(a.out + ".md", "w").write("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    main()
