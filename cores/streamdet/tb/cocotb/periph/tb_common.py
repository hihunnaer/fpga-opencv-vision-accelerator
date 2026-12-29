"""Shared cocotb helpers for the periphery testbenches (cocotb 2.x).

Timing discipline used by every driver/monitor here:
  * all inputs are written right after RisingEdge(clk),
  * all handshakes are sampled in ReadOnly() of the same cycle (settled values),
so a transfer sampled in ReadOnly() happens at the next rising edge.
"""
from __future__ import annotations

import os
import random
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
for _p in (str(_ROOT / "python"), str(Path(__file__).resolve().parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)
ROOT = _ROOT

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, ReadOnly, RisingEdge


def env_int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def clock(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())


async def reset(dut, cycles: int = 5):
    await RisingEdge(dut.clk)
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, cycles)
    await RisingEdge(dut.clk)
    dut.rst_n.value = 1


async def start(dut, cycles: int = 5):
    clock(dut)
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, cycles)
    await RisingEdge(dut.clk)
    dut.rst_n.value = 1


def u(sig) -> int:
    v = sig.value
    return v.to_unsigned() if hasattr(v, "to_unsigned") else int(v)


def s(sig) -> int:
    v = sig.value
    return v.to_signed() if hasattr(v, "to_signed") else int(v)


class StreamDriver:
    """Drives valid/data(+side fields) with random valid gaps; honours AXI stability
    (once valid is high it stays high with stable data until ready)."""

    def __init__(self, dut, valid, ready, fields: dict, p_valid: float = 1.0, rng=None):
        self.dut, self.valid, self.ready, self.fields = dut, valid, ready, fields
        self.p_valid = p_valid
        self.rng = rng or random.Random(1)
        self.queue: list[dict] = []
        self.sent = 0
        self.idle_value = {k: 0 for k in fields}
        valid.value = 0

    def push(self, beat: dict):
        self.queue.append(beat)

    async def run(self):
        clk = self.dut.clk
        cur = None
        while True:
            await RisingEdge(clk)
            if cur is None and self.queue and self.rng.random() < self.p_valid:
                cur = self.queue.pop(0)
            if cur is None:
                self.valid.value = 0
                for k, sig in self.fields.items():
                    sig.value = self.idle_value[k]
            else:
                self.valid.value = 1
                for k, sig in self.fields.items():
                    sig.value = cur[k]
            await ReadOnly()
            if cur is not None and self.ready.value == 1:
                cur = None
                self.sent += 1

    def idle(self):
        return not self.queue


class StreamMonitor:
    """Random ready, records beats (dict of field values) on valid&ready.
    Also checks AXI stability: once valid seen without ready, valid must stay and the
    fields must not change until the transfer."""

    def __init__(self, dut, valid, ready, fields: dict, p_ready: float = 1.0, rng=None,
                 signed=()):
        self.dut, self.valid, self.ready, self.fields = dut, valid, ready, fields
        self.p_ready = p_ready
        self.rng = rng or random.Random(2)
        self.beats: list[dict] = []
        self.signed = set(signed)
        self.stability_errors = 0
        if ready is not None:
            ready.value = 0

    def _sample(self):
        return {k: (s(sig) if k in self.signed else u(sig)) for k, sig in self.fields.items()}

    async def run(self):
        clk = self.dut.clk
        pend = None
        while True:
            await RisingEdge(clk)
            r = 1 if self.rng.random() < self.p_ready else 0
            if self.ready is not None:
                self.ready.value = r
            await ReadOnly()
            if self.dut.rst_n.value != 1:
                pend = None
                continue
            v = self.valid.value == 1
            if pend is not None:
                if not v or self._sample() != pend:
                    self.stability_errors += 1
                pend = None
            if v:
                b = self._sample()
                if r:
                    self.beats.append(b)
                else:
                    pend = b


async def wait_until(dut, cond, timeout: int, what: str = "condition"):
    for _ in range(timeout):
        await RisingEdge(dut.clk)
        await ReadOnly()
        if cond():
            return
    raise AssertionError(f"timeout waiting for {what}")


def report(dut, name: str, mismatches: int):
    dut._log.info(f"RESULT {name}: MISMATCHES={mismatches}")
    assert mismatches == 0, f"{name}: {mismatches} mismatches"
