"""Shadow (mirror) of the AXI4-Lite register bank, kept up to date by a predictor.

This plays the role of a (much reduced) uvm_reg_block + uvm_reg_predictor: the AXI monitor's write
transactions update the mirror; the video monitor snapshots the RW registers when a SOF beat is accepted
(spec: config latched at SOF acceptance).
"""
from __future__ import annotations

from pyuvm import uvm_subscriber

from ccl_common import ADDR2REG, RESET_VAL, RW_MASK, RW_REGS


class RegMirror:
    def __init__(self):
        self.val = dict(RESET_VAL)
        self.w1c_events = []  # list of written STATUS values (W1C)

    def apply_write(self, addr, data, strb):
        name = ADDR2REG.get(addr & 0xFC)
        if name in RW_REGS:
            old = self.val[name]
            new = old
            for i in range(4):
                if (strb >> i) & 1:
                    new = (new & ~(0xFF << (8 * i))) | (data & (0xFF << (8 * i)))
            if name in ("POLARITY", "MASK_MODE", "MORPH_EN"):
                new = (data & 1) if (strb & 1) else old
            self.val[name] = new & RW_MASK[name]
        return name

    def snapshot(self):
        return dict(self.val)


class RegPredictor(uvm_subscriber):
    """Analysis subscriber: AXI monitor transactions -> RegMirror (uvm_reg_predictor analogue)."""

    def build_phase(self):
        from pyuvm import ConfigDB
        self.mirror = ConfigDB().get(self, "", "REG_MIRROR")

    def write(self, txn):
        if txn.is_write:
            self.mirror.apply_write(txn.addr, txn.data, txn.strb)
