#!/usr/bin/env python3
"""Mutation check of the Fourier decoder math against the bit-exact regression (FOURIER_P = 1).

Each mutant is a one-line change of rtl/fourier_unit.sv or the generated decoder ROM; the harness is
built with FOURIER_P = 1 (COATES_P = 1) and run on the fourier_* directed cases of build/directed_f
(golden with fourier_p = 1), seeds 0 and 1. A mutant is killed by any depth/hist mismatch, checker
violation or harness failure. Writes reports/json/mutation_fourier_top.json; part of
`make verilator_fourier` (needs build/directed_f). EQUIV lists mutants that are provably unobservable
(none at present).
usage: tb/verilator/mutate_fourier.py [mutant ...]
"""
import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
W = os.path.join(ROOT, "build", "mutation_fourier_top")
FU = "fourier_unit.sv"
EQUIV = set()
MUTS = {
    # search: first maximum -> last maximum
    "m_search_ge": (FU, "if (best_first || (r_acc > best_r)) begin", "if (best_first || (r_acc >= best_r)) begin"),
    # neighbours swapped (ym1 <-> yp1): fraction sign flips
    "m_nb_swap": (FU, "        if (!fin_got) ym1 <= r_acc;\n        else          yp1 <= r_acc;",
                  "        if (!fin_got) yp1 <= r_acc;\n        else          ym1 <= r_acc;"),
    # fraction sign fix-up dropped
    "m_frac_sign": (FU, "assign frac  = dv_neg ? -$signed({1'b0, q8}) : $signed({1'b0, q8});",
                    "assign frac  = $signed({1'b0, q8});"),
    # fraction clamp 128 -> 127
    "m_frac_clamp": (FU, "(dv_big ? 8'd128 :", "(dv_big ? 8'd127 :"),
    # detection statistic y0 >> 14 instead of >> 15
    "m_y_shift": (FU, "assign y0s   = best_r[42:15];", "assign y0s   = best_r[41:14];"),
    # T_DET compare >= instead of >
    "m_tdet_ge": (FU, "({5'd0, y0s[26:0]} > h_tdet);", "({5'd0, y0s[26:0]} >= h_tdet);"),
    # confidence saturation at 511 / 2 instead of 255
    "m_conf_sat": (FU, "((y0sh[27:8] != 20'd0) ? 8'hFF : y0sh[7:0])", "((y0sh[27:9] != 19'd0) ? 8'hFF : y0sh[7:0])"),
    # depth clamp at 2^17 instead of 2^16
    "m_depth_clamp": (FU, "((dsum[19:16] != 4'd0) ? 16'hFFFF : dsum[15:0])", "((dsum[19:17] != 3'd0) ? 16'hFFFF : dsum[15:0])"),
    # overflow rule at >= 8192
    "m_ovf_ge": (FU, "> 14'd8192;", ">= 14'd8192;"),
    # coarse step 16 instead of 32 phase units
    "m_coarse_step": (FU, "(h_l >= 4'd5) ? 10'd32 : unit;", "(h_l >= 4'd5) ? 10'd16 : unit;"),
    # one bit flipped in one word of the decoder table (phase 64: coarse candidates at L <= 6)
    "m_drom_word": ("fourier_drom.sv", "rom[64] = 16'sd30273;", "rom[64] = 16'sd29249;"),
}
SRCS = ["dtof_top.sv", "axil_regs.sv", "hist_unit.sv", "peak_unit.sv", "frac_div.sv", "dtof_fifo.sv", "coates_unit.sv",
        "coates_ln_rom.sv", "fourier_unit.sv", "fourier_rom.sv", "fourier_drom.sv"]


def main():
    names = sys.argv[1:] or list(MUTS)
    dsrc = os.path.join(ROOT, "build", "directed_f")
    man = json.load(open(os.path.join(dsrc, "manifest.json")))
    if man.get("fourier_p") != 1:
        sys.exit("build/directed_f is not the fourier_p = 1 directed set (run make verilator_fourier)")
    keep = [c for c in man["cases"] if c["name"].startswith("fourier_")]
    res = {}
    for n in names:
        f, a, b = MUTS[n]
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
        srcs = [os.path.join(d, "rtl", x) for x in SRCS] + [os.path.join(ROOT, "tb", "verilator", "dtof_chk.sv"),
                                                            os.path.join(ROOT, "tb", "verilator", "harness.cpp")]
        r = subprocess.run(["verilator", "--cc", "--exe", "--build", "-j", "4", "-O1", "--x-assign", "fast",
                            "--x-initial", "fast", "-Wno-fatal", "-Wno-lint", "-Wno-style", "--top-module", "dtof_top",
                            "-GLOG2B_P=10", "-GCOATES_P=1", "-GFOURIER_P=1", "-CFLAGS", "-DCOATES_P=1 -DFOURIER_P=1",
                            "-DSIM_ASSERT", "--assert", "-Mdir", os.path.join(d, "obj"), "-o", "harness"] + srcs,
                           capture_output=True, text=True)
        if r.returncode:
            res[n] = "BUILD FAIL"
            print(n, "build fail", r.stderr[-500:])
            continue
        dd = os.path.join(d, "directed")
        os.makedirs(dd)
        for c in keep:
            for ext in (".evt", ".regs", ".exp", ".hexp"):
                shutil.copy(os.path.join(dsrc, c["name"] + ext), os.path.join(dd, c["name"] + ext))
        json.dump(dict(man, cases=keep), open(os.path.join(dd, "manifest.json"), "w"))
        p = subprocess.run([sys.executable, os.path.join(ROOT, "tb", "verilator", "run_regress.py"), "--harness",
                            os.path.join(d, "obj", "harness"), "--data", os.path.join(ROOT, "build", "data"),
                            "--directed", dd, "--only-set", "directed", "--seeds", "0,1", "--report",
                            os.path.join(d, "r.md"), "--json", os.path.join(d, "r.json")], capture_output=True, text=True)
        j = json.load(open(os.path.join(d, "r.json")))
        res[n] = dict(file=f, equivalent=n in EQUIV, detected=not j["pass"], runs=j["runs"], mismatches=j["mismatches"],
                      violations=j["violations"], harness_failures=j["harness_failures"])
        print(n, res[n], flush=True)
    out = os.path.join(ROOT, "reports", "json", "mutation_fourier_top.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    json.dump(dict(mutants=res, cases=[c["name"] for c in keep], seeds=[0, 1],
                   killed=sum(1 for v in res.values() if isinstance(v, dict) and v["detected"]), total=len(res),
                   equivalent=sorted(EQUIV & set(res))), open(out, "w"), indent=1)
    bad = [k for k, v in res.items() if not isinstance(v, dict) or (not v["detected"] and k not in EQUIV)]
    print("fourier decoder mutation: survivors (non-equivalent):", bad or "none")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
