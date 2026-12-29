"""AWB firmware-in-the-loop on isp_top (cocotb 2.1 + Icarus 12).

Scene from env AWB_SCENE (synthetic | indoor1), see scripts/awb_loop_twin.py.
Per frame k (16 frames, 160x120):
  send frame k (random TVALID, bursty TREADY) -> wait for its output EOF ->
  STATUS (stats_ready, no errors / overrun) + FRAMES_IN/OUT/DROPPED/ERRORS ->
  read AWB_SUM_* / AWB_CNT_* -> re-read STATUS: stats_overrun must still be 0
  (the RTL freezes the visible bank while stats_ready=1, so the set just read
  belongs to one frame; an overrun would mean a later frame's statistics were
  discarded - firmware drops the update then) -> W1C ack STATUS.stats_ready ->
  g = golden.awb_fw.awb_update(stats, g) -> write WB_GAIN_R/G/B (shadowed: used
  from the next SOF) -> next frame.
Live checks against the twin (scripts/awb_loop_twin.twin_loop, same firmware
function): statistics, gain sequence, every output beat (TDATA + SOF + EOL).
Dumps build/awb_loop/<scene>/rtl_dump.npz + rtl_summary.json (the twin script
re-checks the dump, writes the CSV / gate / figures).
"""
from __future__ import annotations

import json
import os
import time

import numpy as np

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, with_timeout

import awb_fw
import awb_loop_twin as T
import isp_ref as R
from isp_bfm import AxiLite, Stream
from run_bitexact import reg_values

ST_STATS_READY = 1 << 9
ST_STATS_OVERRUN = 1 << 4


async def reset(dut):
    dut.rst.value = 1
    await ClockCycles(dut.clk, 8)
    dut.rst.value = 0
    await ClockCycles(dut.clk, 40)       # datapath reset is stretched to 32 cycles


async def load_config(dut, axil, cfg, log):
    vals = reg_values(cfg)
    for k, v in vals.items():
        if k != "CTRL":
            await axil.write(k, v)
    await axil.write("CTRL", vals["CTRL"])
    for k, v in vals.items():
        got = await axil.read(k)
        assert got == v, f"readback {k}: 0x{got:x} != 0x{v:x}"
    # gamma RAMs are zero in simulation: load the sRGB LUT into all three tables
    for i in range(3):
        lut = cfg["GAMMA"][i]
        await axil.write("GAMMA_SEL", i)
        await axil.write("GAMMA_ADDR", 0)
        for v in lut:
            await axil.write("GAMMA_DATA", int(v))
        assert await axil.read("GAMMA_ADDR") == 0, "GAMMA_ADDR must wrap to 0 after 4096 writes"
        for a in (0, 1, 17, 255, 1000, 2048, 4000, 4095):        # spot readback through port B
            await axil.write("GAMMA_ADDR", a)
            got = await axil.read("GAMMA_DATA")
            assert got == int(lut[a]), f"gamma[{i}][{a}] = {got} != {int(lut[a])}"
    log.info("config + gamma loaded (%d AXI writes, %d reads)", axil.n_wr, axil.n_rd)


def frame_beats(raw, raw_bits, rng):
    """(data, sof, eol) per pixel; random junk above RAW_BITS (must be ignored)."""
    h, w = raw.shape
    d = raw.reshape(-1).astype(np.int64) | (rng.integers(0, 1 << (16 - raw_bits), h * w) << raw_bits)
    idx = np.arange(h * w)
    return list(zip(d.tolist(), (idx == 0).astype(int).tolist(), (idx % w == w - 1).astype(int).tolist()))


@cocotb.test()
async def awb_loop(dut):
    name = os.environ.get("AWB_SCENE", "synthetic")
    seed = int(os.environ.get("AWB_SEED", str(2026 + 1000 * T.SCENES.index(name))))
    log = dut._log
    t_wall = time.time()
    sc = T.build_scene(name)
    twin = T.twin_loop(sc)
    cfg = dict(sc["cfg"])
    W, H = cfg["WIDTH"], cfg["HEIGHT"]
    n_px = W * H
    nf = len(sc["frames"])
    rng = np.random.default_rng(seed)

    Clock(dut.clk, 10, unit="ns").start()
    axil = AxiLite(dut)
    stream = Stream(dut, seed, tvalid_pct=90, ready_on=24, ready_off=3)
    await reset(dut)
    assert await axil.read("ID") == 0x49535033
    await load_config(dut, axil, cfg, log)
    stream.start()

    g = list(T.G0)
    dump = dict(tdata=np.zeros((nf, H, W), np.uint32), tuser=np.zeros((nf, H, W), np.uint8),
                tlast=np.zeros((nf, H, W), np.uint8), n_beats=np.zeros(nf, np.int64),
                stats=np.zeros((nf, 6), np.int64), gains=np.zeros((nf, 3), np.int64),
                gains_next=np.zeros((nf, 3), np.int64), status=np.zeros((nf, 2), np.int64),
                status_ok=np.zeros(nf, np.uint8), counters_ok=np.zeros(nf, np.uint8),
                counters=np.zeros((nf, 4), np.int64), frame_cycles=np.zeros(nf, np.int64))
    errors = []
    n_done = 0
    for k in range(nf):
        c0 = stream.cycles
        stream.send(frame_beats(sc["frames"][k], cfg["RAW_BITS"], rng))
        ev = stream.expect((k + 1) * n_px)
        try:
            await with_timeout(ev.wait(), (6 * n_px + 20000) * 10, "ns")
        except Exception:
            errors.append(f"frame {k}: timeout ({len(stream.out) - k * n_px}/{n_px} beats out, "
                          f"{stream.qi}/{n_px} in)")
            break
        dump["frame_cycles"][k] = stream.cycles - c0
        # ---------------- firmware (AXI4-Lite) ----------------
        status = 0
        for _ in range(64):
            status = await axil.read("STATUS")
            if status & ST_STATS_READY:
                break
        irq = int(dut.irq.value)
        cnt = [await axil.read(r) for r in ("FRAMES_IN", "FRAMES_OUT", "FRAMES_DROPPED", "ERRORS")]
        s_lo = [await axil.read(f"AWB_SUM_{c}_LO") for c in "RGB"]
        s_hi = [await axil.read(f"AWB_SUM_{c}_HI") for c in "RGB"]
        n_c = [await axil.read(f"AWB_CNT_{c}") for c in "RGB"]
        stats = dict(SUM=[lo | (hi << 32) for lo, hi in zip(s_lo, s_hi)], CNT=n_c)
        status_chk = await axil.read("STATUS")                      # firmware: overrun re-check
        if status_chk & ST_STATS_OVERRUN:
            errors.append(f"frame {k}: stats_overrun set while reading the statistics (update dropped)")
        await axil.write("STATUS", ST_STATS_READY)                  # W1C ack
        status_after = await axil.read("STATUS")
        irq_after = int(dut.irq.value)
        g_next = awb_fw.awb_update(stats, g)
        for i, c in enumerate("RGB"):
            await axil.write(f"WB_GAIN_{c}", g_next[i])
        gb = [await axil.read(f"WB_GAIN_{c}") for c in "RGB"]
        # ---------------- checks vs twin ----------------
        out = stream.out[k * n_px:(k + 1) * n_px]
        a = np.asarray(out, dtype=np.int64).reshape(-1, 3)
        nb = a.shape[0]
        dump["n_beats"][k] = nb
        dump["tdata"][k].reshape(-1)[:nb] = a[:, 0]
        dump["tuser"][k].reshape(-1)[:nb] = a[:, 1]
        dump["tlast"][k].reshape(-1)[:nb] = a[:, 2]
        dump["stats"][k] = stats["SUM"] + stats["CNT"]
        dump["gains"][k] = g
        dump["gains_next"][k] = g_next
        dump["status"][k] = (status, status_after)
        dump["counters"][k] = cnt
        st_ok = status == ST_STATS_READY and irq == 1 and status_after == 0 and irq_after == 0
        cn_ok = cnt == [k + 1, k + 1, 0, 0]
        dump["status_ok"][k] = st_ok
        dump["counters_ok"][k] = cn_ok
        tw = twin[k]
        idx = np.arange(n_px)
        bad_beats = int(((a[:, 0] != tw["tdata"].reshape(-1)) | (a[:, 1] != (idx == 0)) |
                         (a[:, 2] != (idx % W == W - 1))).sum())
        ok_stats = stats["SUM"] == tw["stats"]["SUM"] and stats["CNT"] == tw["stats"]["CNT"]
        ok_gains = g == tw["gains"] and g_next == tw["next"]
        if not st_ok:
            errors.append(f"frame {k}: STATUS 0x{status:x} irq {irq} -> after ack 0x{status_after:x} irq {irq_after}")
        if not cn_ok:
            errors.append(f"frame {k}: counters IN/OUT/DROP/ERR {cnt}")
        if not ok_stats:
            errors.append(f"frame {k}: stats RTL {stats} != twin SUM/CNT {tw['stats']['SUM']}/{tw['stats']['CNT']}")
        if not ok_gains:
            errors.append(f"frame {k}: gains RTL {g}->{g_next} != twin {tw['gains']}->{tw['next']}")
        if bad_beats:
            errors.append(f"frame {k}: {bad_beats} output beats differ from the twin")
        if gb != g_next:
            errors.append(f"frame {k}: WB_GAIN readback {gb} != {g_next}")
        log.info("frame %2d %-10s cyc %6d stats %s/%s g %s -> %s  beats %s  status %s counters %s",
                 k, sc["illum"][k], dump["frame_cycles"][k], stats["SUM"], stats["CNT"], g, g_next,
                 "==twin" if not bad_beats else f"{bad_beats} BAD", "ok" if st_ok else "BAD",
                 "ok" if cn_ok else "BAD")
        g = g_next
        n_done = k + 1
    # no stray beats after the last frame
    await ClockCycles(dut.clk, 4 * W + 200)
    if len(stream.out) != n_done * n_px:
        errors.append(f"{len(stream.out)} output beats in total, expected {n_done * n_px}")
    cycles = await axil.read("CYCLES")
    os.makedirs(os.path.join(T.WORK, name), exist_ok=True)
    dump["n_frames"] = np.array(n_done)
    np.savez_compressed(os.path.join(T.WORK, name, "rtl_dump.npz"), **dump)
    summ = dict(scene=name, seed=seed, n_frames=n_done, cycles=int(cycles), wall_s=round(time.time() - t_wall, 1),
                stream=dict(tvalid_pct=stream.tvalid_pct, tready="bursty Markov, on-run mean 24, off-run mean 3",
                            tready_duty=round(stream.ready_cycles / max(1, stream.cycles), 3),
                            input_junk_above_raw_bits=True),
                axil_writes=axil.n_wr, axil_reads=axil.n_rd, errors=errors[:50], n_errors=len(errors),
                test_passed=not errors and n_done == nf)
    with open(os.path.join(T.WORK, name, "rtl_summary.json"), "w") as f:
        json.dump(summ, f, indent=1)
    log.info("%s: %d frames, %d sim cycles, %.1f s wall, %d errors", name, n_done, cycles, summ["wall_s"], len(errors))
    for e in errors[:20]:
        log.error(e)
    assert not errors, f"{len(errors)} errors"
