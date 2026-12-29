"""3A (AE + AWB) firmware-in-the-loop on isp_top (cocotb 2.1 + Icarus 12).

Genuinely closed loop: the RAW of frame k+1 is rendered by the sensor model
(golden/ae_fw.sensor) from the exposure that the firmware computed from the
64-bin luma histogram the RTL produced for frame k (read over AXI4-Lite);
the WB gains come from the RTL's AWB statistics the same way.
Per frame: send RAW -> wait for its output EOF -> STATUS (stats_ready) ->
read AWB_SUM/CNT and the 64 AE_HIST bins -> overrun re-check -> W1C ack ->
E = ae_update(hist, E), g = awb_update(stats, g) -> write WB_GAIN (shadowed).
Live checks against scripts/ae_loop_twin.twin_loop (same firmware functions):
exposure and gain sequences, histogram, statistics, every output beat.
Dump: build/ae_loop/rtl_dump.npz + rtl_summary.json.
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
import ae_loop_twin as T
import awb_fw
from isp_bfm import AxiLite, Stream
from test_awb_loop import ST_STATS_OVERRUN, ST_STATS_READY, frame_beats, load_config, reset


@cocotb.test()
async def ae_awb_loop(dut):
    log = dut._log
    t_wall = time.time()
    sc = T.build_scene()
    twin = T.twin_loop(sc)
    cfg = dict(sc["cfg"])
    W, H = cfg["WIDTH"], cfg["HEIGHT"]
    n_px = W * H
    nf = T.N_FRAMES
    rng = np.random.default_rng(3303)

    Clock(dut.clk, 10, unit="ns").start()
    axil = AxiLite(dut)
    stream = Stream(dut, 3303, tvalid_pct=90, ready_on=24, ready_off=3)
    await reset(dut)
    await load_config(dut, axil, cfg, log)
    stream.start()

    e, g = T.E0, [256, 256, 256]
    dump = dict(tdata=np.zeros((nf, H, W), np.int64), exposure=np.zeros(nf, np.int64),
                gains=np.zeros((nf, 3), np.int64), hist=np.zeros((nf, 64), np.int64),
                stats=np.zeros((nf, 6), np.int64))
    errors = []
    n_done = 0
    for k in range(nf):
        raw = ae_fw.sensor(sc["s"][k], e, sc["bl"])          # exposure chosen by the firmware from RTL data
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
        stats = dict(SUM=[lo | (hi << 32) for lo, hi in zip(s_lo, s_hi)], CNT=n_c, HIST=hist)
        if (await axil.read("STATUS")) & ST_STATS_OVERRUN:
            errors.append(f"frame {k}: stats_overrun while reading")
        await axil.write("STATUS", ST_STATS_READY)
        e_n = ae_fw.ae_update(hist, e)
        g_n = awb_fw.awb_update(stats, g)
        for i, c in enumerate("RGB"):
            await axil.write(f"WB_GAIN_{c}", g_n[i])
        # ---- checks vs twin ----
        tw = twin[k]
        a = np.asarray(stream.out[k * n_px:(k + 1) * n_px], dtype=np.int64).reshape(-1, 3)
        dump["tdata"][k].reshape(-1)[:a.shape[0]] = a[:, 0]
        dump["exposure"][k], dump["gains"][k], dump["hist"][k] = e, g, hist
        dump["stats"][k] = stats["SUM"] + stats["CNT"]
        idx = np.arange(n_px)
        bad = int(((a[:, 0] != tw["tdata"].reshape(-1)) | (a[:, 1] != (idx == 0)) | (a[:, 2] != (idx % W == W - 1))).sum())
        if status != ST_STATS_READY:
            errors.append(f"frame {k}: STATUS 0x{status:x}")
        if e != tw["exposure"] or g != tw["gains"]:
            errors.append(f"frame {k}: exposure/gains {e}/{g} != twin {tw['exposure']}/{tw['gains']}")
        if hist != tw["stats"]["HIST"]:
            errors.append(f"frame {k}: RTL histogram != twin")
        if stats["SUM"] != tw["stats"]["SUM"] or stats["CNT"] != tw["stats"]["CNT"]:
            errors.append(f"frame {k}: RTL AWB statistics != twin")
        if bad:
            errors.append(f"frame {k}: {bad} output beats differ from the twin")
        log.info("frame %2d %-16s E %5d (%.2fx) meanY %3s g %s -> E %5d g %s  beats %s", k, sc["light"][k], e,
                 e / 256, ae_fw.ae_mean(hist), g, e_n, g_n, "==twin" if not bad else f"{bad} BAD")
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
                scene=sc["source"])
    with open(os.path.join(T.WORK, "rtl_summary.json"), "w") as f:
        json.dump(summ, f, indent=1)
    for x in errors[:20]:
        log.error(x)
    assert not errors, f"{len(errors)} errors"
