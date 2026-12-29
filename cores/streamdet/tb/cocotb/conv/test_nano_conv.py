"""cocotb testbench for sd_nano_conv (iCE40 nano tap-serial conv engine + fused max pool), Icarus. v2.3.

Configuration: JSON named by env SDTB_CFG (written by run_nano_conv.py):
  k, cin, cout, pool, out_kind, nstep, params (npz w,b,m,s), seed, result,
  runs: [{name, mode: random|full, p_in, p_out, groups: [[W, H, nframes], ...]}]
Expected output = golden.conv_acc -> golden.requant -> golden.maxpool2 applied POOL times (contract §2),
i.e. built only from the golden model, never from the RTL. Modes:
  random : random TVALID gaps (AXI: valid and data held until accepted) and random TREADY
  full   : input valid whenever data remains, output ready always: clocks per conv pixel over each
           whole group minus a line-buffer fill allowance ((W+2)*CIN + 30 clocks: the first conv
           pixel waits for input (1, 1)) must stay within the engine's documented bound NSTEP + 14
           (gen_rtl.SERIAL_OVERHEAD, which the generator checks against the layer's pixel interval).
Every group of back-to-back frames is drained before cfg_w / cfg_h change. Driving/sampling on the
falling edge (s_ready and m_valid are registers).
"""
from __future__ import annotations

import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
import conv_ref  # noqa: E402
from streamdet import golden  # noqa: E402

import cocotb  # noqa: E402
from cocotb.clock import Clock  # noqa: E402
from cocotb.triggers import FallingEdge, RisingEdge  # noqa: E402


def expected(x, w, b, m, s, out_kind, pool):
    acc = golden.conv_acc(x.astype(np.int64), w.astype(np.int64))
    y = golden.requant(acc, b, m, s, "u8" if out_kind == 0 else "s16")
    for _ in range(pool):
        y = golden.maxpool2(y)
    cout, h, wd = y.shape
    ob = 8 if out_kind == 0 else 16
    mask = (1 << ob) - 1
    out = []
    for r in range(h):
        for c in range(wd):
            v = 0
            for co in range(cout):
                v |= (int(y[co, r, c]) & mask) << (co * ob)
            out.append((v, int(r == 0 and c == 0), int(c == wd - 1)))
    return out


@cocotb.test()
async def nano_conv_test(dut):
    cfg = json.load(open(os.environ["SDTB_CFG"]))
    prm = np.load(cfg["params"])
    w, b, m, s = prm["w"], prm["b"], prm["m"], prm["s"]
    pool, ok = cfg["pool"], cfg["out_kind"]
    bound = cfg["nstep"] + 14          # documented clocks per conv pixel (docs/nano.md, gen_rtl SERIAL_OVERHEAD)
    rng = np.random.default_rng(cfg["seed"])

    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.rst_n.value = 0
    dut.s_valid.value = 0
    dut.s_data.value = 0
    dut.s_sof.value = 0
    dut.s_eol.value = 0
    dut.m_ready.value = 0
    dut.cfg_w.value = 4
    dut.cfg_h.value = 4
    for _ in range(5):
        await RisingEdge(dut.clk)
    dut.rst_n.value = 1

    cyc = 0
    results = {"runs": [], "mismatches": 0, "outputs": 0, "max_cpp": 0.0, "bound": bound}
    log = dut._log
    for run in cfg["runs"]:
        mode = run["mode"]
        rres = {"name": run["name"], "mode": mode, "mismatches": 0, "outputs": 0, "max_cpp": 0.0}
        for (W, H, nf) in run["groups"]:
            for _ in range(3):
                await FallingEdge(dut.clk)
                cyc += 1
            dut.cfg_w.value = W
            dut.cfg_h.value = H
            for _ in range(3):           # registered thresholds follow cfg_w one clock later
                await FallingEdge(dut.clk)
                cyc += 1
            ins, exp = [], []
            for _f in range(nf):
                u = rng.random()
                style = "zeros" if u < 0.05 else ("ones255" if u < 0.1 else "mixed")
                x = conv_ref.random_image(rng, cfg["cin"], H, W, style)
                ins += conv_ref.pack_pixels(x)
                exp += expected(x, w, b, m, s, ok, pool)
            i_idx = o_idx = 0
            cur_v = False
            t_first = cyc + 1
            limit = cyc + 500 + len(ins) * (cfg["nstep"] + 20) * (8 if mode == "random" else 2)
            while o_idx < len(exp):
                await FallingEdge(dut.clk)
                cyc += 1
                if cyc > limit:
                    raise AssertionError(f"timeout in run {run['name']} group {W}x{H}: "
                                         f"in {i_idx}/{len(ins)} out {o_idx}/{len(exp)}")
                if i_idx < len(ins) and not cur_v:
                    cur_v = (rng.random() < run["p_in"]) if mode == "random" else True
                if cur_v:
                    d, so, eo = ins[i_idx]
                    dut.s_data.value = d
                    dut.s_sof.value = so
                    dut.s_eol.value = eo
                dut.s_valid.value = int(cur_v)
                if cur_v and int(dut.s_ready.value):
                    i_idx += 1
                    cur_v = False
                mr = 1 if mode != "random" else int(rng.random() < run["p_out"])
                dut.m_ready.value = mr
                if mr and int(dut.m_valid.value):
                    ed, es, ee = exp[o_idx]
                    try:
                        got = (dut.m_data.value.to_unsigned(), int(dut.m_sof.value), int(dut.m_eol.value))
                    except ValueError:
                        got = (None, None, None)
                    if got != (ed, es, ee):
                        rres["mismatches"] += 1
                        if rres["mismatches"] <= 5:
                            log.error(f"MISMATCH run={run['name']} {W}x{H} out {o_idx}: got "
                                      f"{got[0] if got[0] is None else hex(got[0])} sof={got[1]} eol={got[2]} "
                                      f"exp {hex(ed)} sof={es} eol={ee}")
                    o_idx += 1
            if mode == "full":   # whole group: clocks per conv pixel (input always available, sink always ready)
                fill = (W + 2) * cfg["cin"] + 30 if cfg["k"] == 3 else 30    # first conv pixel waits for W+2 inputs
                rres["max_cpp"] = max(rres["max_cpp"], (cyc - t_first - fill) / len(ins))
            await FallingEdge(dut.clk)   # let the last handshake (sampled above) happen at the rising edge
            cyc += 1
            dut.s_valid.value = 0
            dut.m_ready.value = 0
            for _ in range(4):
                await FallingEdge(dut.clk)
                cyc += 1
            if int(dut.m_valid.value):
                rres["mismatches"] += 1
                log.error("extra output beat after group")
            rres["outputs"] += len(exp)
        results["runs"].append(rres)
        results["mismatches"] += rres["mismatches"]
        results["outputs"] += rres["outputs"]
        results["max_cpp"] = max(results["max_cpp"], rres["max_cpp"])
        log.info(f"run {run['name']} ({mode}): {rres['outputs']} px, {rres['mismatches']} mismatches, "
                 f"clocks per conv pixel (full rate, whole group minus the line-buffer fill allowance) {rres['max_cpp']:.1f} "
                 f"(bound {bound})")
    results["cycles"] = cyc
    with open(cfg["result"], "w") as f:
        json.dump(results, f, indent=1)
    assert results["mismatches"] == 0, f"{results['mismatches']} mismatches"
    assert results["max_cpp"] <= bound, f"clocks per conv pixel {results['max_cpp']:.1f} > bound {bound}"
