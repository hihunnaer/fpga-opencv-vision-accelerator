"""Cycle-accurate cocotb harness + Python reference for rtl/hist_unit.sv.

Reference model (spec §4.2): per pixel Hc[b] = min(#photons in bin b, 2^CNT_W-1),
PC = min(#photons, 2^20-1); scan emits Hc[0..(1<<L)-1] in order with sc_first/sc_last.
"""
import json
import os
import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ReadOnly, RisingEdge

PC_MAX = (1 << 20) - 1


def params():
    return (int(os.environ.get("HIST_LOG2B_P", "6")),
            int(os.environ.get("HIST_CNT_W", "16")),
            int(os.environ.get("HIST_CFG_W", "64")))


def clamp_l(l, log2b_p):
    return min(max(l, 4), log2b_p)


class Pixel:
    """beats: list of (photon, bin). The last beat carries TLAST."""

    def __init__(self, beats, l, cfg):
        assert len(beats) >= 1
        self.beats = beats
        self.l = l
        self.cfg = cfg

    @staticmethod
    def empty(l, cfg):
        return Pixel([(0, 0)], l, cfg)


def reference(px: Pixel, log2b_p: int, cnt_w: int):
    L = clamp_l(px.l, log2b_p)
    B = 1 << L
    sat = (1 << cnt_w) - 1
    raw = [0] * B
    n = 0
    for ph, b in px.beats:
        if ph:
            assert 0 <= b < B, "stimulus bin out of range for L"
            raw[b] += 1
            n += 1
    hc = [min(c, sat) for c in raw]
    sat_hits = sum(max(0, c - sat) for c in raw)
    return dict(hc=hc, pc=min(n, PC_MAX), cfg=px.cfg, l=L, n=n, sat_hits=sat_hits,
                saturated=sat_hits > 0)


def write_stats(name, d):
    out = os.environ.get("HIST_STATS")
    if not out:
        return
    d = dict(d)
    d["test"] = name
    d["config"] = dict(zip(("LOG2B_P", "CNT_W", "CFG_W"), params()))
    with open(out, "a") as f:
        f.write(json.dumps(d) + "\n")


class Harness:
    def __init__(self, dut, seed=0, clock=True):
        self.clock = clock
        self.dut = dut
        self.log2b_p, self.cnt_w, self.cfg_w = params()
        self.B_P = 1 << self.log2b_p
        self.rng = random.Random(seed)

    async def reset(self):
        d = self.dut
        if self.clock:  # tasks die at test end: one clock per test
            cocotb.start_soon(Clock(d.clk, 10, unit="ns").start())
            self.clock = False
        d.rst.value = 1
        d.in_valid.value = 0
        d.in_photon.value = 0
        d.in_bin.value = 0
        d.in_last.value = 0
        d.in_l.value = 0
        d.in_cfg.value = 0
        d.sc_ready.value = 0
        for _ in range(3):
            await RisingEdge(d.clk)
        d.rst.value = 0
        # init sweep: in_ready must be 0 and init_busy 1 for exactly B_P cycles
        n = 0
        while True:
            await ReadOnly()
            if int(d.init_busy.value) == 0:
                break
            assert int(d.in_ready.value) == 0, "in_ready during init"
            n += 1
            await RisingEdge(d.clk)
            assert n <= self.B_P + 2, "init sweep too long"
        assert n == self.B_P, f"init sweep took {n} cycles, expected {self.B_P}"
        await RisingEdge(d.clk)
        return n

    async def run(self, pixels, p_valid=1.0, p_ready=1.0, ready_fn=None, max_cycles=None,
                  check_period=False):
        """Drive all pixels, collect all scans and compare against the reference.

        Returns a stats dict. ready_fn(cycle) -> bool overrides p_ready when given.
        """
        d, rng = self.dut, self.rng
        refs = [reference(p, self.log2b_p, self.cnt_w) for p in pixels]
        total_beats = sum(len(p.beats) for p in pixels)
        if max_cycles is None:
            max_cycles = 20 * total_beats + 64 * len(pixels) * (1 << self.log2b_p) + 1000
        bi = ki = 0          # pixel / beat index of the offered beat
        offered = False      # a beat is currently presented (must be held until accepted)
        fire_prev = False
        si = 0               # index of pixel being scanned
        cur = []
        cur_meta = None
        sat_pulses = 0
        cyc = 0
        accepted = blocked = blocked_nonfirst = 0
        # spec §5: in_ready may be low only during the post-reset init sweep (checked in reset())
        # and before the first beat of a pixel (bank-swap wait). Inside a pixel (its first beat
        # accepted, TLAST not yet) in_ready must be 1 on every cycle, whether in_valid is set or not.
        stall_mid_pixel = 0
        act_cycles = 0       # cycles with in_valid=1 (after init)
        first_accept = []    # cycle at which each pixel's first beat was accepted
        mism = []
        while si < len(pixels):
            await RisingEdge(d.clk)
            cyc += 1
            assert cyc < max_cycles, f"timeout: scanned {si}/{len(pixels)} pixels, beat {bi}:{ki}"
            if fire_prev:
                offered = False
                ki += 1
                if ki == len(pixels[bi].beats):
                    ki = 0
                    bi += 1
            if bi < len(pixels) and not offered:
                offered = rng.random() < p_valid
            if offered:
                px = pixels[bi]
                ph, b = px.beats[ki]
                last = ki == len(px.beats) - 1
                d.in_valid.value = 1
                d.in_photon.value = ph
                d.in_bin.value = b if ph else rng.randrange(self.B_P)
                d.in_last.value = int(last)
                d.in_l.value = px.l if last else rng.randrange(16)
                d.in_cfg.value = px.cfg if last else rng.getrandbits(self.cfg_w)
            else:
                d.in_valid.value = 0
                d.in_photon.value = rng.getrandbits(1)
                d.in_bin.value = rng.randrange(self.B_P)
                d.in_last.value = rng.getrandbits(1)
                d.in_l.value = rng.randrange(16)
                d.in_cfg.value = rng.getrandbits(self.cfg_w)
            rdy = ready_fn(cyc) if ready_fn else (rng.random() < p_ready)
            d.sc_ready.value = int(rdy)
            await ReadOnly()
            iv = int(d.in_valid.value)
            ir = int(d.in_ready.value)
            if ki != 0 and not ir:
                stall_mid_pixel += 1
                assert False, f"pixel {bi}: in_ready=0 inside the pixel (beat {ki}, cycle {cyc})"

            fire_prev = bool(iv and ir)
            if iv:
                act_cycles += 1
                if ir:
                    accepted += 1
                    if ki == 0:
                        first_accept.append(cyc)
                else:
                    blocked += 1
                    if ki != 0:
                        blocked_nonfirst += 1
            if int(d.sat_pulse.value):
                sat_pulses += 1
            if int(d.sc_valid.value) and rdy:
                data = d.sc_data.value.to_unsigned()
                first = int(d.sc_first.value)
                lastf = int(d.sc_last.value)
                meta = (d.sc_pc.value.to_unsigned(), d.sc_cfg.value.to_unsigned(),
                        d.sc_l.value.to_unsigned())
                assert first == (len(cur) == 0), f"pixel {si}: sc_first wrong at bin {len(cur)}"
                if cur_meta is None:
                    cur_meta = meta
                assert meta == cur_meta, f"pixel {si}: sc_pc/cfg/l changed during scan"
                cur.append(data)
                assert si < len(refs), "scan of a pixel that was never sent"
                r = refs[si]
                assert len(cur) <= len(r["hc"]), f"pixel {si}: scan longer than 1<<L"
                if lastf:
                    assert len(cur) == len(r["hc"]), \
                        f"pixel {si}: sc_last after {len(cur)} bins, expected {len(r['hc'])}"
                    if cur != r["hc"]:
                        bad = [(i, a, b) for i, (a, b) in enumerate(zip(cur, r["hc"])) if a != b]
                        mism.append((si, bad[:8]))
                    assert cur == r["hc"], f"pixel {si}: histogram mismatch (bin,got,exp) {bad[:8]}"
                    assert cur_meta[0] == r["pc"], f"pixel {si}: sc_pc {cur_meta[0]} != {r['pc']}"
                    assert cur_meta[1] == r["cfg"], f"pixel {si}: sc_cfg mismatch"
                    assert cur_meta[2] == r["l"], f"pixel {si}: sc_l {cur_meta[2]} != {r['l']}"
                    if not r["saturated"]:
                        assert sum(cur) == r["n"], f"pixel {si}: sum(bins) != photons"
                    cur, cur_meta = [], None
                    si += 1
                else:
                    assert len(cur) < len(r["hc"]), f"pixel {si}: missing sc_last"
        # drain a few cycles: no stray scan beats / sat pulses
        await RisingEdge(d.clk)
        d.in_valid.value = 0
        d.sc_ready.value = 1
        for _ in range(8):
            await ReadOnly()
            assert int(d.sc_valid.value) == 0, "spurious scan beat after the last pixel"
            if int(d.sat_pulse.value):
                sat_pulses += 1
            await RisingEdge(d.clk)
        exp_sat = sum(r["sat_hits"] for r in refs)
        assert sat_pulses == exp_sat, f"sat_pulse count {sat_pulses} != expected {exp_sat}"
        assert bi == len(pixels) and accepted == total_beats
        assert blocked_nonfirst == 0, f"in_ready dropped on {blocked_nonfirst} non-first beats"
        periods = [b - a for a, b in zip(first_accept, first_accept[1:])]
        if check_period:
            for i, per in enumerate(periods):
                L = refs[i]["l"]
                lim = max(len(pixels[i].beats), (1 << L) + 16)
                assert per <= lim, f"pixel {i}: period {per} > {lim}"
        assert stall_mid_pixel == 0
        # throughput while not blocked by a legitimate (first-beat) swap wait: valid cycles that are
        # not first-beat waits must all accept; a mid-pixel stall would make this < 1.0
        blocked_first = blocked - blocked_nonfirst
        unblocked = act_cycles - blocked_first
        return dict(cycles=cyc, beats=accepted, pixels=len(pixels), blocked_cycles=blocked,
                    blocked_first=blocked_first, blocked_nonfirst=blocked_nonfirst,
                    stall_mid_pixel=stall_mid_pixel, valid_cycles=act_cycles,
                    throughput_unblocked=(accepted / unblocked) if unblocked else None,
                    utilisation=accepted / cyc, sat_pulses=sat_pulses,
                    photons=sum(r["n"] for r in refs),
                    max_period_overhead=max((p - max(len(pixels[i].beats), 1 << refs[i]["l"])
                                             for i, p in enumerate(periods)), default=None))
