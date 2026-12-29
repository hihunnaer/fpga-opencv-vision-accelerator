"""AXI4-Lite agent: item, driver, monitor, agent, register sequences."""
from __future__ import annotations

import random

import cocotb
from cocotb.triggers import RisingEdge
from pyuvm import (ConfigDB, uvm_agent, uvm_analysis_port, uvm_driver, uvm_monitor, uvm_sequence,
                   uvm_sequence_item, uvm_sequencer)

from ccl_common import wait_reset_done, REG, RW_REGS, uval


class AxilItem(uvm_sequence_item):
    def __init__(self, name="axil_item", is_write=False, addr=0, data=0, strb=0xF, aw_w_skew=0):
        super().__init__(name)
        self.is_write = is_write
        self.addr = addr
        self.data = data
        self.strb = strb
        self.aw_w_skew = aw_w_skew  # >0: AW leads W by n cycles, <0: W leads AW
        self.rdata = None

    def __str__(self):
        op = "WR" if self.is_write else "RD"
        d = self.data if self.is_write else self.rdata
        return f"{op} 0x{self.addr:02X} data=0x{(d or 0):08X} strb={self.strb:X}"


class AxilDriver(uvm_driver):
    def build_phase(self):
        self.dut = cocotb.top
        self.rng = random.Random(ConfigDB().get(self, "", "SEED") * 7 + 3)

    def start_of_simulation_phase(self):
        d = self.dut
        for s in ("awvalid", "wvalid", "bready", "arvalid", "rready"):
            getattr(d, f"s_axil_{s}").value = 0
        d.s_axil_awaddr.value = 0
        d.s_axil_wdata.value = 0
        d.s_axil_wstrb.value = 0
        d.s_axil_araddr.value = 0

    async def run_phase(self):
        while True:
            item = await self.seq_item_port.get_next_item()
            if item.is_write:
                await self._write(item)
            else:
                await self._read(item)
            self.seq_item_port.item_done()

    async def _write(self, it):
        d = self.dut
        clk = d.clk
        aw_delay = max(0, it.aw_w_skew)
        w_delay = max(0, -it.aw_w_skew)
        aw_done = w_done = False
        cyc = 0
        while not (aw_done and w_done):
            if not aw_done and cyc >= w_delay:
                d.s_axil_awaddr.value = it.addr
                d.s_axil_awvalid.value = 1
            if not w_done and cyc >= aw_delay:
                d.s_axil_wdata.value = it.data
                d.s_axil_wstrb.value = it.strb
                d.s_axil_wvalid.value = 1
            await RisingEdge(clk)
            cyc += 1
            if not aw_done and uval(d.s_axil_awvalid) and uval(d.s_axil_awready):
                aw_done = True
                d.s_axil_awvalid.value = 0
            if not w_done and uval(d.s_axil_wvalid) and uval(d.s_axil_wready):
                w_done = True
                d.s_axil_wvalid.value = 0
        d.s_axil_bready.value = 1
        while True:
            await RisingEdge(clk)
            if uval(d.s_axil_bvalid):
                break
        d.s_axil_bready.value = 0

    async def _read(self, it):
        d = self.dut
        clk = d.clk
        d.s_axil_araddr.value = it.addr
        d.s_axil_arvalid.value = 1
        while True:
            await RisingEdge(clk)
            if uval(d.s_axil_arready):
                break
        d.s_axil_arvalid.value = 0
        d.s_axil_rready.value = 1
        while True:
            await RisingEdge(clk)
            if uval(d.s_axil_rvalid):
                it.rdata = uval(d.s_axil_rdata)
                break
        d.s_axil_rready.value = 0


class AxilTxn:
    """Observed (monitor) transaction."""

    def __init__(self, is_write, addr, data, strb=0xF):
        self.is_write, self.addr, self.data, self.strb = is_write, addr, data, strb

    def __repr__(self):
        return f"AxilTxn({'W' if self.is_write else 'R'} 0x{self.addr:02X}=0x{self.data:08X})"


class AxilMonitor(uvm_monitor):
    """Reconstructs completed writes (at the cycle the register bank commits them: both AW and W seen)
    and completed reads (at the R handshake)."""

    def build_phase(self):
        self.ap = uvm_analysis_port("ap", self)
        self.dut = cocotb.top

    async def run_phase(self):
        d = self.dut
        aw = w = None
        await wait_reset_done(d)
        ar = None
        while True:
            await RisingEdge(d.clk)
            if uval(d.s_axil_awvalid) and uval(d.s_axil_awready):
                aw = uval(d.s_axil_awaddr)
            if uval(d.s_axil_wvalid) and uval(d.s_axil_wready):
                w = (uval(d.s_axil_wdata), uval(d.s_axil_wstrb))
            if aw is not None and w is not None:
                self.ap.write(AxilTxn(True, aw, w[0], w[1]))
                aw = w = None
            if uval(d.s_axil_arvalid) and uval(d.s_axil_arready):
                ar = uval(d.s_axil_araddr)
            if uval(d.s_axil_rvalid) and uval(d.s_axil_rready):
                self.ap.write(AxilTxn(False, ar, uval(d.s_axil_rdata)))
                ar = None


class AxilAgent(uvm_agent):
    def build_phase(self):
        self.seqr = uvm_sequencer("seqr", self)
        self.driver = AxilDriver("driver", self)
        self.monitor = AxilMonitor("monitor", self)

    def connect_phase(self):
        self.driver.seq_item_port.connect(self.seqr.seq_item_export)


# ----------------------------------------------------------------------------------------- sequences
class AxilWriteSeq(uvm_sequence):
    def __init__(self, name="axil_write", writes=(), rng=None):
        super().__init__(name)
        self.writes = list(writes)  # (addr, data[, strb])
        self.rng = rng or random.Random(0)

    async def body(self):
        for w in self.writes:
            addr, data = w[0], w[1]
            strb = w[2] if len(w) > 2 else 0xF
            it = AxilItem("wr", True, addr, data, strb, aw_w_skew=self.rng.choice([0, 0, 0, 1, 2, -1, -2]))
            await self.start_item(it)
            await self.finish_item(it)


class AxilReadSeq(uvm_sequence):
    def __init__(self, name="axil_read", addrs=()):
        super().__init__(name)
        self.addrs = list(addrs)
        self.result = {}

    async def body(self):
        for a in self.addrs:
            it = AxilItem("rd", False, a)
            await self.start_item(it)
            await self.finish_item(it)
            self.result[a] = it.rdata


class ProgramConfigSeq(AxilWriteSeq):
    """Program the RW config registers that differ from the mirror (or all of them with force=True)."""

    def __init__(self, name="program_cfg", cfg=None, mirror=None, force=False, rng=None):
        writes = []
        for r in RW_REGS:
            v = cfg[r]
            if force or mirror is None or mirror.val[r] != v:
                writes.append((REG[r], v))
        super().__init__(name, writes, rng)


class ReadStatusSeq(AxilReadSeq):
    """Read the RO status registers (BLOB_COUNT, LABELS_USED, STALL_CYCLES, FRAME_COUNT, STATUS)."""

    def __init__(self, name="read_status"):
        super().__init__(name, [REG[r] for r in ("BLOB_COUNT", "LABELS_USED", "STALL_CYCLES", "FRAME_COUNT",
                                                  "STATUS")])


class ClearStatusSeq(AxilWriteSeq):
    def __init__(self, name="clear_status", bits=0x3, rng=None):
        super().__init__(name, [(REG["STATUS"], bits)], rng)
