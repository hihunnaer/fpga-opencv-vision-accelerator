"""sd_in_stage vs golden.frames_from_stream: random legal frames mixed with injected protocol
errors; random TVALID gaps, random m_ready, frame-info FIFO back-pressure.
Compares the emitted pixel stream frame by frame (incl. zero-fill and sof/eol), dropped
flags, ERR/DROP/FRAME counters and the input stall counter."""
import random

import cocotb
from cocotb.triggers import ClockCycles, ReadOnly, RisingEdge

from tb_common import StreamDriver, StreamMonitor, report, start, u  # noqa: I001 (sets sys.path)
from streamdet import golden

# v2.3: INSTAGE_PXW = pixel word width (8: grey-scale tops, 16: F4_pcb {test, ref}); the DUT is built
# with the same PXW (run_periph.py config in_stage_pxw16). Pixels are random over the whole word.
PXW = int(__import__("os").environ.get("INSTAGE_PXW", "8"))
PXR = 1 << PXW


def legal_frame(rng, W, H):
    out = []
    for r in range(H):
        for c in range(W):
            out.append((rng.randrange(PXR), int(r == 0 and c == 0), int(c == W - 1)))
    return out


def make_stream(rng, W, H, n_segments):
    """Returns list of (pixel, sof, eol) beats and a list of scenario names used."""
    beats, used = [], []
    kinds = ["legal", "early_eol", "missing_eol", "mid_sof", "junk", "last_pix_missing_eol",
             "last_row_early_eol", "first_pix_eol", "junk_after_err", "legal"]
    for i in range(n_segments):
        k = kinds[i % len(kinds)] if i < len(kinds) else rng.choice(kinds)
        used.append(k)
        f = legal_frame(rng, W, H)
        if k == "legal":
            beats += f
        elif k == "early_eol":
            r, c = rng.randrange(H), rng.randrange(W - 1)
            i0 = r * W + c
            f[i0] = (f[i0][0], f[i0][1], 1)
            beats += f if rng.random() < 0.5 else f[: i0 + 1 + rng.randrange(3 * W)]
        elif k == "missing_eol":
            r = rng.randrange(H - 1)
            i0 = r * W + W - 1
            f[i0] = (f[i0][0], f[i0][1], 0)
            beats += f if rng.random() < 0.5 else f[: i0 + 1 + rng.randrange(W)]
        elif k == "mid_sof":
            beats += f[: rng.randrange(1, W * H)]       # truncated; next segment has SOF
        elif k == "junk":
            beats += [(rng.randrange(PXR), 0, rng.randrange(2)) for _ in range(rng.randrange(1, 6))]
        elif k == "last_pix_missing_eol":
            f[-1] = (f[-1][0], 0, 0)
            beats += f
        elif k == "last_row_early_eol":
            i0 = (H - 1) * W + rng.randrange(W - 1)
            f[i0] = (f[i0][0], f[i0][1], 1)
            beats += f[: i0 + 1]
        elif k == "first_pix_eol":
            f[0] = (f[0][0], 1, 1)
            beats += f
        elif k == "junk_after_err":
            # broken frame followed by junk (must not be counted), then a junk run after a
            # complete frame (counted once)
            f[5] = (f[5][0], 0, 1)
            beats += f[:6] + [(1, 0, 0)] * 4
            beats += legal_frame(rng, W, H) + [(2, 0, 0), (3, 0, 1), (4, 0, 0)]
    beats += legal_frame(rng, W, H)    # make sure the stream ends with a closed frame
    return beats, used


async def run_case(dut, W, H, seed, n_seg, p_valid, p_ready, fi_cap, fi_drain):
    rng = random.Random(seed)
    dut.cfg_w.value = W
    dut.cfg_h.value = H
    dut.fi_ready.value = 1
    await start(dut)
    beats, used = make_stream(rng, W, H, n_seg)
    exp_frames, exp_err = golden.frames_from_stream(beats, W, H, PXW)

    drv = StreamDriver(dut, dut.s_axis_tvalid, dut.s_axis_tready,
                       dict(d=dut.s_axis_tdata, sof=dut.s_axis_tuser, eol=dut.s_axis_tlast),
                       p_valid=p_valid, rng=random.Random(seed + 1))
    for p, sf, el in beats:
        drv.push(dict(d=p, sof=sf, eol=el))
    mon = StreamMonitor(dut, dut.m_valid, dut.m_ready,
                        dict(d=dut.m_data, sof=dut.m_sof, eol=dut.m_eol),
                        p_ready=p_ready, rng=random.Random(seed + 2))
    fi = []
    stalls = [0]

    async def fi_model():
        occ = 0
        frng = random.Random(seed + 3)
        while True:
            await RisingEdge(dut.clk)
            if occ > 0 and frng.random() < fi_drain:
                occ -= 1
            dut.fi_ready.value = int(occ < fi_cap)
            await ReadOnly()
            if dut.fi_valid.value == 1:
                if dut.fi_ready.value != 1:
                    fi.append("overflow")
                fi.append(bool(dut.fi_dropped.value))
                occ += 1
            if dut.s_axis_tvalid.value == 1 and dut.s_axis_tready.value == 0:
                stalls[0] += 1

    cocotb.start_soon(drv.run())
    cocotb.start_soon(mon.run())
    cocotb.start_soon(fi_model())
    n_pix = len(exp_frames) * W * H
    for _ in range(200 * len(beats) + 100000):
        await RisingEdge(dut.clk)
        if drv.idle() and len(mon.beats) >= n_pix and len(fi) >= len(exp_frames):
            break
    await ClockCycles(dut.clk, 50)
    await ReadOnly()

    mism = 0
    got = mon.beats
    if len(got) != n_pix:
        dut._log.error(f"pixel count {len(got)} != {n_pix}")
        mism += 1
    for fidx, (img, dropped) in enumerate(exp_frames):
        seg = got[fidx * W * H:(fidx + 1) * W * H]
        if len(seg) < W * H:
            break
        bad = 0
        for i, b in enumerate(seg):
            r, c = divmod(i, W)
            if b["d"] != int(img[r, c]) or b["sof"] != int(i == 0) or b["eol"] != int(c == W - 1):
                bad += 1
                if bad <= 3:
                    dut._log.error(f"frame {fidx} ({r},{c}): got {b} want d={img[r, c]}")
        mism += bad
    exp_dropped = [d for _, d in exp_frames]
    if fi != exp_dropped:
        dut._log.error(f"frame-info {fi} != {exp_dropped}")
        mism += 1
    n_drop = sum(exp_dropped)
    cnt = dict(frame=u(dut.frame_cnt), err=u(dut.err_cnt), drop=u(dut.drop_cnt), stall=u(dut.stall_cnt))
    want = dict(frame=len(exp_frames), err=exp_err, drop=n_drop, stall=stalls[0])
    if cnt != want:
        dut._log.error(f"counters {cnt} != {want}")
        mism += 1
    if mon.stability_errors:
        dut._log.error(f"{mon.stability_errors} AXI stability violations on m_*")
        mism += mon.stability_errors
    dut._log.info(f"W={W} H={H} beats={len(beats)} frames={len(exp_frames)} dropped={n_drop} "
                  f"err={exp_err} stalls={stalls[0]} scenarios={sorted(set(used))}")
    return mism


@cocotb.test()
async def in_stage_16x16(dut):
    m = await run_case(dut, 16, 16, seed=11, n_seg=30, p_valid=0.8, p_ready=0.7, fi_cap=8, fi_drain=0.05)
    report(dut, "sd_in_stage 16x16 random", m)


@cocotb.test()
async def in_stage_32x16(dut):
    m = await run_case(dut, 32, 16, seed=22, n_seg=26, p_valid=0.6, p_ready=0.9, fi_cap=8, fi_drain=0.05)
    report(dut, "sd_in_stage 32x16 random", m)


@cocotb.test()
async def in_stage_full_rate_fi_backpressure(dut):
    # full-rate input/output, frame-info FIFO of capacity 1 drained rarely -> last-pixel stalls
    m = await run_case(dut, 16, 16, seed=33, n_seg=20, p_valid=1.0, p_ready=1.0, fi_cap=1, fi_drain=0.003)
    report(dut, "sd_in_stage fi back-pressure", m)


@cocotb.test()
async def in_stage_tready_registered(dut):
    """Review round 1, finding 8: s_axis_tready must not depend combinationally on
    TVALID / TUSER / TLAST / TDATA. Between two clock edges all input combinations are applied
    (8 x TVALID,TUSER,TLAST + data) and TREADY must not change; the clocked behaviour in
    between is a legal random stream with protocol errors and output back-pressure."""
    from cocotb.triggers import FallingEdge, Timer
    rng = random.Random(77)
    W, H = 16, 16
    dut.cfg_w.value = W
    dut.cfg_h.value = H
    dut.fi_ready.value = 1
    dut.m_ready.value = 0
    dut.s_axis_tvalid.value = 0
    await start(dut)
    beats, _ = make_stream(rng, W, H, 12)
    i = 0
    bad = probes = 0
    for cyc in range(20000):
        await FallingEdge(dut.clk)
        dut.m_ready.value = int(rng.random() < 0.5)
        dut.fi_ready.value = int(rng.random() < 0.9)
        await Timer(100, "ps")        # clock period 10 ns: all probes stay inside the low phase
        ref = int(dut.s_axis_tready.value)
        for v in range(8):
            dut.s_axis_tvalid.value = v & 1
            dut.s_axis_tuser.value = (v >> 1) & 1
            dut.s_axis_tlast.value = (v >> 2) & 1
            dut.s_axis_tdata.value = rng.randrange(PXR)
            await Timer(200, "ps")
            probes += 1
            if int(dut.s_axis_tready.value) != ref:
                bad += 1
        # drive the real next beat for the coming edge
        if i < len(beats) and rng.random() < 0.8:
            p, sf, el = beats[i]
            dut.s_axis_tvalid.value = 1
            dut.s_axis_tdata.value = p
            dut.s_axis_tuser.value = sf
            dut.s_axis_tlast.value = el
        else:
            dut.s_axis_tvalid.value = 0
        await RisingEdge(dut.clk)
        await ReadOnly()
        if dut.s_axis_tvalid.value == 1 and dut.s_axis_tready.value == 1:
            i += 1
        if i >= len(beats):
            break
    dut._log.info(f"tready probes={probes}, combinational changes={bad}, beats accepted={i}")
    report(dut, "sd_in_stage tready registered", bad + (0 if i > 100 else 1))


@cocotb.test()
async def in_stage_reset_tvalid_held(dut):
    """Review round 2, N2: a source that is not reset keeps TVALID high through a mid-frame reset.
    TREADY must be 0 while rst_n = 0 and in the first clock after it (no beat is handshaken and
    lost); afterwards the held SOF beat starts a clean frame (pixel stream == golden)."""
    rng = random.Random(55)
    W, H = 16, 16
    dut.cfg_w.value = W
    dut.cfg_h.value = H
    dut.fi_ready.value = 1
    dut.m_ready.value = 1
    dut.s_axis_tvalid.value = 0
    await start(dut)
    f0, f1 = legal_frame(rng, W, H), legal_frame(rng, W, H)
    beats = f0[:100] + f1          # partial frame, reset, then a full frame
    out = []
    hs_rst = 0
    i = 0
    rst_at, rst_len = 100, 5
    rst_cnt = None                 # clocks since rst_n was asserted
    for cyc in range(2000):
        await RisingEdge(dut.clk)
        if i == rst_at and rst_cnt is None:
            dut.rst_n.value = 0
            rst_cnt = 0
        elif rst_cnt is not None and rst_cnt == rst_len:
            dut.rst_n.value = 1
        if i < len(beats):
            p, sf, el = beats[i]
            dut.s_axis_tvalid.value = 1
            dut.s_axis_tdata.value = p
            dut.s_axis_tuser.value = sf
            dut.s_axis_tlast.value = el
        else:
            dut.s_axis_tvalid.value = 0
        await ReadOnly()
        in_rst = rst_cnt is not None and rst_cnt <= rst_len      # rst_n = 0, or first clock after
        hs = dut.s_axis_tvalid.value == 1 and dut.s_axis_tready.value == 1
        if hs and in_rst:
            hs_rst += 1
        elif hs:
            i += 1
        if rst_cnt is not None and rst_cnt <= rst_len:
            rst_cnt += 1
        if dut.m_valid.value == 1 and dut.m_ready.value == 1 and dut.rst_n.value == 1 and rst_cnt is not None \
                and rst_cnt > rst_len:
            out.append((u(dut.m_data), int(dut.m_sof.value), int(dut.m_eol.value)))
        if len(out) == W * H:
            break
    exp = [(p, int(k == 0), int(k % W == W - 1)) for k, (p, _, _) in enumerate(f1)]
    m = hs_rst + (0 if out == exp else 1)
    if hs_rst:
        dut._log.error(f"{hs_rst} s_axis handshakes during reset / first clock after it")
    if out != exp:
        dut._log.error(f"stream after reset differs: {len(out)} pixels, first {out[:3]} exp {exp[:3]}")
    report(dut, "sd_in_stage reset with TVALID held", m)
