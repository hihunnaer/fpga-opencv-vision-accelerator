"""sd_overlay vs golden.overlay_frame (contract §4.6, docs/overlay.md).

The bench plays a *legal* peak/progress producer ("slow peak" holds of up to 3000 clocks between the
progress of a row and the records of the next row widen every progress-rule window): detection records of a frame are sent in raster
order with random gaps; after all records of grid row r were handed over, prog_rows may be raised
to r+1 after a random delay (or never: "eof-only" mode, the overlay then relies on the end-of-frame
record); prog_rows returns to 0 in the clock in which an end-of-frame record is handed over.
Pixels arrive with random gaps, m_vid TREADY is random (incl. long stall bursts). Every output
beat (TDATA, TUSER, TLAST) is compared with golden.overlay_tdata(golden.overlay_frame(img, dets)).

Cases: random detections incl. corners/edges, outlines exactly on / one pixel beyond each frame border, and huge / zero w,h (clamp to HMAX_HALF), heavily
overlapping boxes (adjacent cells, NMS deliberately violated), frames without detections, sizes
16x16, 128x64 (W x H), 64x128, 24x40, back-to-back frames.
"""
import os
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "periph"))

import cocotb
import numpy as np
from cocotb.triggers import ClockCycles, ReadOnly, RisingEdge

from tb_common import StreamDriver, StreamMonitor, clock, report, reset, u  # noqa: I001
from streamdet import golden

HMAX = int(os.environ.get("OVL_HMAX", "32"))
SEED = int(os.environ.get("OVL_SEED", "1"))
PACE = int(os.environ.get("OVL_PACE", "1"))   # 1: records follow the pixel stream like the real core


def rand_dets(rng, W, H, n, kind="random"):
    wg, hg = W // 8, H // 8
    cells = set()
    if kind == "corners":
        cells = {(0, 0), (0, wg - 1), (hg - 1, 0), (hg - 1, wg - 1)}
    while len(cells) < min(n, wg * hg):
        if kind == "overlap":        # clusters of adjacent cells -> overlapping outlines
            r0, c0 = int(rng.integers(0, hg)), int(rng.integers(0, wg))
            for dr in (0, 1):
                for dc in (0, 1, 2):
                    if r0 + dr < hg and c0 + dc < wg and len(cells) < n:
                        cells.add((r0 + dr, c0 + dc))
        else:
            cells.add((int(rng.integers(0, hg)), int(rng.integers(0, wg))))
    if kind == "exact":      # outline exactly on / one past every frame border (clip off-by-one)
        dets = []
        for (r, c) in sorted({(0, 0), (0, wg - 1), (hg - 1, 0), (hg - 1, wg - 1), (hg // 2, wg // 2)}):
            ox, oy = (int(v) for v in rng.integers(0, 8, size=2))  # v2.2 centre offset codes
            cx, cy = 8 * c + ox, 8 * r + oy
            dx = min(cx, W - 1 - cx) + int(rng.integers(0, 2))      # x0 = 0 / x1 = W-1, or one beyond
            dy = min(cy, H - 1 - cy) + int(rng.integers(0, 2))
            dets.append(dict(cell_y=r, cell_x=c, cls=int(rng.integers(0, 10)),
                             w=2 * min(dx, HMAX) + int(rng.integers(0, 2)), h=2 * min(dy, HMAX) + int(rng.integers(0, 2)),
                             dx=ox, dy=oy))
        return dets
    dets = []
    for (r, c) in sorted(cells):
        k = rng.integers(0, 10)
        if k == 0:
            w, h = 1023, 1023
        elif k == 1:
            w, h = 0, int(rng.integers(0, 4))
        elif k == 2:
            w, h = int(rng.integers(0, 4)), 0
        else:
            w, h = int(rng.integers(0, 2 * HMAX + 20)), int(rng.integers(0, 2 * HMAX + 20))
        # v2.2 centre offset codes 0..7 (centre 8c + dx); every 4th record the cell centre code 4
        ox, oy = (4, 4) if rng.random() < 0.25 else (int(v) for v in rng.integers(0, 8, size=2))
        dets.append(dict(cell_y=r, cell_x=c, cls=int(rng.integers(0, 10)), w=w, h=h, dx=ox, dy=oy))
    return dets


class Producer:
    """Records + prog_rows like sd_peak + sd_ovl_progress, with random timing."""

    def __init__(self, dut, frames, H, rng, p_valid=0.6, prog_mode="random", prog_delay=300, px=None, W=0):
        self.dut, self.frames, self.H, self.rng = dut, frames, H, rng
        self.px, self.W = px, W
        self.p_valid, self.prog_mode, self.prog_delay = p_valid, prog_mode, prog_delay
        self.done = False
        self.max_prog = 0
        dut.s_rec_valid.value = 0
        dut.prog_rows.value = 0

    async def run(self):
        dut, rng = self.dut, self.rng
        hg = self.H // 8
        cyc = 0
        sched = []                      # (due_cycle, value) for the current frame
        prog = 0
        base = 0
        for img, dets in self.frames:
            recs = [dict(eof=0, **d) for d in dets] + [dict(eof=1, cell_y=0, cell_x=0, cls=0, w=0, h=0)]
            i = 0
            last_row_sent = -1          # all records of rows <= this were handed over
            lag = int(rng.integers(2, 17))
            hold_until = 0   # pacing: grid row r is decided ~ input row 8r+lag
            npx = self.W * self.H
            while i < len(recs):
                await RisingEdge(dut.clk)
                cyc += 1
                # progress updates that became due
                while sched and sched[0][0] <= cyc:
                    v = sched.pop(0)[1]
                    if v > prog:
                        prog = v
                        dut.prog_rows.value = prog
                        self.max_prog = max(self.max_prog, prog)
                if cyc < hold_until:             # "slow peak": next row's records come late
                    dut.s_rec_valid.value = 0
                    continue
                if PACE and self.px is not None:
                    r = recs[i]
                    need = base + (npx if r["eof"] else min(npx, (8 * r["cell_y"] + 8 + lag) * self.W))
                    if self.px.sent < need:
                        dut.s_rec_valid.value = 0
                        # rows before the next record (all rows if it is the end-of-frame record) are
                        # complete once their pixels are in, whether or not they had detections
                        lim = (hg if r["eof"] else r["cell_y"]) - 1
                        if rng.random() < 0.05 and lim > last_row_sent:
                            done = min(lim, (self.px.sent - base) // self.W // 8 - 1)
                            if done > last_row_sent:
                                self._progress(cyc, last_row_sent, done, sched)
                                last_row_sent = done
                        continue
                if rng.random() < self.p_valid:
                    r = recs[i]
                    dut.s_rec_valid.value = 1
                    dut.s_rec_eof.value = r["eof"]
                    dut.s_rec_y.value = r["cell_y"]
                    dut.s_rec_x.value = r["cell_x"]
                    dut.s_rec_cls.value = r["cls"]
                    dut.s_rec_w.value = r["w"]
                    dut.s_rec_h.value = r["h"]
                    dut.s_rec_dx.value = r.get("dx", 4)
                    dut.s_rec_dy.value = r.get("dy", 4)
                    while True:
                        await ReadOnly()
                        hs = dut.s_rec_ready.value == 1
                        await RisingEdge(dut.clk)
                        cyc += 1
                        if hs:
                            break
                    dut.s_rec_valid.value = 0
                    if r["eof"]:
                        prog = 0                     # same clock as the overlay sees the EOF
                        dut.prog_rows.value = 0
                        sched = []
                        base += npx
                    else:
                        row_done = r["cell_y"] - 1   # next record is of row >= cell_y
                        nxt = recs[i + 1]
                        if nxt["eof"]:
                            row_done = hg - 1
                        elif nxt["cell_y"] > r["cell_y"]:
                            row_done = nxt["cell_y"] - 1
                            if rng.random() < 0.5:   # progress now, the next row's records much later
                                hold_until = cyc + int(rng.integers(0, 3000))
                        self._progress(cyc, last_row_sent, row_done, sched)
                        last_row_sent = max(last_row_sent, row_done)
                    i += 1
                else:
                    dut.s_rec_valid.value = 0
                    # rows without detections complete on their own
                    if i < len(recs) and not recs[i]["eof"]:
                        rd = recs[i]["cell_y"] - 1
                    else:
                        rd = hg - 1
                    if i < len(recs) and rng.random() < 0.05:
                        self._progress(cyc, last_row_sent, rd, sched)
                        last_row_sent = max(last_row_sent, rd)
        self.done = True

    def _progress(self, cyc, old, new, sched):
        if new <= old or self.prog_mode == "eof":
            return
        # any value <= new+1 is legal; sometimes report less than possible
        v = new + 1 if self.rng.random() < 0.8 else max(0, new)
        sched.append((cyc + int(self.rng.integers(0, self.prog_delay)), v))
        sched.sort()


async def run_case(dut, W, H, frames, seed, p_px=0.7, p_rec=0.6, p_ready=0.7, prog_mode="random",
                   stall_bursts=False):
    rng = np.random.default_rng(seed)
    dut.cfg_w.value = W
    dut.cfg_h.value = H
    dut.s_px_valid.value = 0
    dut.s_rec_valid.value = 0
    dut.m_vid_tready.value = 0
    await reset(dut)
    px = StreamDriver(dut, dut.s_px_valid, dut.s_px_ready, dict(d=dut.s_px_data, sof=dut.s_px_sof),
                      p_valid=p_px, rng=random.Random(seed + 11))
    mon = StreamMonitor(dut, dut.m_vid_tvalid, dut.m_vid_tready,
                        dict(d=dut.m_vid_tdata, user=dut.m_vid_tuser, last=dut.m_vid_tlast),
                        p_ready=p_ready, rng=random.Random(seed + 12))
    exp = []
    for img, dets in frames:
        for r in range(H):
            for c in range(W):
                px.push(dict(d=int(img[r, c]), sof=int(r == 0 and c == 0)))
        t = golden.overlay_tdata(golden.overlay_frame(img, dets, HMAX))
        for r in range(H):
            for c in range(W):
                exp.append(dict(d=int(t[r, c]), user=int(r == 0 and c == 0), last=int(c == W - 1)))
    prod = Producer(dut, frames, H, rng, p_valid=p_rec, prog_mode=prog_mode, px=px, W=W)
    tasks = [cocotb.start_soon(px.run()), cocotb.start_soon(mon.run()), cocotb.start_soon(prod.run())]
    if stall_bursts:
        async def burster():
            r = random.Random(seed + 13)
            while True:
                await ClockCycles(dut.clk, r.randint(200, 3000))
                mon.p_ready = 0.0
                await ClockCycles(dut.clk, r.randint(100, 4000))
                mon.p_ready = p_ready
        tasks.append(cocotb.start_soon(burster()))
    limit = 400 * len(exp) + 200000
    n = 0
    while len(mon.beats) < len(exp) and n < limit:
        await ClockCycles(dut.clk, 100)
        n += 100
    await ClockCycles(dut.clk, 300)
    await ReadOnly()
    busy = u(dut.busy)
    ring = u(dut.ring_level)
    await RisingEdge(dut.clk)
    for t in tasks:
        t.cancel()
    mism = 0
    for k, (g, e) in enumerate(zip(mon.beats, exp)):
        if g != e:
            mism += 1
            if mism <= 10:
                f, rem = divmod(k, W * H)
                dut._log.error(f"beat {k} (frame {f} y={rem // W} x={rem % W}): got {g} exp {e}")
    extra = len(mon.beats) - len(exp)
    if extra:
        dut._log.error(f"beat count {len(mon.beats)} != expected {len(exp)}")
    dut._log.info(f"{W}x{H}: {len(frames)} frames, {len(exp)} pixels, "
                  f"{sum(len(d) for _, d in frames)} dets, mismatches {mism}, stability errors "
                  f"{mon.stability_errors}, max prog {prod.max_prog}, busy at end {busy}, ring {ring}, "
                  f"{n} clocks")
    assert busy == 0 and ring == 0, "overlay not idle after the last frame"
    return mism + abs(extra) + mon.stability_errors, len(exp)


def make_frames(rng, W, H, specs):
    frames = []
    for kind, n in specs:
        img = rng.integers(0, 256, size=(H, W)).astype(np.uint8)
        dets = [] if n == 0 else rand_dets(rng, W, H, n, kind)
        frames.append((img, dets))
    return frames


@cocotb.test()
async def test_small_16x16(dut):
    clock(dut)
    rng = np.random.default_rng(SEED)
    frames = make_frames(rng, 16, 16, [("corners", 4), ("exact", 5), ("random", 2), ("random", 0), ("overlap", 4), ("exact", 5),
                                       ("random", 1), ("random", 3), ("random", 0), ("corners", 4)])
    m, n = await run_case(dut, 16, 16, frames, SEED)
    m2, n2 = await run_case(dut, 16, 16, frames, SEED + 1, p_px=1.0, p_rec=1.0, p_ready=1.0)
    m3, n3 = await run_case(dut, 16, 16, frames, SEED + 2, prog_mode="eof", p_ready=0.3)
    report(dut, "overlay_16x16", m + m2 + m3)


@cocotb.test()
async def test_128x64(dut):
    clock(dut)
    rng = np.random.default_rng(SEED + 100)
    frames = make_frames(rng, 128, 64, [("random", 12), ("overlap", 18), ("exact", 5), ("corners", 4), ("random", 0), ("exact", 5)])
    m, n = await run_case(dut, 128, 64, frames, SEED + 3, stall_bursts=True)
    m2, n2 = await run_case(dut, 128, 64, frames[:2], SEED + 4, p_px=1.0, p_rec=1.0, p_ready=1.0)
    report(dut, "overlay_128x64", m + m2)


@cocotb.test()
async def test_64x128_and_24x40(dut):
    clock(dut)
    rng = np.random.default_rng(SEED + 200)
    frames = make_frames(rng, 64, 128, [("random", 20), ("overlap", 12)])
    m, n = await run_case(dut, 64, 128, frames, SEED + 5, p_ready=0.5)
    frames = make_frames(rng, 24, 40, [("random", 5), ("corners", 4), ("exact", 5), ("overlap", 6), ("random", 0), ("random", 3)])
    m2, n2 = await run_case(dut, 24, 40, frames, SEED + 6, prog_mode="eof", stall_bursts=True)
    report(dut, "overlay_64x128_24x40", m + m2)
