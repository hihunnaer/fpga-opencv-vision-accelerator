"""Minimal cocotb 2.1 bus-functional models for isp_top (Icarus 12).

Everything is driven and sampled on the FALLING clock edge: the DUT's handshake
outputs (s_axis_tready, m_axis_tvalid/tdata, s_axil_*ready, bvalid, rvalid,
rdata) are registered or depend only on registers, so their value at the
falling edge is the value sampled by the next rising edge, together with the
inputs driven at that falling edge.  A handshake therefore "happens" at the
next rising edge iff valid & ready are both seen high here.
"""
from __future__ import annotations

import random

import cocotb
from cocotb.triggers import Event, FallingEdge

from regmap_gen import ADDR


def _b(h):
    return int(h.value)


class AxiLite:
    def __init__(self, dut):
        self.dut = dut
        dut.s_axil_awvalid.value = 0
        dut.s_axil_wvalid.value = 0
        dut.s_axil_arvalid.value = 0
        dut.s_axil_bready.value = 1
        dut.s_axil_rready.value = 1
        dut.s_axil_awaddr.value = 0
        dut.s_axil_araddr.value = 0
        dut.s_axil_wdata.value = 0
        dut.s_axil_wstrb.value = 0
        self.n_wr = self.n_rd = 0

    @staticmethod
    def addr(a):
        return ADDR[a] if isinstance(a, str) else int(a)

    async def write(self, a, data, strb=0xF, order="both"):
        """One AXI4-Lite write.  order: "both" (AW and W together), "aw_first" or
        "w_first" (the other channel is presented one cycle later)."""
        d = self.dut
        await FallingEdge(d.clk)
        d.s_axil_awaddr.value = self.addr(a)
        d.s_axil_wdata.value = data & 0xFFFFFFFF
        d.s_axil_wstrb.value = strb
        aw_on, w_on = order != "w_first", order != "aw_first"
        d.s_axil_awvalid.value = int(aw_on)
        d.s_axil_wvalid.value = int(w_on)
        aw_pend = w_pend = True
        n = 0
        while aw_pend or w_pend:
            aw_hs = aw_pend and aw_on and _b(d.s_axil_awready)
            w_hs = w_pend and w_on and _b(d.s_axil_wready)
            await FallingEdge(d.clk)
            n += 1
            assert n < 100, "AXI-Lite write: AW/W handshake timeout"
            if aw_hs:
                aw_pend = False
                d.s_axil_awvalid.value = 0
            if w_hs:
                w_pend = False
                d.s_axil_wvalid.value = 0
            if aw_pend and not aw_on:
                aw_on = True
                d.s_axil_awvalid.value = 1
            if w_pend and not w_on:
                w_on = True
                d.s_axil_wvalid.value = 1
        while not _b(d.s_axil_bvalid):
            await FallingEdge(d.clk)
            n += 1
            assert n < 100, "AXI-Lite write: B timeout"
        assert d.s_axil_bresp.value.to_unsigned() == 0, "BRESP != OKAY"
        self.n_wr += 1
        # bready = 1: the B handshake happens at the next rising edge

    async def read(self, a):
        d = self.dut
        await FallingEdge(d.clk)
        d.s_axil_araddr.value = self.addr(a)
        d.s_axil_arvalid.value = 1
        n = 0
        while True:
            hs = _b(d.s_axil_arready)
            await FallingEdge(d.clk)
            n += 1
            assert n < 100, "AXI-Lite read: AR timeout"
            if hs:
                break
        d.s_axil_arvalid.value = 0
        while not _b(d.s_axil_rvalid):
            await FallingEdge(d.clk)
            n += 1
            assert n < 100, "AXI-Lite read: R timeout"
        assert d.s_axil_rresp.value.to_unsigned() == 0, "RRESP != OKAY"
        self.n_rd += 1
        return d.s_axil_rdata.value.to_unsigned()


class Stream:
    """AXI4-Stream source (RAW) + sink (m_axis) with random TVALID / bursty TREADY.

    tvalid_pct: probability that the source offers a beat in a cycle (i.i.d.).
    tready: two-state Markov chain; on-runs mean `ready_on`, off-runs mean `ready_off` cycles.
    """

    def __init__(self, dut, seed, tvalid_pct=90, ready_on=24, ready_off=3):
        self.dut = dut
        self.rng = random.Random(seed)
        self.tvalid_pct = tvalid_pct
        self.p_off = 1.0 / ready_on      # P(on -> off)
        self.p_on = 1.0 / ready_off      # P(off -> on)
        self.queue = []                  # list of (data, sof, eol)
        self.qi = 0
        self.pending = False             # current beat offered, not yet accepted
        self.valid_driven = False        # s_axis_tvalid as currently driven
        self.ready = 1
        self.out = []                    # captured (tdata, tuser, tlast)
        self.beats_in = 0
        self.cycles = 0
        self.ready_cycles = 0
        self.valid_cycles = 0
        self.ev = Event()
        self.wait_for = None
        dut.s_axis_tvalid.value = 0
        dut.s_axis_tdata.value = 0
        dut.s_axis_tuser.value = 0
        dut.s_axis_tlast.value = 0
        dut.m_axis_tready.value = 0
        self.task = None

    def start(self):
        self.task = cocotb.start_soon(self._run())

    def send(self, beats):
        self.queue = beats
        self.qi = 0

    def expect(self, n):
        """Event set once n output beats in total have been captured."""
        self.wait_for = n
        self.ev = Event()
        if len(self.out) >= n:
            self.ev.set()
        return self.ev

    async def _run(self):
        d = self.dut
        rng = self.rng
        s_tvalid, s_tready = d.s_axis_tvalid, d.s_axis_tready
        m_tvalid, m_tready = d.m_axis_tvalid, d.m_axis_tready
        m_tdata, m_tuser, m_tlast = d.m_axis_tdata, d.m_axis_tuser, d.m_axis_tlast
        fe = FallingEdge(d.clk)
        await fe
        m_tready.value = self.ready
        while True:
            await fe
            self.cycles += 1
            # ---- source: decide what is offered at the next rising edge
            if not self.pending and self.qi < len(self.queue) and rng.randrange(100) < self.tvalid_pct:
                data, sof, eol = self.queue[self.qi]
                d.s_axis_tdata.value = data
                d.s_axis_tuser.value = sof
                d.s_axis_tlast.value = eol
                s_tvalid.value = 1
                self.valid_driven = True
                self.pending = True
                self.valid_cycles += 1
            elif self.pending:
                self.valid_cycles += 1           # AXI: hold the offered beat
            elif self.valid_driven:
                s_tvalid.value = 0
                self.valid_driven = False
            if self.pending and int(s_tready.value):
                self.pending = False             # accepted at the next rising edge
                self.qi += 1
                self.beats_in += 1
                # deassert at the next falling edge unless a new beat is offered then
            # ---- sink: bursty TREADY
            if self.ready:
                if rng.random() < self.p_off:
                    self.ready = 0
                    m_tready.value = 0
            elif rng.random() < self.p_on:
                self.ready = 1
                m_tready.value = 1
            self.ready_cycles += self.ready
            if self.ready and int(m_tvalid.value):
                self.out.append((m_tdata.value.to_unsigned(), int(m_tuser.value), int(m_tlast.value)))
                if self.wait_for is not None and len(self.out) >= self.wait_for:
                    self.ev.set()
