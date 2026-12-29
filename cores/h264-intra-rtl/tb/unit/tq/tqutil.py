"""Shared helpers for the transform/quant leaf-module cocotb tests."""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
GOLDEN_DIR = os.path.abspath(os.path.join(_HERE, "..", "..", "..", "golden"))
if GOLDEN_DIR not in sys.path:
    sys.path.insert(0, GOLDEN_DIR)

import h264_golden as G  # noqa: E402

from cocotb.triggers import Timer  # noqa: E402

SEED = int(os.environ.get("TQ_SEED", "12345"))


def pack(vals, w):
    """list of (signed or unsigned) ints -> flat integer, element 0 at LSBs."""
    m = (1 << w) - 1
    v = 0
    for i, x in enumerate(vals):
        v |= (x & m) << (i * w)
    return v


def to_s(x, w):
    x &= (1 << w) - 1
    return x - (1 << w) if x >> (w - 1) else x


def unpack(v, n, w, signed=True):
    m = (1 << w) - 1
    out = []
    for i in range(n):
        x = (v >> (i * w)) & m
        out.append(to_s(x, w) if signed else x)
    return out


def lowbits_s(x, w):
    """exact low w bits of x, as signed."""
    return to_s(x, w)


async def settle():
    await Timer(1, unit="ns")


class Checker:
    """counts vectors, raises AssertionError with context on the first mismatch."""

    def __init__(self, dut, name):
        self.dut = dut
        self.name = name
        self.n = 0

    def eq(self, got, exp, ctx):
        self.n += 1
        if got != exp:
            raise AssertionError(f"{self.name}: mismatch for {ctx}\n  got {got}\n  exp {exp}")

    def report(self):
        self.dut._log.info(f"{self.name}: {self.n} vectors passed")
