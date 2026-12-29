"""Shared constants and helpers for the pyuvm environment of ccl_top (docs/spec.md)."""
from __future__ import annotations

import os

MAX_W = int(os.environ.get("CCL_MAX_W", "64"))
MAX_LABELS = int(os.environ.get("CCL_MAX_LABELS", "256"))

# AXI4-Lite register map (docs/spec.md 1.2)
REG = {
    "THRESH": 0x00, "POLARITY": 0x04, "MASK_MODE": 0x08, "MORPH_EN": 0x0C, "MIN_AREA": 0x10,
    "WIDTH": 0x14, "HEIGHT": 0x18, "BLOB_COUNT": 0x1C, "LABELS_USED": 0x20, "STALL_CYCLES": 0x24,
    "FRAME_COUNT": 0x28, "STATUS": 0x2C, "VERSION": 0x30,
}
ADDR2REG = {v: k for k, v in REG.items()}
RW_REGS = ("THRESH", "POLARITY", "MASK_MODE", "MORPH_EN", "MIN_AREA", "WIDTH", "HEIGHT")
RO_REGS = ("BLOB_COUNT", "LABELS_USED", "STALL_CYCLES", "FRAME_COUNT", "VERSION")
RW_MASK = {"THRESH": 0xFF, "POLARITY": 0x1, "MASK_MODE": 0x1, "MORPH_EN": 0x1, "MIN_AREA": 0x1FFFFF,
           "WIDTH": 0xFFFF, "HEIGHT": 0xFFFF}
RESET_VAL = {"THRESH": 127, "POLARITY": 0, "MASK_MODE": 0, "MORPH_EN": 0, "MIN_AREA": 0, "WIDTH": 64,
             "HEIGHT": 64}
VERSION = 0x43434C01
MARKER_TAG = 0xEF

BP_LEVELS = ("none", "low", "high")
BP_READY_PROB = {"none": 1.0, "low": 0.75, "high": 0.2}


def uval(sig) -> int:
    """Unsigned value of a cocotb handle (cocotb 2.x LogicArray / Logic)."""
    v = sig.value
    return v.to_unsigned() if hasattr(v, "to_unsigned") else int(v)


def clamp_dim(v: int) -> int:
    """frame_guard clamps WIDTH/HEIGHT into 1..MAX_W when latched (rtl/frame_guard.sv)."""
    return 1 if v == 0 else min(v, MAX_W)


def repo_root() -> str:
    return os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


async def wait_reset_done(dut):
    """Return at the first rising edge where rst has been seen high and is now low."""
    from cocotb.triggers import RisingEdge
    seen_high = False
    while True:
        await RisingEdge(dut.clk)
        v = dut.rst.value
        if not v.is_resolvable:
            continue
        if int(v):
            seen_high = True
        elif seen_high:
            return
