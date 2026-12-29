"""cocotb testbench for sd_conv3x3 / sd_conv1x1 (Icarus).

Configuration comes from the JSON file named by env SDTB_CFG (written by run_conv.py):
  kind ("3x3"|"1x1"), cin, cout, simd, pe, out_kind, fold, params (npz with w,b,m,s), seed,
  runs: [{name, mode: random|full|periodic, p_in, p_out, groups: [[W, H, nframes], ...]}],
  result: path of the JSON result file written by this test.
Modes:
  random   : random TVALID gaps on the input (p_in = P(valid asserted) per idle cycle) and random
             TREADY on the output (p_out), AXI rules respected (valid held until accepted).
  full     : input valid whenever data remains, output ready always 1 -> measures cycles per
             output pixel (must equal fold exactly, across row/frame boundaries).
  periodic : input pixel n offered at cycle t0 + n*fold exactly, output ready always 1 -> counts
             back-pressure cycles (s_valid & !s_ready), must be 0.
Every group of back-to-back frames is fully drained before cfg_w/cfg_h change.
Driving/sampling is done on the falling edge: s_ready and m_valid are pure state, so the
transfers of the next rising edge are known at the falling edge.
"""
from __future__ import annotations

import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
import conv_ref  # noqa: E402

import cocotb  # noqa: E402
from cocotb.clock import Clock  # noqa: E402
from cocotb.triggers import FallingEdge, RisingEdge  # noqa: E402


def _u(sig) -> int:
    return sig.value.to_unsigned()


@cocotb.test()
async def conv_test(dut):
    cfg = json.load(open(os.environ["SDTB_CFG"]))
    prm = np.load(cfg["params"])
    w, b, m, s = prm["w"], prm["b"], prm["m"], prm["s"]
    fold = cfg["fold"]
    ok = cfg["out_kind"]
    rng = np.random.default_rng(cfg["seed"])

    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.rst_n.value = 0
    dut.s_valid.value = 0
    dut.s_data.value = 0
    dut.s_sof.value = 0
    dut.s_eol.value = 0
    dut.m_ready.value = 0
    dut.cfg_w.value = 2
    dut.cfg_h.value = 2
    for _ in range(5):
        await RisingEdge(dut.clk)
    dut.rst_n.value = 1

    cyc = 0
    results = {"runs": [], "mismatches": 0, "outputs": 0}
    log = dut._log

    for run in cfg["runs"]:
        mode = run["mode"]
        rres = {"name": run["name"], "mode": mode, "mismatches": 0, "outputs": 0,
                "backpressure": 0, "intervals": {}, "frames": 0}
        for (W, H, nf) in run["groups"]:
            await FallingEdge(dut.clk)
            cyc += 1
            dut.cfg_w.value = W
            dut.cfg_h.value = H
            ins, exp = [], []
            for f in range(nf):
                style = "mixed"
                u = rng.random()
                if u < 0.06:
                    style = "zeros"
                elif u < 0.12:
                    style = "ones255"
                x = conv_ref.random_image(rng, cfg["cin"], H, W, style)
                ins += conv_ref.pack_pixels(x)
                exp += conv_ref.expected_vectors(x, w, b, m, s, ok)
            rres["frames"] += nf
            i_idx = o_idx = 0
            cur_v = False
            t0 = cyc + 1
            out_cyc = []
            limit = cyc + 200 + len(ins) * (fold + 4) * (12 if mode == "random" else 2)
            while o_idx < len(exp):
                await FallingEdge(dut.clk)
                cyc += 1
                if os.environ.get("SDTB_DBG") and cyc % 50 == 0:
                    log.info(f"cyc {cyc} in {i_idx} out {o_idx} cur_v {cur_v}")
                if cyc > limit:
                    raise AssertionError(f"timeout in run {run['name']} group {W}x{H}: "
                                         f"in {i_idx}/{len(ins)} out {o_idx}/{len(exp)}")
                # ---- input
                if i_idx < len(ins) and not cur_v:
                    if mode == "random":
                        cur_v = rng.random() < run["p_in"]
                    elif mode == "full":
                        cur_v = True
                    else:
                        cur_v = cyc >= t0 + i_idx * fold
                if cur_v:
                    d, so, eo = ins[i_idx]
                    dut.s_data.value = d
                    dut.s_sof.value = so
                    dut.s_eol.value = eo
                dut.s_valid.value = int(cur_v)
                if cur_v:
                    if int(dut.s_ready.value):
                        i_idx += 1
                        cur_v = False
                    else:
                        rres["backpressure"] += 1
                # ---- output
                mr = 1 if mode != "random" else int(rng.random() < run["p_out"])
                dut.m_ready.value = mr
                if mr and int(dut.m_valid.value):
                    ed, es, ee = exp[o_idx]
                    try:
                        gd = _u(dut.m_data)
                        gs = int(dut.m_sof.value)
                        ge = int(dut.m_eol.value)
                    except ValueError:
                        gd, gs, ge = None, None, None
                    if (gd, gs, ge) != (ed, es, ee):
                        rres["mismatches"] += 1
                        if rres["mismatches"] <= 5:
                            log.error(f"MISMATCH run={run['name']} {W}x{H} pix {o_idx}: "
                                      f"got {gd if gd is None else hex(gd)} sof={gs} eol={ge} "
                                      f"exp {hex(ed)} sof={es} eol={ee}")
                    o_idx += 1
                    out_cyc.append(cyc)
            await FallingEdge(dut.clk)
            cyc += 1
            dut.s_valid.value = 0
            dut.m_ready.value = 0
            # spurious extra output?
            for _ in range(3):
                await FallingEdge(dut.clk)
                cyc += 1
            if int(dut.m_valid.value):
                rres["mismatches"] += 1
                log.error("extra output beat after group")
            rres["outputs"] += len(exp)
            d = np.diff(np.array(out_cyc)) if len(out_cyc) > 1 else np.array([fold])
            key = f"{W}x{H}x{nf}"
            rres["intervals"][key] = {"min": int(d.min()), "max": int(d.max()),
                                      "mean": float(d.mean()),
                                      "n_not_fold": int(np.sum(d != fold))}
        results["runs"].append(rres)
        results["mismatches"] += rres["mismatches"]
        results["outputs"] += rres["outputs"]
        log.info(f"run {run['name']} ({mode}): {rres['outputs']} px, "
                 f"{rres['mismatches']} mismatches, bp={rres['backpressure']}, "
                 f"intervals={rres['intervals']}")

    results["cycles"] = cyc
    with open(cfg["result"], "w") as f:
        json.dump(results, f, indent=1)

    assert results["mismatches"] == 0, f"{results['mismatches']} mismatches"
    for r in results["runs"]:
        if r["mode"] == "periodic":
            assert r["backpressure"] == 0, f"run {r['name']}: input back-pressured {r['backpressure']} cycles"
        if r["mode"] == "full" and fold >= 2:
            for k, v in r["intervals"].items():
                assert v["n_not_fold"] == 0, f"run {r['name']} {k}: bubbles {v}"
