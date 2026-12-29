"""AXI4-Stream video agent (s_axis): frame item, driver (TVALID-gap knob), monitor (frame reconstruction)."""
from __future__ import annotations

import random

import cocotb
import numpy as np
from cocotb.triggers import RisingEdge
from pyuvm import (ConfigDB, uvm_agent, uvm_analysis_port, uvm_driver, uvm_monitor, uvm_sequence_item,
                   uvm_sequencer)

from ccl_common import wait_reset_done, clamp_dim, uval

MALFORMED_KINDS = ("early_eol", "late_eol", "mid_sof", "stray")


class FrameItem(uvm_sequence_item):
    """One frame worth of s_axis beats plus the knobs that go with it.

    img      : uint8 HxW gray image (what the source sends)
    cfg      : RW register values to program before the frame (THRESH..HEIGHT)
    gap      : probability of a TVALID=0 bubble before each beat (driver knob)
    bp       : record-agent back-pressure level while this frame's records drain ("none"/"low"/"high")
    malformed: None or one of MALFORMED_KINDS; mal_pos / mal_trail parametrise the corruption
    chaos    : rewrite config registers while the frame is streaming (must have no effect)
    """

    def __init__(self, name="frame", img=None, cfg=None, gap=0.0, bp="none", malformed=None, mal_pos=0,
                 mal_trail=0, chaos=False, tag=""):
        super().__init__(name)
        self.img = img
        self.cfg = cfg
        self.gap = gap
        self.bp = bp
        self.malformed = malformed
        self.mal_pos = mal_pos
        self.mal_trail = mal_trail
        self.chaos = chaos
        self.tag = tag
        self.beats = None

    def build_beats(self, rng):
        """(tdata, tuser, tlast) list as driven, including the requested corruption."""
        h, w = self.img.shape
        flat = self.img.ravel().tolist()
        beats = [[int(flat[i]), int(i == 0), int(i % w == w - 1)] for i in range(h * w)]
        k = self.malformed
        trail = [[rng.randrange(256), 0, rng.randrange(2)] for _ in range(self.mal_trail)]
        if k == "early_eol":       # TLAST on a beat with gx < W-1 (needs W >= 2)
            p = self.mal_pos
            assert p % w != w - 1
            beats = beats[:p + 1]
            beats[p][2] = 1
            beats += trail
        elif k == "late_eol":      # no TLAST on the gx == W-1 beat
            p = self.mal_pos
            assert p % w == w - 1
            beats = beats[:p + 1]
            beats[p][2] = 0
            beats += trail
        elif k == "mid_sof":       # the frame is cut after mal_pos beats; the next item's SOF aborts it
            beats = beats[:self.mal_pos]
        elif k == "stray":         # a good frame followed by non-SOF beats while the guard is idle
            beats += trail
        self.beats = beats
        return beats

    def __str__(self):
        h, w = self.img.shape
        return f"FrameItem({self.tag} {w}x{h} mal={self.malformed} bp={self.bp} gap={self.gap:.2f})"


class VideoDriver(uvm_driver):
    def build_phase(self):
        self.dut = cocotb.top
        self.rng = random.Random(ConfigDB().get(self, "", "SEED") * 11 + 5)
        self.cfg = ConfigDB().get(self, "", "ENV_CFG")

    def start_of_simulation_phase(self):
        d = self.dut
        d.s_axis_tvalid.value = 0
        d.s_axis_tdata.value = 0
        d.s_axis_tuser.value = 0
        d.s_axis_tlast.value = 0

    async def run_phase(self):
        d = self.dut
        clk = d.clk
        rng = self.rng
        while True:
            item = await self.seq_item_port.get_next_item()
            beats = item.beats if item.beats is not None else item.build_beats(rng)
            gap = item.gap
            for data, sof, last in beats:
                if gap > 0.0:
                    while rng.random() < gap:
                        d.s_axis_tvalid.value = 0
                        await RisingEdge(clk)
                d.s_axis_tdata.value = data
                d.s_axis_tuser.value = sof
                d.s_axis_tlast.value = last
                d.s_axis_tvalid.value = 1
                # hold the beat stable until TVALID && TREADY
                while True:
                    await RisingEdge(clk)
                    if d.s_axis_tready.value:
                        break
            d.s_axis_tvalid.value = 0
            d.s_axis_tuser.value = 0
            self.seq_item_port.item_done()


class VideoFrameTxn:
    """Monitor transaction: one frame as observed on s_axis, classified against the latched W/H.

    status: "ok" (W*H beats, regular EOLs) | "early_eol" | "late_eol" (beat index `bad` violated EOL; the
    prefix before it reached the core) | "mid_sof" (a SOF beat was presented after `len(pixels)` beats).
    """

    def __init__(self, cfg, idx):
        self.cfg = cfg
        self.W = clamp_dim(cfg["WIDTH"])
        self.H = clamp_dim(cfg["HEIGHT"])
        self.idx = idx
        self.pixels = []
        self.rows_eol = []
        self.status = None
        self.dropped = 0

    def image(self):
        """Gray image of the frame (prefix padded with 0 for aborted frames) and the valid-pixel count."""
        n = self.W * self.H
        a = np.zeros(n, np.uint8)
        a[:len(self.pixels)] = self.pixels
        return a.reshape(self.H, self.W), len(self.pixels)


class StrayTxn:
    def __init__(self, n=1):
        self.n = n


class VideoMonitor(uvm_monitor):
    """Samples s_axis at every rising edge; publishes:
       ap      : VideoFrameTxn when a frame completes or is aborted
       sof_ap  : the VideoFrameTxn object when its SOF beat is accepted (frame accepted)
       stray_ap: StrayTxn for each non-SOF beat consumed while idle (framing error, no marker)"""

    def build_phase(self):
        self.ap = uvm_analysis_port("ap", self)
        self.sof_ap = uvm_analysis_port("sof_ap", self)
        self.stray_ap = uvm_analysis_port("stray_ap", self)
        self.dut = cocotb.top
        self.mirror = ConfigDB().get(self, "", "REG_MIRROR")
        self.sof_event = cocotb.triggers.Event()
        self.nframes = 0

    async def run_phase(self):
        d = self.dut
        state = "IDLE"
        await wait_reset_done(d)
        cur = None
        gx = 0
        while True:
            await RisingEdge(d.clk)
            if not d.s_axis_tvalid.value:
                continue
            tuser = int(d.s_axis_tuser.value)
            tready = int(d.s_axis_tready.value)
            if state == "FRAME" and tuser:
                # SOF presented inside a frame: frame_guard aborts the frame (beat not consumed)
                cur.status = "mid_sof"
                self.ap.write(cur)
                state = "IDLE"
                cur = None
            if not tready:
                continue
            data = uval(d.s_axis_tdata)
            tlast = int(d.s_axis_tlast.value)
            if state != "FRAME":
                if tuser:
                    cur = VideoFrameTxn(self.mirror.snapshot(), self.nframes)
                    self.nframes += 1
                    state = "FRAME"
                    gx = 0
                    self.sof_ap.write(cur)
                    self.sof_event.set()
                else:
                    if state == "IDLE":
                        self.stray_ap.write(StrayTxn())
                    continue
            # in frame
            last_x = gx == cur.W - 1
            if last_x != bool(tlast):
                cur.status = "early_eol" if tlast else "late_eol"
                self.ap.write(cur)
                state = "DROP"
                cur = None
                continue
            cur.pixels.append(data)
            if last_x:
                gx = 0
                if len(cur.pixels) == cur.W * cur.H:
                    cur.status = "ok"
                    self.ap.write(cur)
                    state = "IDLE"
                    cur = None
            else:
                gx += 1


class EnvCfg:
    """Agent/env configuration object shared through ConfigDB (uvm_object config analogue)."""

    def __init__(self):
        self.bp_level = "none"
        self.check_regs = True


class VideoAgent(uvm_agent):
    def build_phase(self):
        self.seqr = uvm_sequencer("seqr", self)
        self.driver = VideoDriver("driver", self)
        self.monitor = VideoMonitor("monitor", self)

    def connect_phase(self):
        self.driver.seq_item_port.connect(self.seqr.seq_item_export)
