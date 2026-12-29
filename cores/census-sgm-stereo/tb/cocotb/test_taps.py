"""cocotb unit-tap tests for sgm_top (D=16, PATHS=4, AW=10) on Icarus Verilog.

The DUT is driven only through its AXI4-Stream and AXI4-Lite ports. Every clock
cycle the monitor looks at the design on the *falling* edge: the TB only changes
inputs right after a rising edge, so the values seen at the falling edge are
exactly the ones the next rising edge samples. When the global clock enable
`ce` is 1 at that point, each pipeline-stage register is about to be consumed
by the next stage, so it is recorded exactly once together with the sideband
(live, x, y) of its own stage. Recorded values are then compared, per frame and
per pixel, with the golden intermediates of golden/sgm_ref.py.

Frame bucketing per tap: frames never overlap inside the pipeline (the frame
guard flushes until the frame's last output is pushed), and every tap sees its
samples in raster order, so a tap starts a new frame bucket when it sees the
valid pixel (0, 0). Pixels with y < 0 or y >= H (census/median warm-up and
flush rows) are not compared. Each in-frame pixel must be seen exactly once
per tap; duplicates and missing pixels count as mismatches.

Per-test results are written to build/cocotb/results/<test>.json and gathered
by tb/cocotb/run.py into reports/cocotb.json.
"""
import json
import os
import random
import sys
import time

import numpy as np

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)
from golden.sgm_ref import PATH_NAMES, median3, sgm  # noqa: E402
from scripts.datagen import random_small_frame  # noqa: E402

D = 16
DB = 4
RESULTS_DIR = os.environ.get("TAP_RESULTS_DIR", os.path.join(ROOT, "build", "cocotb", "results"))

REG = dict(VERSION=0x00, CTRL=0x04, STATUS=0x08, WIDTH=0x0C, HEIGHT=0x10, P1=0x14, P2=0x18,
           D=0x1C, MEDIAN_EN=0x20, INVALIDATE_LEFT=0x24, FRAMES=0x28)

# tap name -> (value width per lane, lanes)
TAPS = {
    "census_l": (24, 1), "census_r": (24, 1),
    "cost": (5, D),
    "L_H": (6, D), "L_TL": (6, D), "L_T": (6, D), "L_TR": (6, D),
    "S": (8, D),
    "wta": (DB, 1),
    "median_med": (DB, 1), "median_ctr": (DB, 1),
    "out": (8, 1),
}


# --------------------------------------------------------------------------- frames
class Frame:
    def __init__(self, name, left, right, p1, p2, median, inv):
        self.name, self.left, self.right = name, left, right
        self.p1, self.p2, self.median, self.inv = p1, p2, median, inv
        self.H, self.W = left.shape
        self.g = sgm(left, right, D=D, P1=p1, P2=p2, paths=4, median=median,
                     invalidate_left=inv, return_all=True)
        self.g["med3"] = median3(self.g["raw"].astype(np.int64))

    def pixels(self):
        out = []
        for y in range(self.H):
            for x in range(self.W):
                data = (int(self.right[y, x]) << 8) | int(self.left[y, x])
                out.append((data, int(x == 0 and y == 0), int(x == self.W - 1)))
        return out

    def desc(self):
        return dict(name=self.name, H=self.H, W=self.W, P1=self.p1, P2=self.p2,
                    median=int(self.median), invalidate_left=int(self.inv))


def textured(h, w, seed, p1, p2, median, inv):
    l8, r8 = random_small_frame(h, w, seed)
    return Frame(f"rand{h}x{w}_s{seed}", l8, r8, p1, p2, median, inv)


def periodic_tie_frame(h, w, shift, p1, p2, median=False, inv=False):
    """Column pattern with period 5 (+ row offsets): cost minima at d = shift + 5k tie."""
    p = np.array([10, 60, 30, 90, 50])
    q = np.array([0, 40, 15])
    big = (p[np.arange(w + shift) % 5][None, :] + q[np.arange(h) % 3][:, None]).astype(np.uint8)
    left = big[:, :w].copy()
    right = big[:, shift:w + shift].copy()
    return Frame(f"periodic{h}x{w}_shift{shift}", left, right, p1, p2, median, inv)


def flat_frame(h, w, val, p1, p2, median=False, inv=False):
    img = np.full((h, w), val, np.uint8)
    return Frame(f"flat{h}x{w}_{val}", img, img.copy(), p1, p2, median, inv)


# --------------------------------------------------------------------------- AXI4-Lite
async def axil_write(dut, addr, data):
    dut.s_axil_awaddr.value = addr
    dut.s_axil_wdata.value = data
    dut.s_axil_wstrb.value = 0xF
    dut.s_axil_awvalid.value = 1
    dut.s_axil_wvalid.value = 1
    dut.s_axil_bready.value = 1
    while True:
        await FallingEdge(dut.clk)
        hs = int(dut.s_axil_awready.value) and int(dut.s_axil_wready.value)
        await RisingEdge(dut.clk)
        if hs:
            break
    dut.s_axil_awvalid.value = 0
    dut.s_axil_wvalid.value = 0
    while True:
        await FallingEdge(dut.clk)
        b = int(dut.s_axil_bvalid.value)
        resp = int(dut.s_axil_bresp.value)
        await RisingEdge(dut.clk)
        if b:
            break
    dut.s_axil_bready.value = 0
    assert resp == 0, f"BRESP={resp} for write 0x{addr:02x}"


async def axil_read(dut, addr):
    dut.s_axil_araddr.value = addr
    dut.s_axil_arvalid.value = 1
    dut.s_axil_rready.value = 1
    while True:
        await FallingEdge(dut.clk)
        hs = int(dut.s_axil_arready.value)
        await RisingEdge(dut.clk)
        if hs:
            break
    dut.s_axil_arvalid.value = 0
    while True:
        await FallingEdge(dut.clk)
        rv = int(dut.s_axil_rvalid.value)
        data = dut.s_axil_rdata.value.to_unsigned() if rv else None
        await RisingEdge(dut.clk)
        if rv:
            break
    dut.s_axil_rready.value = 0
    return data


async def configure(dut, f):
    for reg, val in (("WIDTH", f.W), ("HEIGHT", f.H), ("P1", f.p1), ("P2", f.p2),
                     ("MEDIAN_EN", int(f.median)), ("INVALIDATE_LEFT", int(f.inv))):
        await axil_write(dut, REG[reg], val)
    for reg, val in (("WIDTH", f.W), ("HEIGHT", f.H), ("P1", f.p1), ("P2", f.p2)):
        got = await axil_read(dut, REG[reg])
        assert got == val, f"{reg} readback {got} != {val}"


# --------------------------------------------------------------------------- harness
class TapRecorder:
    """Collects per-tap, per-frame {(x, y): raw int value} buckets."""

    def __init__(self):
        self.buckets = {t: [] for t in TAPS}
        self.dups = {t: 0 for t in TAPS}
        self.extra = {t: [] for t in TAPS}     # free-form problems (e.g. vb wrong)

    def add(self, tap, x, y, val):
        b = self.buckets[tap]
        if x == 0 and y == 0:
            b.append({})
        if not b:
            self.extra[tap].append(f"sample ({x},{y}) before any frame start")
            return
        if (x, y) in b[-1]:
            self.dups[tap] += 1
        b[-1][(x, y)] = val


def _h(dut, path):
    obj = dut
    for p in path.split("."):
        obj = getattr(obj, p)
    return obj


class Harness:
    def __init__(self, dut, valid_pct=100, ready_pct=100, seed=0):
        self.dut = dut
        self.rng = random.Random(seed)
        self.valid_pct, self.ready_pct = valid_pct, ready_pct
        self.queue = []          # pixels to send (data, tuser, tlast)
        self.sent = 0
        self.outputs = []        # (data, tuser, tlast)
        self.rec = TapRecorder()
        self.cycles = 0
        self.ce_ticks = 0
        self.stall_ticks = 0     # cycles with ce=0 while busy
        h = lambda p: _h(dut, p)  # noqa: E731
        self.sig = dict(
            ce=h("ce"), busy=h("busy"),
            cl_live=h("c5.u_cl.live_out"), cl_x=h("c5.u_cl.x_out"), cl_y=h("c5.u_cl.y_out"), cl_code=h("c5.u_cl.code"),
            cr_live=h("c5.u_cr.live_out"), cr_x=h("c5.u_cr.x_out"), cr_y=h("c5.u_cr.y_out"), cr_code=h("c5.u_cr.code"),
            lb=h("u_core.lb"), vb=h("u_core.vb"), xb=h("u_core.xb"), yb=h("u_core.yb"), cost=h("u_core.cost"),
            lc=h("u_core.lc"), xc=h("u_core.xc"), yc=h("u_core.yc"),
            l_h=h("u_core.l_h"), l_tl=h("u_core.l_tl"), l_t=h("u_core.l_t"), l_tr=h("u_core.l_tr"),
            ld=h("u_core.ld"), xd=h("u_core.xd"), yd=h("u_core.yd"), S=h("u_core.S"),
            le=h("u_core.live_e"), xe=h("u_core.x_e"), ye=h("u_core.y_e"), disp=h("u_core.disp"),
            lm=h("u_med.live_out"), xm=h("u_med.x_out"), ym=h("u_med.y_out"),
            med=h("u_med.med"), ctr=h("u_med.ctr"),
        )
        self.frames_H = []       # H of each frame in send order (for in-frame tests)

    def init_inputs(self):
        d = self.dut
        d.s_axis_tdata.value = 0
        d.s_axis_tvalid.value = 0
        d.s_axis_tuser.value = 0
        d.s_axis_tlast.value = 0
        d.m_axis_tready.value = 0
        for s in ("awaddr", "awvalid", "wdata", "wstrb", "wvalid", "bready", "araddr", "arvalid", "rready"):
            getattr(d, "s_axil_" + s).value = 0

    def _in_frame(self, tap, y):
        """y in [0, H) of the frame this tap is currently in (bucket index)."""
        if y < 0:
            return False
        k = len(self.rec.buckets[tap]) - 1
        if k < 0:
            return y == 0          # first sample of the first frame is (0,0)
        H = self.frames_H[k] if k < len(self.frames_H) else 1 << 20
        if y < H:
            return True
        return False

    def _tap(self, tap, live, xs, ys, val):
        if not int(live.value):
            return
        y = ys.value.to_signed()
        x = xs.value.to_unsigned()
        # a new frame starts at (0, 0): evaluate validity against the new bucket's H
        if not (x == 0 and y == 0) and not self._in_frame(tap, y):
            return
        self.rec.add(tap, x, y, val.value.to_unsigned() if not isinstance(val, int) else val)

    def sample(self):
        s = self.sig
        self._tap("census_l", s["cl_live"], s["cl_x"], s["cl_y"], s["cl_code"])
        self._tap("census_r", s["cr_live"], s["cr_x"], s["cr_y"], s["cr_code"])
        if int(s["lb"].value):
            y = s["yb"].value.to_signed()
            x = s["xb"].value.to_unsigned()
            inside = (x == 0 and y == 0) or self._in_frame("cost", y)
            vb = int(s["vb"].value)
            if inside != bool(vb):
                self.rec.extra["cost"].append(f"vb={vb} at ({x},{y})")
            if inside:
                self.rec.add("cost", x, y, s["cost"].value.to_unsigned())
        if int(s["lc"].value):
            y = s["yc"].value.to_signed()
            x = s["xc"].value.to_unsigned()
            for tap, sig in (("L_H", "l_h"), ("L_TL", "l_tl"), ("L_T", "l_t"), ("L_TR", "l_tr")):
                if (x == 0 and y == 0) or self._in_frame(tap, y):
                    self.rec.add(tap, x, y, s[sig].value.to_unsigned())
        self._tap("S", s["ld"], s["xd"], s["yd"], s["S"])
        self._tap("wta", s["le"], s["xe"], s["ye"], s["disp"])
        if int(s["lm"].value):
            y = s["ym"].value.to_signed()
            x = s["xm"].value.to_unsigned()
            for tap, sig in (("median_med", "med"), ("median_ctr", "ctr")):
                if (x == 0 and y == 0) or self._in_frame(tap, y):
                    self.rec.add(tap, x, y, s[sig].value.to_unsigned())

    async def run(self, frames, expect_outputs, max_cycles):
        """Main loop: drives s_axis / m_axis_tready, samples taps; ends when all outputs are in."""
        d = self.dut
        tvalid = 0
        while True:
            await FallingEdge(d.clk)
            self.cycles += 1
            ce = int(d.ce.value)
            if ce:
                self.ce_ticks += 1
                self.sample()
            elif int(d.busy.value):
                self.stall_ticks += 1
            fire = tvalid and int(d.s_axis_tready.value)
            if int(d.m_axis_tvalid.value) and int(d.m_axis_tready.value):
                self.outputs.append((d.m_axis_tdata.value.to_unsigned(), int(d.m_axis_tuser.value),
                                     int(d.m_axis_tlast.value)))
            done = len(self.outputs) >= expect_outputs and not int(d.busy.value) and self.sent >= len(self.queue)
            await RisingEdge(d.clk)
            if done:
                break
            assert self.cycles < max_cycles, f"timeout after {self.cycles} cycles, {len(self.outputs)} outputs"
            if fire:
                self.sent += 1
                tvalid = 0
            if not tvalid and self.sent < len(self.queue) and self.rng.randrange(100) < self.valid_pct:
                data, tu, tl = self.queue[self.sent]
                d.s_axis_tdata.value = data
                d.s_axis_tuser.value = tu
                d.s_axis_tlast.value = tl
                tvalid = 1
            elif not tvalid:
                d.s_axis_tdata.value = self.rng.randrange(1 << 16)   # garbage while invalid
                d.s_axis_tuser.value = self.rng.randrange(2)
                d.s_axis_tlast.value = self.rng.randrange(2)
            d.s_axis_tvalid.value = tvalid
            d.m_axis_tready.value = int(self.rng.randrange(100) < self.ready_pct)
        d.s_axis_tvalid.value = 0
        d.m_axis_tready.value = 0

    async def feeder(self, frames):
        """Writes each frame's registers once the previous frame's SOF has been accepted
        (config is latched at SOF), then appends its pixels to the stream queue."""
        prev_start = None
        for f in frames:
            if prev_start is not None:
                while self.sent <= prev_start:
                    await RisingEdge(self.dut.clk)
            await configure(self.dut, f)
            prev_start = len(self.queue)
            self.frames_H.append(f.H)
            self.queue.extend(f.pixels())


async def reset(dut):
    Clock(dut.clk, 10, unit="ns").start()
    dut.rst.value = 1
    await ClockCycles(dut.clk, 5)
    await RisingEdge(dut.clk)
    dut.rst.value = 0
    await ClockCycles(dut.clk, 2)


# --------------------------------------------------------------------------- comparison
def _lanes(v, width, n):
    m = (1 << width) - 1
    return np.array([(v >> (i * width)) & m for i in range(n)], dtype=np.int64)


def expected(f, tap, x, y):
    g = f.g
    if tap == "census_l":
        return int(g["cl"][y, x])
    if tap == "census_r":
        return int(g["cr"][y, x])
    if tap == "cost":
        return g["C"][y, x]
    if tap.startswith("L_"):
        return g["L"][tap[2:]][y, x]
    if tap == "S":
        return g["S"][y, x]
    if tap == "wta" or tap == "median_ctr":
        return int(g["raw"][y, x])
    if tap == "median_med":
        return int(g["med3"][y, x])
    raise KeyError(tap)


def compare(h, frames):
    report = {}
    for tap, (width, n) in TAPS.items():
        r = dict(compared_pixels=0, compared_values=0, mismatches=0, missing=0, duplicates=h.rec.dups[tap],
                 frames_seen=0, first_mismatches=[], problems=list(h.rec.extra[tap][:5]))
        report[tap] = r
        if tap == "out":
            continue
        buckets = h.rec.buckets[tap]
        r["frames_seen"] = len(buckets)
        r["mismatches"] += len(h.rec.extra[tap]) + h.rec.dups[tap]
        if len(buckets) != len(frames):
            r["mismatches"] += 1
            r["problems"].append(f"{len(buckets)} frame buckets, expected {len(frames)}")
        for k, f in enumerate(frames[:len(buckets)]):
            got = buckets[k]
            for y in range(f.H):
                for x in range(f.W):
                    if (x, y) not in got:
                        r["missing"] += 1
                        r["mismatches"] += 1
                        continue
                    v = got[(x, y)]
                    exp = expected(f, tap, x, y)
                    if n > 1:
                        gv = _lanes(v, width, n)
                        bad = int((gv != exp).sum())
                        r["compared_values"] += n
                    else:
                        bad = int(v != exp)
                        r["compared_values"] += 1
                    r["compared_pixels"] += 1
                    if bad:
                        r["mismatches"] += 1
                        if len(r["first_mismatches"]) < 5:
                            r["first_mismatches"].append(
                                dict(frame=k, x=x, y=y, got=(gv.tolist() if n > 1 else v),
                                     exp=(exp.tolist() if n > 1 else exp)))
            extra = [p for p in got if not (0 <= p[0] < f.W and 0 <= p[1] < f.H)]
            if extra:
                r["mismatches"] += len(extra)
                r["problems"].append(f"frame {k}: out-of-frame keys {extra[:4]}")

    # final m_axis output: order, framing and value
    r = report["out"]
    exp_stream = []
    for k, f in enumerate(frames):
        for y in range(f.H):
            for x in range(f.W):
                exp_stream.append((k, x, y, int(f.g["disp"][y, x]), int(x == 0 and y == 0), int(x == f.W - 1)))
    r["frames_seen"] = sum(1 for o in h.outputs if o[1])
    if len(h.outputs) != len(exp_stream):
        r["mismatches"] += 1
        r["problems"].append(f"{len(h.outputs)} outputs, expected {len(exp_stream)}")
    for (k, x, y, ev, eu, el), (gv, gu, gl) in zip(exp_stream, h.outputs):
        r["compared_pixels"] += 1
        r["compared_values"] += 1
        if (gv, gu, gl) != (ev, eu, el):
            r["mismatches"] += 1
            if len(r["first_mismatches"]) < 5:
                r["first_mismatches"].append(dict(frame=k, x=x, y=y, got=[gv, gu, gl], exp=[ev, eu, el]))
    return report


def tie_stats(h, frames):
    """WTA ties observed at the taps: pixels whose *tapped* S has >1 minimum, and the
    tapped WTA index must be the lowest minimising d (already implied by the wta tap
    matching numpy.argmin, checked here directly against the tapped S as well)."""
    st = dict(ties=0, ties_lowest_nonzero=0, tie_rule_violations=0, tie_examples=[])
    sb, wb = h.rec.buckets["S"], h.rec.buckets["wta"]
    for k, f in enumerate(frames[:min(len(sb), len(wb))]):
        for key, w in wb[k].items():
            if key not in sb[k]:
                continue
            s = _lanes(sb[k][key], 8, D)
            mins = np.flatnonzero(s == s.min())
            if len(mins) > 1:
                st["ties"] += 1
                st["ties_lowest_nonzero"] += int(mins[0] != 0)
                if w != int(mins[0]):
                    st["tie_rule_violations"] += 1
                if len(st["tie_examples"]) < 3 and mins[0] != 0:
                    st["tie_examples"].append(dict(frame=k, x=key[0], y=key[1], argmins=mins.tolist(), wta=w))
    return st


async def run_case(dut, name, frames, valid_pct=100, ready_pct=100, seed=1, min_ties=0, max_cycles=200_000):
    t0 = time.time()
    h = Harness(dut, valid_pct, ready_pct, seed)
    h.init_inputs()            # drive every input before reset is released (no X into STATUS)
    await reset(dut)
    ver = await axil_read(dut, REG["VERSION"])
    dreg = await axil_read(dut, REG["D"])
    assert ver == 0x53474D01, f"VERSION 0x{ver:08x}"
    assert dreg == D, f"D register {dreg}"
    total = sum(f.H * f.W for f in frames)
    feeder = cocotb.start_soon(h.feeder(frames))
    await h.run(frames, total, max_cycles)
    await feeder
    nframes = await axil_read(dut, REG["FRAMES"])
    status = await axil_read(dut, REG["STATUS"])

    taps = compare(h, frames)
    ties = tie_stats(h, frames)
    res = dict(test=name, frames=[f.desc() for f in frames], valid_pct=valid_pct, ready_pct=ready_pct,
               cycles=h.cycles, ce_ticks=h.ce_ticks, stall_ticks=h.stall_ticks,
               frames_reg=nframes, status_reg=status, wall_s=round(time.time() - t0, 2),
               golden_ties=int(sum(f.g["ties"] for f in frames)), wta_ties=ties, taps=taps)
    os.makedirs(RESULTS_DIR, exist_ok=True)
    with open(os.path.join(RESULTS_DIR, f"{name}.json"), "w") as fh:
        json.dump(res, fh, indent=1, default=int)

    lines = [f"{name}: {len(frames)} frames, {h.cycles} cycles ({h.ce_ticks} ce ticks, {h.stall_ticks} stalls)"]
    for tap, r in taps.items():
        lines.append(f"  {tap:11s} pixels={r['compared_pixels']:5d} values={r['compared_values']:6d} "
                     f"mismatches={r['mismatches']}" + (f" {r['first_mismatches'][:2]} {r['problems'][:2]}"
                                                         if r["mismatches"] else ""))
    lines.append(f"  WTA ties observed={ties['ties']} (lowest index != 0: {ties['ties_lowest_nonzero']}, "
                 f"rule violations: {ties['tie_rule_violations']})")
    dut._log.info("\n".join(lines))

    errs = []
    for tap, r in taps.items():
        if r["compared_values"] <= 0:
            errs.append(f"tap {tap} compared nothing")
        if r["mismatches"]:
            errs.append(f"tap {tap}: {r['mismatches']} mismatches")
    if ties["tie_rule_violations"]:
        errs.append(f"{ties['tie_rule_violations']} WTA tie-rule violations")
    if ties["ties"] < min_ties:
        errs.append(f"only {ties['ties']} WTA ties observed, expected >= {min_ties}")
    if nframes != len(frames):
        errs.append(f"FRAMES register {nframes} != {len(frames)}")
    if status & 0xF:
        errs.append(f"STATUS framing error bits 0x{status:02x}")
    assert not errs, "; ".join(errs)


# --------------------------------------------------------------------------- tests
@cocotb.test()
async def test_basic_16x8(dut):
    """Minimum width 16, random P1/P2, median off, INVALIDATE_LEFT on; no gaps."""
    rng = random.Random(101)
    frames = [textured(8, 16, 1, rng.randint(1, 20), rng.randint(10, 39), False, True)]
    await run_case(dut, "basic_16x8", frames)


@cocotb.test()
async def test_sizes_random_pq(dut):
    """16x8, 24x12, 32x16 back to back with random P1/P2 and all median/invalidate combos,
    TVALID gaps and TREADY back-pressure; height grows then shrinks between frames."""
    rng = random.Random(202)
    frames = [
        textured(8, 16, 2, rng.randint(0, 63), rng.randint(0, 39), True, False),
        textured(12, 24, 3, rng.randint(0, 63), rng.randint(0, 39), False, False),
        textured(16, 32, 4, rng.randint(0, 63), rng.randint(0, 39), True, True),
        textured(12, 24, 5, rng.randint(0, 63), rng.randint(0, 39), False, True),
    ]
    await run_case(dut, "sizes_random_pq", frames, valid_pct=85, ready_pct=80, seed=7)


@cocotb.test()
async def test_pq_extremes(dut):
    """P1/P2 extremes: (0,0), (63,39), (0,39), (63,0) on 16- and 24-wide frames."""
    frames = [
        textured(8, 16, 6, 0, 0, False, False),
        textured(12, 24, 7, 63, 39, True, False),
        textured(8, 16, 8, 0, 39, False, True),
        textured(8, 24, 9, 63, 0, True, True),
    ]
    await run_case(dut, "pq_extremes", frames, valid_pct=95, ready_pct=95, seed=11)


@cocotb.test()
async def test_backpressure_32x16(dut):
    """Heavy TVALID gaps and TREADY back-pressure on the largest frame (skid buffer full
    -> global stall) with median on and off."""
    frames = [
        textured(16, 32, 10, 7, 31, True, False),
        textured(16, 32, 11, 3, 18, False, True),
    ]
    await run_case(dut, "backpressure_32x16", frames, valid_pct=60, ready_pct=35, seed=13)


@cocotb.test()
async def test_wta_ties(dut):
    """Frames engineered for exact S ties: flat images and a period-5 texture shifted by 2
    with P1 = 0 (minima at d = 2, 7, 12 tie). The WTA tap must return the lowest index."""
    frames = [
        flat_frame(8, 16, 100, 0, 0, False, False),
        periodic_tie_frame(8, 32, 2, 0, 0, False, False),
        periodic_tie_frame(8, 24, 3, 0, 5, True, False),
        flat_frame(8, 16, 37, 0, 12, True, True),
    ]
    await run_case(dut, "wta_ties", frames, valid_pct=90, ready_pct=90, seed=17, min_ties=50)
