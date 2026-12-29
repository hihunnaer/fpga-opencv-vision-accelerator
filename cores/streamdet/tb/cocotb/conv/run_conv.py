#!/usr/bin/env python3
"""Build + run the conv-engine cocotb tests (Icarus) for every (CIN,COUT,SIMD,PE) used by the
contract section 5 at F in {16, 8, 4, 2} (romfmt.fold_params + layer_intervals), plus a few extra
configs (OUT_KIND swapped, -DSD_MUL_DSP, int4 -8 weights).

usage: python3 tb/cocotb/conv/run_conv.py [-j N] [--filter SUBSTR] [--quick]
Writes build/conv_tests/summary.json and a markdown table build/conv_tests/summary.md.
Exit status != 0 on any failure.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import conv_ref  # noqa: E402
from streamdet import golden, romfmt  # noqa: E402

REPO = conv_ref.REPO
RTL = os.environ.get("SD_RTL", os.path.join(REPO, "rtl"))      # v2.3: SD_RTL / SD_BUILD_ROOT: mutation runs
BUILD = os.environ.get("SD_BUILD_ROOT", os.path.join(REPO, "build"))
SRC = [os.path.join(RTL, f) for f in ("sd_ram_sdp.sv", "sd_rom.sv", "sd_conv_mul4x8.sv",
                                      "sd_conv_dot.sv", "sd_conv_requant.sv",
                                      "sd_conv_core.sv", "sd_conv3x3.sv", "sd_conv1x1.sv")]
OUT = os.path.join(BUILD, "conv_tests")   # --variants: build/conv_tests_variants


def matrix():
    cfgs = {}
    # the v2.2 network (14-channel head) and the 12-channel head still used by the shapes / PCB tops
    for F, layers in [(F, L) for F in (16, 8, 4, 2) for L in (golden.LAYERS, golden.LAYERS_V1)]:
        for (name, cin, cout, k, _pool, kind), T in zip(layers, romfmt.layer_intervals(F)):
            simd, pe, fold = romfmt.fold_params(cin, cout, T)
            key = (k, cin, cout, simd, pe)
            cfgs.setdefault(key, dict(k=k, cin=cin, cout=cout, simd=simd, pe=pe, fold=fold,
                                      out_kind=0 if kind == "u8" else 1, used=[]))
            cfgs[key]["used"].append(f"{name}@F{F}")
    out = list(cfgs.values())
    # extras: swapped output kind, DSP multiplier variant, int4 -8 weights
    out.append(dict(k=3, cin=8, cout=16, simd=4, pe=1, fold=32, out_kind=1, used=["extra:int16-out"]))
    out.append(dict(k=1, cin=32, cout=12, simd=4, pe=1, fold=96, out_kind=0, used=["extra:u8-out"]))
    out.append(dict(k=3, cin=8, cout=16, simd=8, pe=2, fold=8, out_kind=0, used=["extra:SD_MUL_DSP"],
                    defines={"SD_MUL_DSP": 1}, m8=True))
    out.append(dict(k=3, cin=1, cout=8, simd=1, pe=4, fold=2, out_kind=0, used=["extra:w=-8"], m8=True))
    out.append(dict(k=1, cin=32, cout=12, simd=4, pe=1, fold=96, out_kind=1,
                    used=["extra:1x1 SD_MUL_DSP"], defines={"SD_MUL_DSP": 1}, m8=True))
    # larger line buffers (review round 1, finding 7): the MAX_W 64/128 instances were only exercised
    # through the system test. Cheap layers, wide frames incl. widths that are not powers of two.
    out.append(dict(k=3, cin=1, cout=8, simd=1, pe=2, fold=4, out_kind=0, used=["extra:MAX_W=128 (L1@F4)"],
                    max_w=128, groups=[[40, 6, 2], [128, 4, 2], [128, 7, 1], [16, 4, 1], [120, 5, 1], [24, 9, 2]]))
    out.append(dict(k=3, cin=1, cout=8, simd=1, pe=1, fold=8, out_kind=0, used=["extra:MAX_W=128 (L1@F16)"],
                    max_w=128, groups=[[128, 4, 1], [40, 6, 2], [88, 3, 1]]))
    out.append(dict(k=3, cin=8, cout=16, simd=8, pe=1, fold=16, out_kind=0, used=["extra:MAX_W=64 (L2@F4)"],
                    max_w=64, groups=[[64, 4, 1], [40, 6, 1], [24, 3, 2]]))
    return out


def variant_matrix():
    """v2.3: the conv instances of rtl/generated/F4_320 (MAX_W 320/160/80/40, non-power-of-two widths) and
    rtl/generated/F4_pcb (L1 = 2->8 conv on the {ref, test} pixel pair, SIMD 2 x PE 2, MAX_W 256) that the
    main matrix does not instantiate (it runs MAX_W 16 and the extras above)."""
    v = []
    g320 = [[320, 3, 1], [312, 2, 1], [40, 4, 2], [24, 3, 1], [2, 2, 2]]
    v.append(dict(k=3, cin=1, cout=8, simd=1, pe=2, fold=4, out_kind=0, used=["F4_320 L1 (MAX_W 320)"],
                  max_w=320, groups=g320))
    v.append(dict(k=3, cin=8, cout=16, simd=8, pe=1, fold=16, out_kind=0, used=["F4_320 L2 (MAX_W 160)"],
                  max_w=160, groups=[[160, 3, 1], [152, 2, 1], [20, 4, 2], [2, 2, 1]]))
    v.append(dict(k=3, cin=16, cout=32, simd=8, pe=1, fold=64, out_kind=0, used=["F4_320 L3 (MAX_W 80)"],
                  max_w=80, groups=[[80, 2, 1], [72, 2, 1], [10, 3, 1]]))
    v.append(dict(k=3, cin=32, cout=32, simd=4, pe=1, fold=256, out_kind=0, used=["F4_320 L4 (MAX_W 40)"],
                  max_w=40, groups=[[40, 2, 1], [5, 3, 1]]))
    v.append(dict(k=1, cin=32, cout=14, simd=2, pe=1, fold=224, out_kind=1, used=["F4_320 L5 (MAX_W 40)"],
                  max_w=40, groups=[[40, 2, 1], [37, 1, 1], [3, 2, 1]]))
    # PCB: L1 2->8 (CIN 2, SIMD 2, PE 2): full default plan at MAX_W 16 and wide frames at MAX_W 256
    v.append(dict(k=3, cin=2, cout=8, simd=2, pe=2, fold=4, out_kind=0, used=["F4_pcb L1 (CIN 2)"]))
    v.append(dict(k=3, cin=2, cout=8, simd=2, pe=2, fold=4, out_kind=0, used=["F4_pcb L1 (MAX_W 256)"],
                  max_w=256, groups=[[256, 3, 1], [248, 2, 1], [40, 4, 2], [2, 2, 2]]))
    v.append(dict(k=3, cin=8, cout=16, simd=8, pe=1, fold=16, out_kind=0, used=["F4_pcb L2 (MAX_W 128)"],
                  max_w=128, groups=[[128, 3, 1], [120, 2, 1], [16, 4, 1]]))
    return v


def plan(c, quick=False):
    """Runs (random gaps, full rate, periodic) with frame groups sized by fold."""
    fold = c["fold"]
    if c["k"] == 3:
        small = [[2, 2, 3], [2, 3, 2], [3, 2, 2], [4, 4, 2]]
        med = [[8, 4, 2], [5, 7, 1], [16, 8, 1]]
        big = [[16, 16, 1]]
        tp = [[8, 4, 3], [2, 2, 4], [2, 3, 3], [3, 2, 3]]
    else:
        small = [[2, 2, 2], [1, 3, 2], [3, 1, 1], [4, 4, 2]]
        med = [[8, 4, 2], [5, 7, 1], [16, 8, 1]]
        big = [[16, 16, 1]]
        tp = [[8, 4, 3], [2, 2, 4], [1, 1, 5]]
    if fold <= 16:
        grp = small + med + big
    elif fold <= 64:
        grp = small + med
    elif fold <= 256:
        grp = small + [[8, 4, 1]]
    else:
        grp = small[:3] + [[4, 4, 1]]
    if fold >= 256:
        tp = tp[1:]
    if c.get("groups"):
        grp = tp = c["groups"]
    if quick:
        grp = grp[:2]
    runs = [dict(name="rnd_a", mode="random", p_in=0.6, p_out=0.5, groups=grp),
            dict(name="rnd_b", mode="random", p_in=0.25, p_out=0.9, groups=grp[: max(2, len(grp) // 2)]),
            dict(name="full", mode="full", groups=tp),
            dict(name="periodic", mode="periodic", groups=tp)]
    if fold <= 64 and not quick:
        runs.insert(2, dict(name="rnd_c", mode="random", p_in=0.95, p_out=0.3, groups=grp[:4]))
    return runs


def cfg_name(c):
    n = f"k{c['k']}_ci{c['cin']}_co{c['cout']}_s{c['simd']}_p{c['pe']}_o{c['out_kind']}"
    if c.get("defines"):
        n += "_" + "_".join(c["defines"])
    if c.get("m8"):
        n += "_m8"
    if c.get("max_w", 16) != 16:
        n += f"_mw{c['max_w']}"
    return n


def run_one(c, seed, quick):
    from cocotb_tools.runner import get_runner
    name = f"{cfg_name(c)}_seed{seed}"
    d = os.path.join(OUT, name)
    os.makedirs(d, exist_ok=True)
    w, b, m, s = conv_ref.random_params(seed * 1000 + c["cin"] * 7 + c["cout"], c["cin"], c["cout"],
                                        c["k"], c["out_kind"], allow_m8=c.get("m8", False))
    wf, qf = conv_ref.write_roms(d, w, b, m, s, c["simd"], c["pe"])
    top = "sd_conv3x3" if c["k"] == 3 else "sd_conv1x1"
    params = dict(CIN=c["cin"], COUT=c["cout"], SIMD=c["simd"], PE=c["pe"], MAX_W=c.get("max_w", 16),
                  OUT_KIND=c["out_kind"], W_FILE=f'"{wf}"', Q_FILE=f'"{qf}"')
    runner = get_runner("icarus")
    runner.build(sources=SRC, hdl_toplevel=top, parameters=params, build_dir=d,
                 defines=c.get("defines", {}), always=True, timescale=("1ns", "1ps"),
                 log_file=os.path.join(d, "build.log"))
    tcfg = dict(kind=f"{c['k']}x{c['k']}", cin=c["cin"], cout=c["cout"], simd=c["simd"],
                pe=c["pe"], out_kind=c["out_kind"], fold=c["fold"],
                params=os.path.join(d, "params.npz"), seed=seed, runs=plan(c, quick),
                result=os.path.join(d, "result.json"))
    cf = os.path.join(d, "tbcfg.json")
    json.dump(tcfg, open(cf, "w"), indent=1)
    if os.path.exists(tcfg["result"]):
        os.remove(tcfg["result"])
    xml = runner.test(test_module="test_conv", hdl_toplevel=top, build_dir=d, test_dir=d,
                      extra_env={"SDTB_CFG": cf, "PYTHONPATH": HERE + os.pathsep +
                                 os.environ.get("PYTHONPATH", "")},
                      log_file=os.path.join(d, "sim.log"))
    from cocotb_tools.runner import get_results
    ntests, nfail = get_results(xml)
    res = json.load(open(tcfg["result"])) if os.path.exists(tcfg["result"]) else None
    return dict(name=name, cfg=c, ok=(nfail == 0 and ntests > 0 and res is not None), result=res)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-j", type=int, default=os.cpu_count() or 2)
    ap.add_argument("--filter", default="")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--seeds", type=int, default=2)
    ap.add_argument("--variants", action="store_true", help="v2.3: the F4_320 / F4_pcb conv instances instead")
    a = ap.parse_args()
    global OUT
    if a.variants:
        OUT = os.path.join(BUILD, "conv_tests_variants")
    jobs = [(c, sd) for c in (variant_matrix() if a.variants else matrix()) for sd in range(1, a.seeds + 1)
            if a.filter in cfg_name(c)]
    if not jobs:                         # review round 2, N7: an empty selection is a failure
        print(f"run_conv: no configuration matches --filter '{a.filter}'")
        sys.exit(1)
    os.makedirs(OUT, exist_ok=True)

    def wrap(job):
        try:
            r = run_one(job[0], job[1], a.quick)
        except Exception:
            traceback.print_exc()
            r = dict(name=f"{cfg_name(job[0])}_seed{job[1]}", cfg=job[0], ok=False, result=None)
        print(("PASS " if r["ok"] else "FAIL ") + r["name"], flush=True)
        return r

    with ThreadPoolExecutor(a.j) as ex:
        res = list(ex.map(wrap, jobs))

    lines = ["| config (k,CIN,COUT,SIMD,PE,kind) | used by | fold | MAX_W | seed | pixels | mismatches | "
             "full-rate cycles/px (min/max) | periodic back-pressure | cycles | status |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in res:
        c = r["cfg"]
        rr = r["result"] or {}
        full = [x for x in rr.get("runs", []) if x["mode"] == "full"]
        per = [x for x in rr.get("runs", []) if x["mode"] == "periodic"]
        fmn = min((v["min"] for x in full for v in x["intervals"].values()), default=None)
        fmx = max((v["max"] for x in full for v in x["intervals"].values()), default=None)
        bp = sum(x["backpressure"] for x in per) if per else None
        extra = ("+" + ",".join(c["defines"])) if c.get("defines") else ""
        lines.append(f"| {c['k']}x{c['k']},{c['cin']},{c['cout']},{c['simd']},{c['pe']},"
                     f"{'u8' if c['out_kind'] == 0 else 's16'}{extra} | {' '.join(c['used'])} | "
                     f"{c['fold']} | {c.get('max_w', 16)} | {r['name'].split('seed')[-1]} | {rr.get('outputs', '-')} | "
                     f"{rr.get('mismatches', '-')} | {fmn}/{fmx} | {bp} | {rr.get('cycles', '-')} | "
                     f"{'PASS' if r['ok'] else 'FAIL'} |")
    md = "\n".join(lines)
    open(os.path.join(OUT, "summary.md"), "w").write(md + "\n")
    json.dump(res, open(os.path.join(OUT, "summary.json"), "w"), indent=1, default=str)
    print(md)
    nf = sum(not r["ok"] for r in res)
    print(f"\n{len(res) - nf}/{len(res)} passed")
    sys.exit(1 if nf else 0)


if __name__ == "__main__":
    main()
