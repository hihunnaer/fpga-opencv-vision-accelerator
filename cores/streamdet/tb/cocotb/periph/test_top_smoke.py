"""End-to-end smoke test of the generated streamdet_top vs golden.expected_output.

Env: SMOKE_GEN_DIR (e.g. rtl/generated/F16) -- params.json there names the model source.
Frames at 16x16 and 32x32 (CSR IMG_W/IMG_H programmed over AXI-Lite while idle), one
injected protocol error, random m_axis TREADY. Checks the full m_axis beat stream, every head
logit (mon_head_*), the CSR counters, and reports the max occupancy of every inter-layer FIFO
(for comparison with docs/fifo_sizing.md)."""
import json
import os
import random

import cocotb
from cocotb.triggers import ClockCycles, ReadOnly, RisingEdge

from tb_common import ROOT, StreamDriver, StreamMonitor, clock, report, reset, u  # noqa: I001
from streamdet import golden
from test_sd_axil_csr import AxiLite

# v2.3 (variant tops): SMOKE_PXW = s_axis pixel width (16 for F4_pcb: {test, ref}, golden pxbits = 16);
# SMOKE_SIZES = "WxH:frames,..." replaces the nominal 16x16 / 32x32 runs (e.g. 320x16 for F4_320).
PXW = int(os.environ.get("SMOKE_PXW", "8"))
SIZES = [(int(s.split(":")[0].split("x")[0]), int(s.split(":")[0].split("x")[1]), int(s.split(":")[1]))
         for s in os.environ["SMOKE_SIZES"].split(",")] if os.environ.get("SMOKE_SIZES") else None


def load_model(gen_dir):
    p = json.loads((ROOT / gen_dir / "params.json").read_text())
    src = p["source"]
    if src.startswith("golden.random_model("):
        return golden.random_model(int(src[len("golden.random_model("):-1])), p
    return golden.load_model(str(ROOT / src)), p


def frame_beats(rng, W, H, err=None):
    img = rng.integers(0, 1 << PXW, size=(H, W))
    beats = []
    for r in range(H):
        for c in range(W):
            beats.append((int(img[r, c]), int(r == 0 and c == 0), int(c == W - 1)))
    if err == "early_eol":
        i = (H // 2) * W + 3
        beats[i] = (beats[i][0], 0, 1)
    return beats


async def run_size(dut, model, W, H, thresh, seed, n_frames, F, err_frame=None):
    rng = __import__("numpy").random.default_rng(seed)
    dut.s_axis_tvalid.value = 0
    dut.m_axis_tready.value = 0
    await reset(dut)
    bus = AxiLite(dut, random.Random(seed))
    await bus.write(0x08, W)
    await bus.write(0x0C, H)
    await bus.write(0x10, thresh & 0xFFFF)
    beats = []
    for f in range(n_frames):
        beats += frame_beats(rng, W, H, err="early_eol" if f == err_frame else None)
    exp, heads, n_err = golden.expected_output(beats, model, W, H, thresh, PXW)
    drv = StreamDriver(dut, dut.s_axis_tvalid, dut.s_axis_tready,
                       dict(d=dut.s_axis_tdata, sof=dut.s_axis_tuser, eol=dut.s_axis_tlast),
                       p_valid=1.0, rng=random.Random(seed + 1))
    for p, sf, el in beats:
        drv.push(dict(d=p, sof=sf, eol=el))
    mon = StreamMonitor(dut, dut.m_axis_tvalid, dut.m_axis_tready,
                        dict(d=dut.m_axis_tdata, last=dut.m_axis_tlast), p_ready=0.7,
                        rng=random.Random(seed + 2))
    head_cells = []
    lv = {k: 0 for k in ("lvl_l1_l2", "lvl_l2_l3", "lvl_l3_l4", "lvl_l4_l5", "u_fi.level")}
    dmax = {k: 0 for k in ("u_l2", "u_l3", "u_l4")}

    def get(path):
        h = dut
        for part in path.split("."):
            h = getattr(h, part)
        return h

    trace = []
    want_trace = os.environ.get("SMOKE_TRACE")
    cyc = [0]

    async def watch():
        while True:
            await RisingEdge(dut.clk)
            await ReadOnly()
            cyc[0] += 1
            if want_trace:
                ev = []
                for nm in ("q1", "c2", "c1", "px"):
                    if getattr(dut, nm + "_valid").value == 1 and getattr(dut, nm + "_ready").value == 1:
                        ev.append(nm)
                if ev:
                    trace.append((cyc[0], ev, u(dut.u_l2.dcnt), u(dut.lvl_l1_l2)))
            if dut.mon_head_valid.value == 1:
                head_cells.append(dut.mon_head_data.value.to_unsigned())
            for k in lv:
                try:                     # the nano top has no inter-layer FIFOs (docs/nano.md)
                    lv[k] = max(lv[k], u(get(k)))
                except AttributeError:
                    pass
            for k in dmax:
                try:
                    dmax[k] = max(dmax[k], u(get(k + ".dcnt")))
                except AttributeError:
                    pass

    # source paces at one pixel per F clocks (contract: F = clocks per input pixel)
    async def pacer():
        while True:
            drv.p_valid = 1.0
            await RisingEdge(dut.clk)
            drv.p_valid = 0.0
            await ClockCycles(dut.clk, F - 1)

    tasks = [cocotb.start_soon(t) for t in (drv.run(), mon.run(), watch(), pacer())]
    budget = (len(beats) * F) * 3 + 200000
    for _ in range(budget // 100):
        await ClockCycles(dut.clk, 100)
        if len(mon.beats) >= len(exp) and drv.idle():
            break
    await ClockCycles(dut.clk, 200)
    for t in tasks:
        t.cancel()
    if want_trace:
        (ROOT / "build" / f"trace_F{F}_{W}x{H}.json").write_text(json.dumps(trace))
    mism = abs(len(mon.beats) - len(exp)) + mon.stability_errors
    for i, (g, (d, l)) in enumerate(zip(mon.beats, exp)):
        if g["d"] != d or g["last"] != l:
            mism += 1
            if mism < 6:
                dut._log.error(f"beat {i}: got {golden.decode_beat(g['d'])} want {golden.decode_beat(d)}")
    # head logits, bit-exact
    exp_cells = []
    for hd in heads:
        _, hg, wg = hd.shape
        for r in range(hg):
            for c in range(wg):
                v = 0
                for ch in range(hd.shape[0]):   # 12 or 14 head channels (v2.2)
                    v |= (int(hd[ch, r, c]) & 0xFFFF) << (16 * ch)
                exp_cells.append(v)
    head_mism = sum(1 for a, b in zip(head_cells, exp_cells) if a != b) + abs(len(head_cells) - len(exp_cells))
    cnt = {n: await bus.read(a) for n, a in (("frame", 0x18), ("det", 0x1C), ("err", 0x20),
                                               ("drop", 0x24), ("footer", 0x34))}
    want = dict(frame=n_frames, det=sum(1 for _, l in exp if not l), err=n_err,
                drop=sum(1 for d, l in exp if l and (d >> 32) & 1), footer=n_frames)
    if cnt != want:
        mism += 1
        dut._log.error(f"CSR counters {cnt} != {want}")
    dut._log.info(f"F={F} {W}x{H} err_frame={err_frame} frames={n_frames} beats={len(exp)} dets={want['det']} "
                  f"beat_mism={mism} head_mism={head_mism}")
    in_stall = await bus.read(0x30)
    dut._log.info(f"FIFO max levels: {lv}  conv line-buffer max D: {dmax}  IN_STALL_CNT={in_stall}")
    return mism + head_mism


@cocotb.test()
async def top_smoke(dut):
    gen_dir = os.environ["SMOKE_GEN_DIR"]
    model, params = load_model(gen_dir)
    F = params["F"]
    clock(dut)
    for n in ("awvalid", "wvalid", "bready", "arvalid", "rready"):
        getattr(dut, f"s_axil_{n}").value = 0
    total = 0
    if os.environ.get("SMOKE_ONLY_32"):
        total += await run_size(dut, model, 32, 32, 0, 2, 2, F)
        report(dut, f"streamdet_top smoke ({gen_dir}) 32x32 only", total)
        return
    # nominal pacing, no protocol error: FIFO levels must match docs/fifo_sizing.md
    if SIZES:
        for i, (W, H, n) in enumerate(SIZES):
            total += await run_size(dut, model, W, H, 0, 10 + i, n, F)
    else:
        total += await run_size(dut, model, 16, 16, 0, 3, 3, F)
        total += await run_size(dut, model, 32, 32, 0, 2, 2, F)
    # injected early EOL in frame 1 (zero-fill runs at 1 px/clk -> legal back-pressure)
    total += await run_size(dut, model, 16, 16, 0, 1, 3, F, err_frame=1)
    # v2.3: identity registers of the generated top against its params.json (the variant mutation run found
    # that a wrong FOLD_CFG in the F4_pcb top went unnoticed: no bench read 0x2C on a generated top)
    bus = AxiLite(dut, random.Random(5))
    want = {0x04: (params.get("pkt", 1) << 16), 0x28: F, 0x2C: int(params["fold_cfg"], 16)}
    for a, v in want.items():
        got = await bus.read(a)
        if got != v:
            total += 1
            dut._log.error(f"CSR {a:#04x} = {got:#x}, params.json says {v:#x}")
    report(dut, f"streamdet_top smoke ({gen_dir})", total)
