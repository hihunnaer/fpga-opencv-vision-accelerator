"""Shared helpers for the jpeg-exact cocotb unit tests (cocotb 2.x, Icarus).

* clock / reset
* Traffic: seeded in_valid-gap / out_ready back-pressure profiles
* run_stream(): lock-step valid/ready driver + monitor for one stage
* golden(): golden taps of golden/jpeg_ref.encode for scripts/cases.make_image images
* Results: per-test counters written to build/cocotb/results/<module>.json and
  aggregated into reports/unit_tests.json by tb/cocotb/run_all.py

Timing convention: inputs are driven on the falling edge, handshakes are sampled in
the ReadOnly phase right after it (all inputs and combinational outputs settled for
the next rising edge), so a transfer is `valid && ready` as seen there.
"""
import json
import os
import random
import sys
import time

import numpy as np

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, ReadOnly, RisingEdge

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
for p in (os.path.join(ROOT, 'golden'), os.path.join(ROOT, 'scripts')):
    if p not in sys.path:
        sys.path.insert(0, p)

import jpeg_ref as jr  # noqa: E402
import cases as C  # noqa: E402

RESULTS_DIR = os.path.join(ROOT, 'build', 'cocotb', 'results')
SEED_OFFSET = int(os.environ.get('TB_SEED', '0'))   # run_all.py --seed N: other traffic patterns


# --------------------------------------------------------------------------
# signal helpers
# --------------------------------------------------------------------------
XVAL = -(1 << 40)   # returned for values containing X/Z (never equals a legal value)


def u(sig):
    """Unsigned value of a signal; XVAL if it holds X/Z bits (counted as a mismatch)."""
    v = sig.value
    try:
        return v.to_unsigned() if hasattr(v, 'to_unsigned') else int(v)
    except ValueError:
        return XVAL


def sext(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v


async def start(dut, rst_cycles=5):
    cocotb.start_soon(Clock(dut.clk, 10, unit='ns').start())
    dut.rst.value = 1
    for _ in range(rst_cycles):
        await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.rst.value = 0


async def pulse(dut, sig, cycles=1):
    """One-cycle (synchronous) pulse on `sig`, driven from a falling edge."""
    await FallingEdge(dut.clk)
    sig.value = 1
    for _ in range(cycles):
        await FallingEdge(dut.clk)
    sig.value = 0


async def idle(dut, n):
    for _ in range(n):
        await FallingEdge(dut.clk)


# --------------------------------------------------------------------------
# traffic profiles
# --------------------------------------------------------------------------
class Traffic:
    """Per-cycle in_valid gap / out_ready decisions from a seeded RNG.

    kind: 'full' (no gaps, always ready), 'rand' (independent Bernoulli with
    p_gap / p_stall), 'bursty' (two-state Markov chain per side: long on/off runs).
    """
    PROFILES = [('rand', 0.3, 0.3), ('bursty', 0.5, 0.5), ('rand', 0.7, 0.1),
                ('rand', 0.05, 0.7), ('full', 0.0, 0.0), ('bursty', 0.2, 0.8)]

    def __init__(self, seed, kind='rand', p_gap=0.3, p_stall=0.3):
        self.rng = random.Random(seed)
        self.kind, self.p_gap, self.p_stall = kind, p_gap, p_stall
        self.v_on, self.r_on = True, True

    @classmethod
    def pick(cls, seed, idx=None):
        k = (seed if idx is None else idx) % len(cls.PROFILES)
        kind, g, st = cls.PROFILES[k]
        return cls(seed + 7919 * SEED_OFFSET, kind, g, st)

    def __str__(self):
        return f'{self.kind}(gap={self.p_gap},stall={self.p_stall})'

    def valid_ok(self):
        if self.kind == 'full':
            return True
        if self.kind == 'bursty':
            if self.rng.random() < 0.08:
                self.v_on = self.rng.random() >= self.p_gap
            return self.v_on
        return self.rng.random() >= self.p_gap

    def ready(self):
        if self.kind == 'full':
            return True
        if self.kind == 'bursty':
            if self.rng.random() < 0.08:
                self.r_on = self.rng.random() >= self.p_stall
            return self.r_on
        return self.rng.random() >= self.p_stall


# --------------------------------------------------------------------------
# lock-step stream driver / monitor
# --------------------------------------------------------------------------
async def run_stream(dut, items, drive, in_valid, in_ready, out_valid, out_ready, read,
                     traffic, n_out=None, stop=None, timeout=None, drain=32, on_cycle=None, stall_limit=3000):
    """Feed `items` (drive(item) sets the payload signals) through a valid/ready
    stage while collecting outputs (read() is called in ReadOnly on every output
    transfer).  Stops after n_out outputs or when stop(out) is true.  in_valid is
    never withdrawn before it is accepted (AXI rule).  After the end it checks
    `drain` more cycles with out_ready=1 and returns any extra outputs separately.
    Gives up (logging an error; the caller sees missing outputs) after `timeout`
    cycles or `stall_limit` cycles without any input or output transfer.

    Returns (outs, extra, cycles, in_accepted).
    """
    if timeout is None:
        timeout = 50 * (len(items) + (n_out or 0)) + 5000
    idx, outs, cyc, last_prog = 0, [], 0, 0
    holding = False
    fired_in = fired_out = False
    od = None
    done = False
    while True:
        await FallingEdge(dut.clk)
        cyc += 1
        if fired_in:
            idx += 1
            last_prog = cyc
        if fired_out:
            last_prog = cyc
            outs.append(od)
            if (n_out is not None and len(outs) >= n_out) or (stop is not None and stop(od)):
                done = True
        if done:
            break
        if cyc > timeout or cyc - last_prog > stall_limit:
            # give up: the caller sees len(outs) < expected (counted as mismatches)
            dut._log.error(f'stream timeout after {cyc} cycles: {idx}/{len(items)} in, {len(outs)} out')
            break
        v = idx < len(items) and (holding or traffic.valid_ok())
        if in_valid is not None:
            in_valid.value = int(v)
            if v:
                drive(items[idx])
        r = traffic.ready()
        out_ready.value = int(r)
        if on_cycle is not None:
            on_cycle()
        await ReadOnly()
        fired_in = bool(v) and u(in_ready) == 1
        holding = bool(v) and not fired_in
        fired_out = r and u(out_valid) == 1
        if fired_out:
            od = read()
    # drain: no input, always ready, nothing more may come out
    if in_valid is not None:
        in_valid.value = 0
    out_ready.value = 1
    extra = []
    for _ in range(drain):
        await ReadOnly()
        if u(out_valid) == 1:
            extra.append(read())
        await FallingEdge(dut.clk)
    return outs, extra, cyc, idx


# --------------------------------------------------------------------------
# golden data
# --------------------------------------------------------------------------
_GOLD = {}


def golden(content, w, h, color, qt):
    key = (content, w, h, color, tuple(map(tuple, qt)))
    if key not in _GOLD:
        img = C.make_image(content, w, h, color)
        _GOLD[key] = (img, jr.encode(img, qt))
    return _GOLD[key]


def qt_q(q):
    return [jr.quality_table(q), jr.quality_table(q, True)]


def qt_rand(seed, kind='uniform'):
    return [C.random_qtable(seed, kind), C.random_qtable(seed + 1000, kind)]


# --------------------------------------------------------------------------
# results
# --------------------------------------------------------------------------
class Results:
    def __init__(self, test, unit):
        self.test, self.unit = test, unit
        self.compared = 0
        self.mismatches = 0
        self.cycles = 0
        self.cases = []
        self.notes = {}
        self.t0 = time.time()
        self.first_errors = []

    def case(self, name, compared, mismatches, cycles=0, traffic='', **kw):
        self.compared += compared
        self.mismatches += mismatches
        self.cycles += cycles
        d = dict(name=name, compared=compared, mismatches=mismatches, cycles=cycles, traffic=str(traffic))
        d.update(kw)
        self.cases.append(d)
        return d

    def err(self, log, msg):
        if len(self.first_errors) < 20:
            self.first_errors.append(msg)
            log.error(msg)

    def compare(self, log, name, outs, exp, extra=(), fmt=None, what='item'):
        """Element-wise compare; missing (timeout) and extra outputs count as mismatches."""
        mism = 0
        for k, (got, want) in enumerate(zip(outs, exp)):
            if got != want:
                mism += 1
                self.err(log, f'{name} {fmt(k) if fmt else what + " " + str(k)}: got {got} want {want}')
        if len(outs) < len(exp):
            mism += len(exp) - len(outs)
            self.err(log, f'{name}: only {len(outs)}/{len(exp)} outputs (stream timeout)')
        if extra:
            mism += len(extra)
            self.err(log, f'{name}: {len(extra)} extra outputs after the expected end: {list(extra)[:4]}')
        return mism

    def write(self):
        os.makedirs(RESULTS_DIR, exist_ok=True)
        d = dict(test=self.test, unit=self.unit, compared=self.compared, mismatches=self.mismatches,
                 cycles=self.cycles, wall_s=round(time.time() - self.t0, 2), cases=self.cases,
                 notes=self.notes, first_errors=self.first_errors, tb_seed=SEED_OFFSET,
                 passed=self.mismatches == 0)
        with open(os.path.join(RESULTS_DIR, self.test + '.json'), 'w') as f:
            json.dump(d, f, indent=1, default=int)
        return d

    def finish(self, log):
        d = self.write()
        log.info('%s: %d %s compared, %d mismatches, %d cycles',
                 self.test, self.compared, self.unit, self.mismatches, self.cycles)
        assert self.mismatches == 0, f'{self.test}: {self.mismatches} mismatches (first: {self.first_errors[:3]})'
        return d


def blocks_cols_order(n_blocks):
    """RTL dct2d output order inside a block: column k outer, row u inner; nat = u*8+k."""
    return [u_ * 8 + k for k in range(8) for u_ in range(8)]


COL_ORDER = blocks_cols_order(1)
