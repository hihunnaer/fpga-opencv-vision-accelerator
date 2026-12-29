"""Full 3A (AE + AWB + AF) firmware-in-the-loop on isp_top (cocotb 2.1 + Icarus 12), v1.7.

Closed through the register file: the RAW of frame k+1 is rendered by the lens /
defocus + sensor model (golden/lens_model.render_raw) at the lens position and
exposure that the firmware computed from the statistics the RTL produced for
frame k, read over AXI4-Lite:
  AE  : 64-bin luma histogram (AE_HIST_IDX / AE_HIST_DATA)   -> exposure
  AWB : AWB_SUM / AWB_CNT                                     -> WB_GAIN (shadowed)
  AF  : 48 zones x {FV, luma sum} (AF_IDX / AF_DATA)          -> lens_pos
Live checks against scripts/af_loop_twin.twin_3a (same firmware functions, same
per-frame noise RNG): exposure / gains / lens sequences, AF + histogram
statistics, every output beat.  Dump: build/af_loop/rtl_dump.npz + rtl_summary.json.
"""
from __future__ import annotations

import json
import os
import time

import numpy as np

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, with_timeout

import ae_fw
import af_fw
import af_loop_twin as T
import awb_fw
import lens_model as L
from isp_bfm import AxiLite, Stream
from test_awb_loop import ST_STATS_OVERRUN, ST_STATS_READY, frame_beats, load_config, reset


@cocotb.test()
async def ae_awb_af_loop(dut):
    log = dut._log
    t_wall = time.time()
    sc = T.scene_3a()
    twin, _ = T.twin_3a(sc)
    nf = T.A3["frames"]
    cfg = T.isp_cfg(sc, [256, 256, 256])
    W, H = cfg["WIDTH"], cfg["HEIGHT"]
    n_px = W * H
    rng = np.random.default_rng(4404)

    Clock(dut.clk, 10, unit="ns").start()
    axil = AxiLite(dut)
    stream = Stream(dut, 4404, tvalid_pct=90, ready_on=24, ready_off=3)
    await reset(dut)
    await load_config(dut, axil, cfg, log)
    stream.start()

    e, g = T.A3["e0"], [256, 256, 256]
    hc = af_fw.HillClimb(L.N_POS, T.A3["start"])
    prev = None
    dump = dict(tdata=np.zeros((nf, H, W), np.int64), exposure=np.zeros(nf, np.int64),
                gains=np.zeros((nf, 3), np.int64), lens=np.zeros(nf, np.int64), hist=np.zeros((nf, 64), np.int64),
                af=np.zeros((nf, 96), np.int64))
    errors = []
    n_done = 0
    for k in range(nf):
        lens = hc.pos
        raw = L.render_raw(sc, lens, e, T.frame_rng(sc["seed"], k))      # lens + exposure from RTL data
        stream.send(frame_beats(raw, cfg["RAW_BITS"], rng))
        ev = stream.expect((k + 1) * n_px)
        try:
            await with_timeout(ev.wait(), (6 * n_px + 20000) * 10, "ns")
        except Exception:
            errors.append(f"frame {k}: timeout")
            break
        status = 0
        for _ in range(64):
            status = await axil.read("STATUS")
            if status & ST_STATS_READY:
                break
        s_lo = [await axil.read(f"AWB_SUM_{c}_LO") for c in "RGB"]
        s_hi = [await axil.read(f"AWB_SUM_{c}_HI") for c in "RGB"]
        n_c = [await axil.read(f"AWB_CNT_{c}") for c in "RGB"]
        hist = []
        for i in range(64):
            await axil.write("AE_HIST_IDX", i)
            hist.append(await axil.read("AE_HIST_DATA"))
        fv, ys = [], []
        for z in range(48):
            await axil.write("AF_IDX", z)
            fv.append(await axil.read("AF_DATA"))
            await axil.write("AF_IDX", z | 64)
            ys.append(await axil.read("AF_DATA"))
        stats = dict(SUM=[lo | (hi << 32) for lo, hi in zip(s_lo, s_hi)], CNT=n_c, HIST=hist)
        if (await axil.read("STATUS")) & ST_STATS_OVERRUN:
            errors.append(f"frame {k}: stats_overrun while reading")
        await axil.write("STATUS", ST_STATS_READY)
        # ---- firmware: AF on this frame's statistics, then AE / AWB ----
        fvn = af_fw.focus_value(fv, ys)
        cur = (e, list(g))
        valid = af_fw.stable(prev, cur)
        prev = cur
        state = hc.state
        if not hc.done:
            hc.step(fvn, valid)
        e_n = ae_fw.ae_update(hist, e)
        g_n = awb_fw.awb_update(stats, g)
        for i, c in enumerate("RGB"):
            await axil.write(f"WB_GAIN_{c}", g_n[i])
        # ---- checks vs twin ----
        tw = twin[k]
        a = np.asarray(stream.out[k * n_px:(k + 1) * n_px], dtype=np.int64).reshape(-1, 3)
        dump["tdata"][k].reshape(-1)[:a.shape[0]] = a[:, 0]
        dump["exposure"][k], dump["gains"][k], dump["lens"][k], dump["hist"][k] = e, g, lens, hist
        dump["af"][k] = fv + ys
        idx = np.arange(n_px)
        bad = int(((a[:, 0] != tw["tdata"].reshape(-1)) | (a[:, 1] != (idx == 0)) | (a[:, 2] != (idx % W == W - 1))).sum())
        if status != ST_STATS_READY:
            errors.append(f"frame {k}: STATUS 0x{status:x}")
        if (e, g, lens) != (tw["exposure"], tw["gains"], tw["lens"]):
            errors.append(f"frame {k}: E/gains/lens {e}/{g}/{lens} != twin {tw['exposure']}/{tw['gains']}/{tw['lens']}")
        if hist != tw["stats"]["HIST"] or stats["SUM"] != tw["stats"]["SUM"] or stats["CNT"] != tw["stats"]["CNT"]:
            errors.append(f"frame {k}: RTL AE/AWB statistics != twin")
        if fv != tw["stats"]["AF_FV"] or ys != tw["stats"]["AF_YS"]:
            errors.append(f"frame {k}: RTL AF statistics != twin")
        if bad:
            errors.append(f"frame {k}: {bad} output beats differ from the twin")
        log.info("frame %2d lens %2d %-6s%s FVn %6d | E %4d meanY %3s | g %s -> lens %2d E %4d g %s  beats %s",
                 k, lens, state, "" if valid else "(wait)", fvn, e, ae_fw.ae_mean(hist), g, hc.pos, e_n, g_n,
                 "==twin" if not bad else f"{bad} BAD")
        e, g = e_n, g_n
        n_done = k + 1
    await ClockCycles(dut.clk, 4 * W + 200)
    if len(stream.out) != n_done * n_px:
        errors.append(f"{len(stream.out)} output beats in total, expected {n_done * n_px}")
    cycles = await axil.read("CYCLES")
    os.makedirs(T.WORK, exist_ok=True)
    dump["n_frames"] = np.array(n_done)
    np.savez_compressed(os.path.join(T.WORK, "rtl_dump.npz"), **dump)
    summ = dict(n_frames=n_done, cycles=int(cycles), wall_s=round(time.time() - t_wall, 1), errors=errors[:50],
                axil_writes=axil.n_wr, axil_reads=axil.n_rd, test_passed=not errors and n_done == nf,
                af_final=hc.pos, true_best=L.true_best(sc))
    with open(os.path.join(T.WORK, "rtl_summary.json"), "w") as f:
        json.dump(summ, f, indent=1)
    for x in errors[:20]:
        log.error(x)
    assert not errors, f"{len(errors)} errors"
