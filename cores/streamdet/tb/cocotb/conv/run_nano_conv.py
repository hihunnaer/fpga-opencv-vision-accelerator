#!/usr/bin/env python3
"""Build + run the sd_nano_conv cocotb tests (Icarus), v2.3 (nano variant unit level).

usage: python3 tb/cocotb/conv/run_nano_conv.py [-j N] [--filter SUBSTR] [--quick] [--seeds N]
Configurations: the four layers of rtl/generated/nano exactly as generated (K, CIN, COUT, POOL, MAX_W,
OUT_KIND, BIASW 16, RQ_LOW 16, constant requant shift) with random int4 weights / q-params of that shape,
plus extras: per-channel requant shift from the q-ROM (RQ_SHIFT = 0) with the extreme parameter categories of
conv_ref.random_params (M0 = 1 / 65535, shift 1 / 47, saturating biases, BIASW 32), int4 weight -8, a 2x2
pool on a 2-channel input, and a K = 1 int16 head with COUT not a power of two.
Writes build/nano_conv_tests/summary.{md,json}; exit status != 0 on any failure.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import conv_ref  # noqa: E402
from streamdet import romfmt  # noqa: E402

REPO = conv_ref.REPO
RTL = os.environ.get("SD_RTL", os.path.join(REPO, "rtl"))      # v2.3: SD_RTL / SD_BUILD_ROOT: mutation runs
BUILD = os.environ.get("SD_BUILD_ROOT", os.path.join(REPO, "build"))
SRC = [os.path.join(RTL, f) for f in ("sd_ram_sdp.sv", "sd_rom.sv", "sd_conv_mul4x8.sv", "sd_conv_requant.sv",
                                      "sd_nano_conv.sv")]
OUT = os.path.join(BUILD, "nano_conv_tests")


def matrix():
    # name, k, cin, cout, pool, max_w, out_kind, biasw, const_shift, m8, groups [W, H, nframes] (W, H multiples
    # of 2^pool), used-by
    sq = lambda p: 1 << p  # noqa: E731
    return [
        dict(name="L1_k3_ci1_co8_p2", k=3, cin=1, cout=8, pool=2, max_w=128, ok=0, biasw=16, cs=True,
             groups=[[16, 8, 2], [128, 4, 1], [4, 4, 2], [40, 8, 1]], used="nano L1"),
        dict(name="L2_k3_ci8_co16_p1", k=3, cin=8, cout=16, pool=1, max_w=32, ok=0, biasw=16, cs=True,
             groups=[[4, 4, 1], [2, 2, 2], [32, 2, 1], [6, 4, 1]], used="nano L2"),
        dict(name="L3_k3_ci16_co16_p0", k=3, cin=16, cout=16, pool=0, max_w=16, ok=0, biasw=16, cs=True,
             groups=[[2, 2, 1], [3, 2, 1], [2, 3, 1]], used="nano L3"),
        dict(name="L4_k1_ci16_co14", k=1, cin=16, cout=14, pool=0, max_w=16, ok=1, biasw=16, cs=True,
             groups=[[4, 4, 2], [16, 2, 1], [2, 2, 2]], used="nano L4 (head)"),
        # extras
        dict(name="x_k3_ci2_co4_p0_qshift", k=3, cin=2, cout=4, pool=0, max_w=16, ok=0, biasw=32, cs=False,
             m8=True, groups=[[2, 2, 2], [5, 3, 1], [16, 4, 1], [3, 7, 1]], used="extra: per-channel shift, w=-8"),
        dict(name="x_k3_ci2_co2_p1", k=3, cin=2, cout=2, pool=1, max_w=8, ok=0, biasw=32, cs=False,
             groups=[[2, 2, 3], [8, 4, 1], [4, 6, 1]], used="extra: 2x2 pool, CIN 2"),
        dict(name="x_k1_ci4_co3_s16", k=1, cin=4, cout=3, pool=0, max_w=16, ok=1, biasw=32, cs=False,
             groups=[[1, 1, 3], [7, 2, 1], [16, 3, 1]], used="extra: 1x1 int16, COUT 3"),
        dict(name="x_k3_ci1_co1_p2", k=3, cin=1, cout=1, pool=2, max_w=16, ok=0, biasw=16, cs=True,
             groups=[[4, 4, 2], [16, 8, 1], [8, 4, 1]], used="extra: COUT 1, 4x4 pool"),
    ]


def make_params(c, seed):
    w, b, m, s = conv_ref.random_params(seed, c["cin"], c["cout"], c["k"], c["ok"], allow_m8=c.get("m8", False))
    if c["biasw"] < 32:              # nano tops: 16-bit bias (BIASW 16): keep it representable
        lim = (1 << (c["biasw"] - 1)) - 1
        b = np.clip(b, -lim, lim)
    if c["cs"]:                      # constant requant shift (RQ_SHIFT = s, --common-shift export)
        s = np.full_like(s, int(s[0]))
    return w, b, m, s


def run_one(c, seed, quick):
    from cocotb_tools.runner import get_results, get_runner
    name = f"{c['name']}_seed{seed}"
    d = os.path.join(OUT, name)
    os.makedirs(d, exist_ok=True)
    w, b, m, s = make_params(c, seed * 1000 + c["cin"] * 7 + c["cout"])
    wf, qf = os.path.join(d, "w.hex"), os.path.join(d, "q.hex")
    romfmt.write_weight_rom_serial(wf, w)
    romfmt.write_qparam_rom(qf, b, m, s)
    np.savez(os.path.join(d, "params.npz"), w=w, b=b, m=m, s=s)
    params = dict(K=c["k"], CIN=c["cin"], COUT=c["cout"], POOL=c["pool"], MAX_W=c["max_w"], OUT_KIND=c["ok"],
                  BIASW=c["biasw"], RQ_LOW=16, RQ_SHIFT=int(s[0]) if c["cs"] else 0,
                  W_FILE=f'"{wf}"', Q_FILE=f'"{qf}"')
    runner = get_runner("icarus")
    runner.build(sources=SRC, hdl_toplevel="sd_nano_conv", parameters=params, build_dir=d, always=True,
                 timescale=("1ns", "1ps"), log_file=os.path.join(d, "build.log"))
    grp = c["groups"][:2] if quick else c["groups"]
    runs = [dict(name="rnd_a", mode="random", p_in=0.6, p_out=0.5, groups=grp),
            dict(name="full", mode="full", groups=grp)]
    if not quick:
        runs.insert(1, dict(name="rnd_b", mode="random", p_in=0.2, p_out=0.95, groups=grp[:2]))
    tcfg = dict(k=c["k"], cin=c["cin"], cout=c["cout"], pool=c["pool"], out_kind=c["ok"],
                nstep=c["cout"] * c["cin"] * c["k"] ** 2, params=os.path.join(d, "params.npz"),
                seed=seed, runs=runs, result=os.path.join(d, "result.json"))
    cf = os.path.join(d, "tbcfg.json")
    json.dump(tcfg, open(cf, "w"), indent=1)
    if os.path.exists(tcfg["result"]):
        os.remove(tcfg["result"])
    xml = runner.test(test_module="test_nano_conv", hdl_toplevel="sd_nano_conv", build_dir=d, test_dir=d,
                      extra_env={"SDTB_CFG": cf, "PYTHONPATH": os.pathsep.join(
                          [HERE, os.path.join(REPO, "python"), os.environ.get("PYTHONPATH", "")])},
                      log_file=os.path.join(d, "sim.log"))
    ntests, nfail = get_results(xml)
    res = json.load(open(tcfg["result"])) if os.path.exists(tcfg["result"]) else None
    return dict(name=name, cfg=c, ok=(nfail == 0 and ntests > 0 and res is not None), result=res)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-j", type=int, default=os.cpu_count() or 2)
    ap.add_argument("--filter", default="")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--seeds", type=int, default=2)
    a = ap.parse_args()
    jobs = [(c, sd) for c in matrix() for sd in range(1, a.seeds + 1) if a.filter in c["name"]]
    if not jobs:
        print(f"run_nano_conv: no configuration matches --filter '{a.filter}'")
        sys.exit(1)
    os.makedirs(OUT, exist_ok=True)

    def wrap(job):
        try:
            r = run_one(job[0], job[1], a.quick)
        except Exception:
            traceback.print_exc()
            r = dict(name=f"{job[0]['name']}_seed{job[1]}", cfg=job[0], ok=False, result=None)
        print(("PASS " if r["ok"] else "FAIL ") + r["name"], flush=True)
        return r

    with ThreadPoolExecutor(a.j) as ex:
        res = list(ex.map(wrap, jobs))
    lines = ["| config | used by | K,CIN,COUT,POOL,MAX_W,kind | seed | outputs | mismatches | clk/conv px (full) | "
             "bound | status |", "|---|---|---|---|---|---|---|---|---|"]
    for r in res:
        c, rr = r["cfg"], r["result"] or {}
        lines.append(f"| {c['name']} | {c['used']} | {c['k']},{c['cin']},{c['cout']},{c['pool']},{c['max_w']},"
                     f"{'u8' if c['ok'] == 0 else 's16'} | {r['name'].split('seed')[-1]} | {rr.get('outputs', '-')} | "
                     f"{rr.get('mismatches', '-')} | {rr.get('max_cpp', 0):.1f} | {rr.get('bound', '-')} | "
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
