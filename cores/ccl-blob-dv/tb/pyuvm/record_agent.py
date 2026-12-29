"""Blob-record agent (m_axis): reactive TREADY driver with a back-pressure knob, record/marker monitor."""
from __future__ import annotations

import random

import cocotb
from cocotb.triggers import RisingEdge
from pyuvm import ConfigDB, uvm_agent, uvm_analysis_port, uvm_driver, uvm_monitor

from ccl_common import wait_reset_done, BP_READY_PROB, MARKER_TAG, uval


class RecordGroup:
    """One 5*k+2 beat group: k blob records + the 2-beat EOF marker."""

    def __init__(self, beats, bp, idx):
        self.beats = beats
        self.bp = bp
        self.idx = idx
        self.error = None
        n = len(beats)
        if n < 2 or (n - 2) % 5 != 0:
            self.error = f"group of {n} beats is not 5*k+2"
        self.blobs = []
        for i in range(0, max(0, n - 2) - (max(0, n - 2) % 5), 5):
            b = beats[i:i + 5]
            xmin, ymin = b[0] & 0xFFFF, b[0] >> 16
            w, h = b[1] & 0xFFFF, b[1] >> 16
            self.blobs.append((xmin, ymin, w, h, b[2], b[3], b[4]))
        m0 = beats[-2] if n >= 2 else 0
        m1 = beats[-1] if n >= 1 else 0
        self.tag = m0 >> 24
        self.frame_id = (m0 >> 16) & 0xFF
        self.blob_count = m0 & 0xFFFF
        self.labels_used = m1 >> 16
        self.framing_err = (m1 >> 1) & 1
        self.overflow = m1 & 1
        self.pad = (m1 >> 2) & 0x3FFF
        if self.error is None and self.tag != MARKER_TAG:
            self.error = f"marker tag 0x{self.tag:02X} != 0xEF"

    def __repr__(self):
        return (f"RecordGroup(fid={self.frame_id} n={self.blob_count} lu={self.labels_used} "
                f"ovf={self.overflow} ferr={self.framing_err} blobs={len(self.blobs)})")


class RecordDriver(uvm_driver):
    """Slave-side driver: TREADY is randomised every cycle with P(ready) taken from the env config knob
    bp_level ("none" -> always ready). Not sequence-driven (reactive agent)."""

    def build_phase(self):
        self.dut = cocotb.top
        self.cfg = ConfigDB().get(self, "", "ENV_CFG")
        self.rng = random.Random(ConfigDB().get(self, "", "SEED") * 13 + 1)

    def start_of_simulation_phase(self):
        self.dut.m_axis_tready.value = 1

    async def run_phase(self):
        d = self.dut
        rng = self.rng
        cur = None
        while True:
            p = BP_READY_PROB[self.cfg.bp_level]
            v = 1 if p >= 1.0 or rng.random() < p else 0
            if v != cur:
                d.m_axis_tready.value = v
                cur = v
            await RisingEdge(d.clk)


class RecordMonitor(uvm_monitor):
    """Collects m_axis beats until TLAST and publishes a RecordGroup. Also checks AXI-Stream stability
    (TDATA/TLAST must not change while TVALID && !TREADY)."""

    def build_phase(self):
        self.ap = uvm_analysis_port("ap", self)
        self.dut = cocotb.top
        self.cfg = ConfigDB().get(self, "", "ENV_CFG")
        self.ngroups = 0
        self.stability_errors = 0
        self.stall_beats = 0

    async def run_phase(self):
        d = self.dut
        beats = []
        held = None
        await wait_reset_done(d)
        while True:
            await RisingEdge(d.clk)
            if not d.m_axis_tvalid.value:
                if held is not None:
                    self.stability_errors += 1
                    self.logger.error("m_axis TVALID dropped before handshake")
                    held = None
                continue
            data = uval(d.m_axis_tdata)
            last = int(d.m_axis_tlast.value)
            if held is not None and held != (data, last):
                self.stability_errors += 1
                self.logger.error(f"m_axis beat changed under back-pressure {held} -> {(data, last)}")
            if not d.m_axis_tready.value:
                held = (data, last)
                self.stall_beats += 1
                continue
            held = None
            beats.append(data)
            if last:
                self.ap.write(RecordGroup(beats, self.cfg.bp_level, self.ngroups))
                self.ngroups += 1
                beats = []


class RecordAgent(uvm_agent):
    def build_phase(self):
        self.driver = RecordDriver("driver", self)
        self.monitor = RecordMonitor("monitor", self)
