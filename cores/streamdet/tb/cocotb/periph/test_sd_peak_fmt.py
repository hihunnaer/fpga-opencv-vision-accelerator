"""sd_peak + sd_det_fmt vs golden.frame_beats: random int16 head grids incl. deliberate
ties/plateaus, equal scores across classes, all-below-threshold frames (footer only),
threshold extremes, grids 2x2, 2x3, 3x2, 16x16, 16x8, 8x16; random DROPPED flags,
random TREADY on m_axis; frame_id wrap-around (mod 1024).
v2.2: env PEAK_NCH (12 | 14 head channels) and PEAK_PKT (packet version 1 | 2) select the configuration
(run_periph.py: peak_fmt = 12/1, peak_fmt_v2 = 14/2, peak_fmt_v2c = 12/2); the offset channels get random
values around and far outside the clamp range -4..3, the size channels values around 511/512 and 1023/1024."""
import os
import random

import cocotb
import numpy as np
from cocotb.triggers import ClockCycles, RisingEdge

from tb_common import StreamDriver, StreamMonitor, clock, report, reset, u  # noqa: I001
from streamdet import golden

NCH = int(os.environ.get("PEAK_NCH", "12"))
PKT = int(os.environ.get("PEAK_PKT", "1"))
# v2.3 (variant benches, run_periph.py): PEAK_GRIDS = "HxW,HxW,..." replaces the default grid list (F4_320:
# MAX_WG = 40, non-power-of-two widths; F4_pcb: 32; nano: sd_nano_peak), PEAK_CPC = clock budget per cell
# (sd_nano_peak is serial: ~35 clocks per cell instead of ~7), PEAK_BIG = the "large" grid of the
# full-rate / back-pressure test.
GRIDS = ([tuple(int(v) for v in g.split("x")) for g in os.environ["PEAK_GRIDS"].split(",")]
         if os.environ.get("PEAK_GRIDS") else
         [(2, 2), (2, 3), (3, 2), (16, 16), (8, 16), (16, 8), (3, 16), (5, 7)])
CPC = int(os.environ.get("PEAK_CPC", "60"))
BIG = tuple(int(v) for v in os.environ.get("PEAK_BIG", "16x16").split("x"))
WH_MAX = 511 if PKT == 2 else 1023


def pack_head(cell):
    v = 0
    for i, x in enumerate(cell):
        v |= (int(x) & 0xFFFF) << (16 * i)
    return v


def make_head(rng, kind, hg, wg):
    h = np.zeros((NCH, hg, wg), np.int64)
    if kind == "random":
        h[:10] = rng.integers(-32768, 32768, size=(10, hg, wg))
    elif kind == "plateau":      # few distinct values -> many ties / plateaus
        h[:10] = rng.choice([-5, 0, 3, 7], size=(10, hg, wg))
    elif kind == "flat":         # every cell identical score -> only the raster-first survives
        h[:10] = 42
    elif kind == "classtie":     # equal scores across classes, peaks at random cells
        base = rng.integers(-100, 100, size=(hg, wg))
        for k in range(10):
            h[k] = base
        h[rng.integers(0, 10)] -= 1
    elif kind == "low":          # all far below a normal threshold
        h[:10] = rng.integers(-32768, -20000, size=(10, hg, wg))
    elif kind == "extreme":
        h[:10] = rng.choice([-32768, 32767, -32767, 32766], size=(10, hg, wg))
    h[10] = rng.integers(-3000, 3000, size=(hg, wg))
    h[11] = rng.choice([-1, 0, 1, 1023, 1024, 32767, -32768, 500, 510, 511, 512], size=(hg, wg))
    if kind == "whclamp":        # v2.3: every cell a detection candidate, w/h right at the clamp limits
        h[:10] = -32768
        h[0] = rng.permutation(hg * wg).reshape(hg, wg) * 2      # distinct scores -> local maxima exist
        crit = [WH_MAX - 1, WH_MAX, WH_MAX + 1, 1023, 1024, 512, 2047, 32767, -1, 0]
        h[10] = rng.choice(crit, size=(hg, wg))
        h[11] = rng.choice(crit, size=(hg, wg))
    if NCH > 12:
        for c in (12, 13):
            h[c] = np.where(rng.random((hg, wg)) < 0.8, rng.integers(-6, 6, size=(hg, wg)),
                            rng.choice([-32768, -32767, -5, 4, 255, 32767], size=(hg, wg)))
    return h


async def run_case(dut, hg, wg, thresh, kinds, seed, p_valid=0.7, p_ready=0.6, fid0=0):
    rng = np.random.default_rng(seed)
    dut.cfg_wg.value = wg
    dut.cfg_hg.value = hg
    dut.cfg_thresh.value = thresh & 0xFFFF
    dut.s_valid.value = 0
    dut.fi_s_valid.value = 0
    dut.m_axis_tready.value = 0
    await reset(dut)
    drv = StreamDriver(dut, dut.s_valid, dut.s_ready,
                       dict(d=dut.s_data, sof=dut.s_sof, eol=dut.s_eol),
                       p_valid=p_valid, rng=random.Random(seed))
    fid = StreamDriver(dut, dut.fi_s_valid, dut.fi_s_ready, dict(d=dut.fi_s_dropped),
                       p_valid=0.5, rng=random.Random(seed + 5))
    mon = StreamMonitor(dut, dut.m_axis_tvalid, dut.m_axis_tready,
                        dict(d=dut.m_axis_tdata, last=dut.m_axis_tlast),
                        p_ready=p_ready, rng=random.Random(seed + 1))
    exp = []
    pyr = random.Random(seed + 9)
    for f, kind in enumerate(kinds):
        head = make_head(rng, kind, hg, wg)
        dropped = pyr.random() < 0.3
        fid.push(dict(d=int(dropped)))
        for r in range(hg):
            for c in range(wg):
                drv.push(dict(d=pack_head(head[:, r, c]), sof=int(r == 0 and c == 0),
                              eol=int(c == wg - 1)))
        exp += [dict(d=d, last=l) for d, l in golden.frame_beats(f + fid0, head, thresh, dropped, PKT)]
    tasks = [cocotb.start_soon(t.run()) for t in (drv, fid, mon)]
    for _ in range(CPC * len(kinds) * (hg + 1) * (wg + 1) + 20 * len(exp) + 2000):
        await RisingEdge(dut.clk)
        if len(mon.beats) >= len(exp) and drv.idle():
            break
    await ClockCycles(dut.clk, 30)   # idle: counters are stable, no ReadOnly needed
    for t in tasks:
        t.cancel()
    mism = abs(len(mon.beats) - len(exp)) + mon.stability_errors
    for i, (g, e) in enumerate(zip(mon.beats, exp)):
        if g != e:
            mism += 1
            if mism < 6:
                dut._log.error(f"beat {i}: got {dec(g['d'])} last={g['last']} "
                               f"want {dec(e['d'])} last={e['last']}")
    n_det = sum(1 for e in exp if not e["last"])
    if (u(dut.det_cnt), u(dut.footer_cnt)) != (n_det, len(kinds)):
        mism += 1
        dut._log.error(f"counters det={u(dut.det_cnt)} footer={u(dut.footer_cnt)} want {n_det},{len(kinds)}")
    dut._log.info(f"grid {hg}x{wg} thresh={thresh} frames={len(kinds)} dets={n_det} beats={len(exp)} mism={mism}")
    return mism


def dec(v):
    try:
        return golden.decode_beat(int(v), PKT)
    except golden.PacketError as e:
        return f"<{e}>"


KINDS = ["random", "plateau", "flat", "classtie", "low", "extreme", "plateau", "random"]


@cocotb.test()
async def peak_grids(dut):
    clock(dut)
    total = 0
    seed = 1
    for hg, wg in GRIDS:
        for thresh in (0, -32768, 32767, -10, 5000):
            total += await run_case(dut, hg, wg, thresh, KINDS, seed)
            seed += 1
    report(dut, "sd_peak+sd_det_fmt grids/thresholds", total)


@cocotb.test()
async def peak_wh_clamp(dut):
    """v2.3: w/h logits at WH_MAX-1 / WH_MAX / WH_MAX+1 / 1023 / 1024 / ... in cells that are detections
    (the packet-v2 511 clamp of sd_nano_peak had no killing test before, reports/nano_mutation.md)."""
    clock(dut)
    total = 0
    for i, (hg, wg) in enumerate([(2, 2), (3, 4), BIG]):
        total += await run_case(dut, hg, wg, -32767, ["whclamp"] * 4, 500 + i)
    report(dut, f"sd_peak+sd_det_fmt w/h clamp at {WH_MAX}", total)


@cocotb.test()
async def peak_full_rate_and_stalls(dut):
    """valid always / ready always and ready very rare (FIFO fills, back-pressure)."""
    clock(dut)
    total = 0
    total += await run_case(dut, *BIG, -1, KINDS, 77, p_valid=1.0, p_ready=1.0)
    total += await run_case(dut, *BIG, -1, ["plateau"] * 4, 78, p_valid=1.0, p_ready=0.05)
    total += await run_case(dut, 2, 2, -32768, ["extreme"] * 20, 79, p_valid=1.0, p_ready=0.02)
    report(dut, "sd_peak+sd_det_fmt full rate / heavy back-pressure", total)


@cocotb.test()
async def peak_frame_id_wrap(dut):
    clock(dut)
    kinds = ["plateau", "random", "low", "flat"] * 258      # 1032 frames
    m = await run_case(dut, 2, 2, 0, kinds, 99, p_valid=1.0, p_ready=0.9)
    report(dut, "sd_peak+sd_det_fmt frame_id wrap", m)
