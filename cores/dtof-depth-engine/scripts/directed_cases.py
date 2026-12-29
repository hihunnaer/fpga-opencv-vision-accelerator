#!/usr/bin/env python3
"""Directed (corner-case) stimulus for the dtof_top regression.

Writes build/directed/<case>.{evt,regs,exp,hexp} (golden = golden/dtof_ref.py, LOG2B_P = 10) and
build/directed/manifest.json. Case list: see CASES at the bottom (each entry documents its intent).

usage: scripts/directed_cases.py [--out build/directed] [--only name,...]
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "golden"))
import dtof_ref  # noqa: E402

A = dtof_ref.ADDR
HP, TL, SF = 1 << 15, 1 << 14, 1 << 13


class Stream:
    """Builds an event stream (list of u16 words) and a register-write schedule."""

    def __init__(self):
        self.w: list[int] = []
        self.regs: list[tuple[int, int, int]] = []
        self.frame = -1                       # index of the last SOF emitted

    # register writes that take effect at the *next* SOF
    def set(self, name_or_addr, value):
        addr = A[name_or_addr] if isinstance(name_or_addr, str) else name_or_addr
        self.regs.append((self.frame + 1, addr, value & 0xFFFFFFFF))

    def pixel(self, tdcs=(), sof=False, tail_empty=False, sof_beat=None):
        """One pixel: a beat per photon (tdc list), TLAST on the last beat.
        tail_empty: append a has_photon=0 beat carrying TLAST. sof_beat: put SOF on that beat index
        (non-first -> ignored by the hardware, sets ERR_FLAGS.bit2)."""
        beats = [HP | (int(t) & 0x3FF) for t in tdcs]
        if tail_empty or not beats:
            beats.append(0)
        beats[-1] |= TL
        if sof:
            beats[0] |= SF
            self.frame += 1
        if sof_beat is not None:
            beats[sof_beat] |= SF
        self.w.extend(beats)

    def frame_px(self, pixels, **kw):
        """pixels: list of tdc-lists; first one carries SOF."""
        for i, t in enumerate(pixels):
            self.pixel(t, sof=(i == 0), **kw)


def tdc_of_bin(b, L):
    """A TDC code that falls in bin b at LOG2B = L (centre of the bin)."""
    sh = 10 - L
    return (b << sh) + ((1 << sh) >> 1)


def peak_tdcs(rng, L, centre, n_sig, n_bg, sigma=1.2):
    B = 1 << L
    sig = np.clip(np.round(rng.normal(centre, sigma, n_sig)), 0, B - 1).astype(int)
    bg = rng.integers(0, B, n_bg)
    bins = np.concatenate([sig, bg])
    rng.shuffle(bins)
    sh = 10 - L
    return [(int(b) << sh) | int(rng.integers(0, 1 << sh)) if sh else int(b) for b in bins]


# ------------------------------------------------------------------------------------ cases
def c_peaks_edges():
    """Peaks at bins 0, 1, B-2, B-1 (and middle) for L = 4, 6, 10."""
    s = Stream()
    for L in (4, 6, 10):
        B = 1 << L
        s.set("LOG2B", L); s.set("W", 5); s.set("H", 1); s.set("T_DET", 10)
        px = []
        for b in (0, 1, B - 2, B - 1, B // 2):
            px.append([tdc_of_bin(b, L)] * 40 + [tdc_of_bin(max(b - 1, 0), L)] * 7
                      + [tdc_of_bin(min(b + 1, B - 1), L)] * 13)
        s.frame_px(px)
    return s


def c_ties_flat():
    """Exact ties (two equal separated peaks -> first wins), flat tops (y0 == y[+1]), plateau."""
    s = Stream()
    L = 6
    s.set("LOG2B", L); s.set("W", 6); s.set("H", 1)
    px = [
        [tdc_of_bin(10, L)] * 30 + [tdc_of_bin(40, L)] * 30,          # two equal peaks
        [tdc_of_bin(40, L)] * 30 + [tdc_of_bin(10, L)] * 30,          # same, other photon order
        [tdc_of_bin(20, L)] * 25 + [tdc_of_bin(21, L)] * 25,          # flat top: y0 == y[+1]
        [tdc_of_bin(b, L) for b in range(16, 32)] * 3,                 # plateau of 16 bins
        [tdc_of_bin(b, L) for b in range(64)] * 2,                     # uniform (zero-padded edges)
        [tdc_of_bin(0, L)] * 9 + [tdc_of_bin(63, L)] * 9,              # equal at both edges
    ]
    s.frame_px(px)
    return s


def c_empty_den0():
    """Empty pixels (den == 0, k = 0), single photons, has_photon=0 beats, den==0 with photons."""
    s = Stream()
    s.set("LOG2B", 5); s.set("W", 4); s.set("H", 2); s.set("T_DET", 0)
    px = [[], [], [tdc_of_bin(7, 5)], [],
          [tdc_of_bin(0, 5)], [tdc_of_bin(31, 5)], [], [tdc_of_bin(3, 5)] * 2]
    s.frame_px(px)
    s.set("TAPS", 0x00000001)          # h0 only: single-photon pixel -> y0=1, ym1=yp1=0
    s.frame_px([[tdc_of_bin(4, 5)], [], [tdc_of_bin(4, 5)] * 3, [], [], [], [], []])
    s.set("TAPS", 0)                   # all taps 0: y == 0 everywhere -> den == 0
    s.frame_px([[tdc_of_bin(4, 5)] * 5] * 8)
    return s


def c_saturation():
    """> 65,535 hits in one bin (16-bit saturation, CNT_SAT), neighbours not saturated."""
    s = Stream()
    L = 4
    s.set("LOG2B", L); s.set("W", 2); s.set("H", 1); s.set("DBG_PIXEL", 0)
    s.frame_px([[tdc_of_bin(5, L)] * 70000 + [tdc_of_bin(6, L)] * 100 + [tdc_of_bin(4, L)] * 300,
                [tdc_of_bin(9, L)] * 65535 + [tdc_of_bin(9, L)]])
    return s


def c_pc_sat():
    """> 2^20 photons in a pixel (20-bit PC saturation in the background term)."""
    s = Stream()
    L = 4
    s.set("LOG2B", L); s.set("W", 1); s.set("H", 1)
    rng = np.random.default_rng(7)
    t = list(rng.integers(0, 1024, (1 << 20) + 4000))
    s.frame_px([t])
    s.frame_px([[tdc_of_bin(3, L)] * 100])
    return s


def c_rmw_patterns():
    """1 photon/clk alternating bins, adjacent bins, same bin (RMW distance-1/2 hazards)."""
    s = Stream()
    L = 10
    s.set("LOG2B", L); s.set("W", 6); s.set("H", 1); s.set("DBG_PIXEL", 0)
    a, b = 300, 301
    px = [
        [a, b] * 500,                          # alternating adjacent bins
        [a, 700] * 500,                        # alternating far bins
        [a, a, b] * 300,                       # distance-2 hazards
        [a] * 1000,                            # same bin every clk
        [a, b, a + 2, a, b, a + 2] * 150,
        [a, a, b, b] * 200,
    ]
    for i, p in enumerate(px):
        s.pixel(p, sof=(i == 0))
    # same with the debug pixel on each one (hist dump shows the counts)
    for d in range(6):
        s.set("DBG_PIXEL", d)
        s.frame_px(px)
    return s


def c_frame_1x1():
    """1x1 frames back to back, different registers each frame."""
    s = Stream()
    rng = np.random.default_rng(11)
    for f in range(12):
        s.set("W", 1); s.set("H", 1); s.set("LOG2B", 4 + f % 7)
        s.set("DBG_PIXEL", 0 if f % 2 else 1)
        if f == 6:
            s.set(0x54, 1)              # CNT_CLR mid-run (harness skips counter read-back checks)
        L = 4 + f % 7
        s.frame_px([peak_tdcs(rng, L, rng.integers(0, 1 << L), 60, 30)])
    return s


def c_max_w():
    """Maximum width W=4095, H=1 at LOG2B=4 (sparse photons, mostly 1-beat pixels)."""
    s = Stream()
    s.set("W", 4095); s.set("H", 1); s.set("LOG2B", 4); s.set("DBG_PIXEL", 4094)
    rng = np.random.default_rng(3)
    px = [list(rng.integers(0, 1024, int(rng.integers(0, 4)))) for _ in range(4095)]
    s.frame_px(px)
    s.frame_px(px[:10])
    return s


def c_max_h():
    """Maximum height W=1, H=4095 at LOG2B=4."""
    s = Stream()
    s.set("W", 1); s.set("H", 4095); s.set("LOG2B", 4); s.set("DBG_PIXEL", 4094)
    rng = np.random.default_rng(4)
    px = [list(rng.integers(0, 1024, int(rng.integers(0, 4)))) for _ in range(4095)]
    s.frame_px(px)
    return s


def c_log2b_sweep():
    """LOG2B = 4..10 changes between frames (also out-of-range values 0, 3, 11, 15 -> clamped)."""
    s = Stream()
    rng = np.random.default_rng(5)
    for L_reg in (4, 5, 6, 7, 8, 9, 10, 0, 3, 11, 15, 7, 4):
        L = min(max(L_reg, 4), 10)
        s.set("LOG2B", L_reg); s.set("W", 3); s.set("H", 2); s.set("DBG_PIXEL", int(rng.integers(0, 7)))
        s.set("T_DET", 50)
        px = [peak_tdcs(rng, L, int(rng.integers(0, 1 << L)), 80, 40) for _ in range(6)]
        s.frame_px(px)
    return s


def c_shadow_midstream():
    """Register changes every frame (all config registers); writes land while the previous frame
    streams and must take effect exactly at the next SOF."""
    s = Stream()
    rng = np.random.default_rng(6)
    for f in range(8):
        L = int(rng.integers(4, 11))
        s.set("LOG2B", L); s.set("W", int(rng.integers(1, 5))); s.set("H", int(rng.integers(1, 3)))
        s.set("TAPS", int(rng.integers(0, 1 << 32))); s.set("T_DET", int(rng.integers(0, 3000)))
        s.set("MM_PER_BIN", int(rng.integers(0, 1 << 16))); s.set("OFFSET_MM", int(rng.integers(0, 1 << 16)))
        s.set("CONF_SHIFT", int(rng.integers(0, 32))); s.set("DBG_PIXEL", int(rng.integers(0, 4)))
        n = 9
        px = [peak_tdcs(rng, L, int(rng.integers(0, 1 << L)), int(rng.integers(0, 200)), int(rng.integers(0, 100)))
              for _ in range(n)]
        s.frame_px(px)
    return s


def c_back_to_back():
    """Back-to-back short pixels (1..3 beats): throughput limited by the scan, swap back-pressure."""
    s = Stream()
    rng = np.random.default_rng(8)
    s.set("LOG2B", 10); s.set("W", 16); s.set("H", 2); s.set("DBG_PIXEL", 17)
    s.frame_px([list(rng.integers(0, 1024, int(rng.integers(0, 4)))) for _ in range(32)])
    s.set("LOG2B", 4)
    s.frame_px([list(rng.integers(0, 1024, int(rng.integers(0, 3)))) for _ in range(32)])
    return s


def c_extreme_regs():
    """MM = 0xFFFF, OFFSET extremes (+32767, -32768, -1), CONF_SHIFT 0 and 31, T_DET 0 and 0xFFFFFFFF,
    taps 0 and 255, W/H = 0 (-> 1) and 0xFFF/0xFFFFFFFF masks."""
    s = Stream()
    rng = np.random.default_rng(9)
    combos = [
        dict(MM_PER_BIN=0xFFFF, OFFSET_MM=0x7FFF, CONF_SHIFT=0, T_DET=0, TAPS=0xFFFFFFFF),
        dict(MM_PER_BIN=0xFFFF, OFFSET_MM=0x8000, CONF_SHIFT=31, T_DET=0xFFFFFFFF, TAPS=0xFFFFFFFF),
        dict(MM_PER_BIN=0, OFFSET_MM=0xFFFF, CONF_SHIFT=0, T_DET=0, TAPS=0x000000FF),
        dict(MM_PER_BIN=0xFFFF, OFFSET_MM=0x0000, CONF_SHIFT=1, T_DET=1, TAPS=0xFF000000),
        dict(MM_PER_BIN=1, OFFSET_MM=0x8000, CONF_SHIFT=5, T_DET=0x7FFFFFF, TAPS=0x00FF00FF),
        dict(MM_PER_BIN=0xFFFF, OFFSET_MM=0x7FFF, CONF_SHIFT=0, T_DET=0, TAPS=0, W=0, H=0),
        dict(MM_PER_BIN=0xFFFF, OFFSET_MM=0x8001, CONF_SHIFT=31, T_DET=0, TAPS=0xFFFFFFFF, W=0xFFFFF003,
             H=0x1001),
    ]
    s.set(0x00, 0x12345678); s.set(0x2C, 0xFFFFFFFF); s.set(0x3C, 1); s.set(0x5C, 1); s.set(0x40, 7)  # ignored
    for c in combos:
        L = 10 if rng.integers(0, 2) else 6
        s.set("LOG2B", L)
        if "W" not in c:
            s.set("W", 4); s.set("H", 1)
        for k, v in c.items():
            s.set(k, v)
        px = [peak_tdcs(rng, L, (1 << L) - 1, 3000, 50), peak_tdcs(rng, L, 0, 3000, 50),
              peak_tdcs(rng, L, (1 << L) // 3, 5000, 4000), [tdc_of_bin(0, L)] * 2000 + [tdc_of_bin(1, L)] * 1999]
        s.frame_px(px)
    return s


def c_tlast_empty_tail():
    """TLAST on a has_photon=0 beat after photons; SOF on a has_photon=0 beat."""
    s = Stream()
    L = 6
    s.set("LOG2B", L); s.set("W", 3); s.set("H", 2)
    s.pixel([], sof=True)
    s.pixel([tdc_of_bin(9, L)] * 20, tail_empty=True)
    s.pixel([tdc_of_bin(33, L)] * 5 + [tdc_of_bin(34, L)] * 7, tail_empty=True)
    w0 = len(s.w)
    s.pixel([tdc_of_bin(50, L)] * 4)
    s.w[w0] &= ~HP                      # first beat of this pixel: has_photon=0 (no photon)
    s.pixel([tdc_of_bin(1, L)] * 3, tail_empty=True)
    s.pixel([], tail_empty=True)
    return s


def c_sof_nonfirst():
    """SOF on a non-first beat (ignored, ERR_FLAGS.bit2), plus pre-SOF pixels after reset."""
    s = Stream()
    L = 10
    rng = np.random.default_rng(10)
    # pixels before the first SOF use the reset registers (W=32,H=24,LOG2B=10)
    for _ in range(3):
        s.pixel(peak_tdcs(rng, L, 500, 100, 20))
    s.set("LOG2B", 5); s.set("W", 2); s.set("H", 2); s.set("DBG_PIXEL", 1)
    s.pixel(peak_tdcs(rng, 5, 10, 50, 10), sof=True)
    s.pixel(peak_tdcs(rng, 5, 12, 50, 10), sof_beat=5)       # ignored SOF
    s.pixel(peak_tdcs(rng, 5, 14, 50, 10), sof_beat=49)
    s.pixel(peak_tdcs(rng, 5, 16, 50, 10))
    s.set("LOG2B", 7)
    s.pixel(peak_tdcs(rng, 7, 3, 50, 10), sof=True)
    s.pixel([], sof=True)                                     # 1-beat pixel carrying SOF
    return s


def c_error_frames():
    """Short frames (fewer than W*H pixels) and overruns (more pixels than W*H)."""
    s = Stream()
    rng = np.random.default_rng(12)
    s.set("LOG2B", 4); s.set("W", 3); s.set("H", 2); s.set("DBG_PIXEL", 7)
    s.frame_px([peak_tdcs(rng, 4, 5, 30, 5) for _ in range(4)])     # short
    s.frame_px([peak_tdcs(rng, 4, 5, 30, 5) for _ in range(9)])     # overrun (raster 7 dumped)
    s.frame_px([peak_tdcs(rng, 4, 5, 30, 5) for _ in range(6)])     # exact
    return s


def c_throughput():
    """1 photon/clk stress: long pixels (accumulation > scan) -> s_axis_evt never stalls on a
    non-first beat; measured accepted/cycles while not blocked must be 1.0."""
    s = Stream()
    rng = np.random.default_rng(13)
    s.set("LOG2B", 10); s.set("W", 8); s.set("H", 1)
    s.frame_px([peak_tdcs(rng, 10, int(rng.integers(0, 1024)), 1500, 1500) for _ in range(8)])
    s.set("LOG2B", 4)
    s.frame_px([peak_tdcs(rng, 4, int(rng.integers(0, 16)), 40, 40) for _ in range(8)])
    return s


def c_sof_onebeat():
    """One-beat SOF pixels (SOF beat == TLAST beat) must use the NEW (staging) registers (spec §2):
    W, H, LOG2B, TAPS, T_DET, MM, OFF, CS and DBG_PIXEL all change at a one-beat SOF pixel."""
    s = Stream()
    rng = np.random.default_rng(14)
    # frame 0: W=4, H=2, L=6, default taps/T_DET/MM/OFF/CS, DBG=0, multi-beat pixels
    s.set("LOG2B", 6); s.set("W", 4); s.set("H", 2); s.set("DBG_PIXEL", 0)
    s.frame_px([peak_tdcs(rng, 6, int(rng.integers(3, 60)), 60, 10) for _ in range(8)])
    # frame 1: a single one-beat pixel with a photon; every config register changes. Mutants that
    # use the old (active) value on this beat: W -> TLAST 0, H -> frame not full (short-frame flag
    # at the next SOF), L -> other bin/B, TAPS/MM/OFF/CS -> depth/conf, T_DET=0 -> valid,
    # DBG 0 -> 1 -> spurious histogram dump.
    s.set("W", 1); s.set("H", 1); s.set("LOG2B", 8); s.set("TAPS", 0x01020304); s.set("T_DET", 0)
    s.set("MM_PER_BIN", 3000); s.set("OFFSET_MM", 500); s.set("CONF_SHIFT", 0); s.set("DBG_PIXEL", 1)
    s.pixel([333], sof=True)
    # frame 2: SOF pixel is an empty one-beat pixel (no photon), W=3 H=2 L=4, DBG back to 0
    s.set("W", 3); s.set("H", 2); s.set("LOG2B", 4); s.set("TAPS", 0xFF10FF20); s.set("T_DET", 7)
    s.set("MM_PER_BIN", 5000); s.set("OFFSET_MM", 1234); s.set("CONF_SHIFT", 3); s.set("DBG_PIXEL", 0)
    s.pixel([], sof=True)
    for _ in range(5):
        s.pixel(peak_tdcs(rng, 4, int(rng.integers(0, 16)), 30, 5))
    # frame 3: one-beat SOF pixel with a photon inside a wider frame, then multi-beat pixels
    s.set("W", 2); s.set("H", 2); s.set("LOG2B", 10); s.set("TAPS", 0x00000080); s.set("T_DET", 1)
    s.set("MM_PER_BIN", 0xFFFF); s.set("OFFSET_MM", 0xFF00); s.set("CONF_SHIFT", 1); s.set("DBG_PIXEL", 2)
    s.pixel([1000], sof=True)
    for _ in range(3):
        s.pixel(peak_tdcs(rng, 10, int(rng.integers(0, 1024)), 40, 5))
    # frame 4: closes frame 3 (short-frame check) with a multi-beat SOF pixel
    s.set("W", 1); s.set("H", 1)
    s.frame_px([peak_tdcs(rng, 10, 512, 40, 5)])
    return s


def c_unaligned_addr():
    """Unaligned AXI-Lite write addresses (addr[1:0] != 0, and bits above [7:0]) hit the containing
    word (spec §2: word-addressed, only addr[7:2] decoded)."""
    s = Stream()
    rng = np.random.default_rng(15)
    regs = [(0x0A, 3), (0x0F, 2), (0x11, 6), (0x17, 0x05214080), (0x19, 100), (0x1E, 7000),
            (0x21, 0xFFF0), (0x27, 2), (0x2B, 4), (0x2D, 0xFFFFFFFF), (0x3F, 0xFFFFFFFF)]
    for a, v in regs:
        s.set(a, v)
    s.frame_px([peak_tdcs(rng, 6, int(rng.integers(0, 64)), 80, 20) for _ in range(6)])
    # second frame: addresses with bits above the 8-bit bus (masked) and other misalignments
    for a, v in [(0x109, 2), (0x20D, 3), (0x312, 9), (0x01B, 0x0300), (0x1FF, 0)]:
        s.set(a, v)
    s.frame_px([peak_tdcs(rng, 9, int(rng.integers(0, 512)), 80, 20) for _ in range(6)])
    return s


def c_tdet_high():
    """T_DET compare above bit 26: T_DET = diff-1 / diff for a pixel with diff > 2^26, and
    T_DET = 0x8000_0005 / 0x0800_0005 (upper bits set, low 27 bits small -> never valid)."""
    L = 10
    big = [tdc_of_bin(b, L) for b in range(500, 505)] * 65535
    small = [tdc_of_bin(300, L)] * 200 + [tdc_of_bin(301, L)] * 40
    probe = Stream()
    probe.set("LOG2B", L); probe.set("W", 1); probe.set("H", 1); probe.set("TAPS", 0xFFFFFFFF)
    probe.frame_px([big])
    writes = {}
    for fi, a, v in probe.regs:
        writes.setdefault(fi, []).append((a, v))
    det = dtof_ref.run(np.array(probe.w, dtype="<u2"), writes, 10, keep_detail=True)
    diff = int(det.detail[0]["diff"][0])
    assert diff > (1 << 26), diff
    s = Stream()
    s.set("LOG2B", L); s.set("W", 1); s.set("H", 1); s.set("TAPS", 0xFFFFFFFF); s.set("CONF_SHIFT", 20)
    for t, px in ((diff - 1, big), (diff, big), (0x80000005, small), (0x08000005, small),
                  (0x04000005, small), (0xFFFFFFFF, small), (5, small)):
        s.set("T_DET", t)
        s.frame_px([px])
    return s


def c_random(seed, frames, wmax, hmax, Ls=(10,), regs_random=False):
    def f():
        s = Stream()
        rng = np.random.default_rng(seed)
        for _ in range(frames):
            L = int(rng.choice(Ls))
            W, H = int(rng.integers(1, wmax + 1)), int(rng.integers(1, hmax + 1))
            s.set("LOG2B", L); s.set("W", W); s.set("H", H)
            s.set("DBG_PIXEL", int(rng.integers(0, W * H + 1)))
            if regs_random:
                s.set("TAPS", int(rng.integers(0, 1 << 32))); s.set("T_DET", int(rng.integers(0, 5000)))
                s.set("MM_PER_BIN", int(rng.integers(0, 1 << 16))); s.set("OFFSET_MM", int(rng.integers(0, 1 << 16)))
                s.set("CONF_SHIFT", int(rng.integers(0, 16)))
            else:
                s.set("T_DET", 300)
            px = []
            for _p in range(W * H):
                if rng.random() < 0.1:
                    px.append([])
                else:
                    px.append(peak_tdcs(rng, L, int(rng.integers(0, 1 << L)), int(rng.integers(0, 400)),
                                        int(rng.integers(0, 300)), sigma=float(rng.uniform(0.3, 3))))
            s.frame_px(px)
        return s
    f.__doc__ = f"random multi-pixel frames (seed {seed}, L in {Ls}, random regs={regs_random})"
    return f


# ------------------------------------------------------------------------------------ Coates (§4.2a)
def first_photon_tdcs(rng, L, n_shots, lam_s, lam_b, centre, sigma=1.0):
    """First-photon detection per shot (dead time >= window): signal Poisson(lam_s) Gaussian around
    `centre` (bins), background Poisson(lam_b) uniform; the earliest arrival of each shot is kept."""
    B = 1 << L
    out = []
    for _ in range(n_shots):
        ns, nb = rng.poisson(lam_s), rng.poisson(lam_b)
        t = np.concatenate([rng.normal(centre + 0.5, sigma, ns), rng.uniform(0, B, nb)])
        t = t[(t >= 0) & (t < B)]
        if t.size:
            b = int(t.min())
            sh = 10 - L
            out.append((b << sh) | int(rng.integers(0, 1 << sh)) if sh else b)
    return out


def coates_frame(s, L, N, px, W=1, H=1, ctrl=1, dbg=0, tdet=50):
    s.set("LOG2B", L); s.set("W", W); s.set("H", H); s.set("DBG_PIXEL", dbg); s.set("T_DET", tdet)
    s.set("CTRL", ctrl); s.set("SHOTS", N)
    s.frame_px(px)


def c_coates_corners():
    """Coates corners, one 1x1 frame per pixel (every pixel dumped on m_axis_hist): D - h = 0 inside
    the window / at bin 0 / at the last bin, more photons than N (D saturates at 0), N = 0, 1, 2,
    empty pixels, L = 4 and 10."""
    s = Stream()
    for L in (4, 10):
        B = 1 << L
        tb = lambda b: tdc_of_bin(b, L)  # noqa: E731
        coates_frame(s, L, 5, [[tb(0), tb(0), tb(1), tb(3), tb(3)]])           # D: 5,3,2,2 -> 0 at bin 3
        coates_frame(s, L, 5, [[tb(2)] * 3 + [tb(5)] * 2 + [tb(9)] * 3])       # 8 photons > N = 5
        coates_frame(s, L, 3, [[tb(0)] * 3])                                    # h = D at bin 0
        coates_frame(s, L, 1, [[tb(B - 1)]])                                    # D - h = 0 at the last bin
        coates_frame(s, L, 2, [[tb(B - 1)] * 2 + [tb(B - 2)]])                  # > N, tail at the edge
        coates_frame(s, L, 1, [[]])                                             # empty, N = 1
        coates_frame(s, L, 0, [[tb(3)] * 4])                                    # N = 0: everything 0
        coates_frame(s, L, 2, [[tb(7)]])                                        # one photon, N = 2
        coates_frame(s, L, 65535, [[]])                                         # empty, N max
    # lam >= 8 (bit 19 of lam) without C saturating: D - h = 0 with D >= 1490 and N < 8192
    coates_frame(s, 10, 2000, [[tdc_of_bin(7, 10)] * 2000])
    coates_frame(s, 10, 6000, [[tdc_of_bin(300, 10)] * 1000 + [tdc_of_bin(301, 10)] * 5000])
    return s


def c_coates_shots():
    """N = 2^k - 1, 2^k, 2^k + 1 (k = 0..15) and 65535, random first-photon-like pixels with up to
    min(N, 1500) photons (and some > N), L = 4 / 6 / 10, every pixel dumped."""
    s = Stream()
    rng = np.random.default_rng(31)
    Ns = sorted({max(0, min(65535, (1 << k) + d)) for k in range(17) for d in (-1, 0, 1)})
    for i, N in enumerate(Ns):
        L = (4, 6, 10)[i % 3]
        B = 1 << L
        n = int(min(N, 1500))
        if i % 5 == 4:
            n = int(min(N + 3 + N // 4, 1500))
        lam = float(rng.uniform(0.05, 3.0))
        px = first_photon_tdcs(rng, L, max(n, 0), lam, 0.3, rng.uniform(0, B - 1))[:n] if n else []
        coates_frame(s, L, N, [px])
    return s


def c_coates_sat():
    """Saturations with Coates: C = N*lam > 65535 (N = 65535, 50,000 photons in one bin), a 16-bit
    saturated histogram bin (70,000 photons, Hc = 65535 -> D - h = 0), N = 65535 with 1 photon;
    D swept from N down to 5 through every LNQ exponent / mantissa range (N - 5 uniform photons)."""
    s = Stream()
    L = 10
    tb = lambda b: tdc_of_bin(b, L)  # noqa: E731
    coates_frame(s, L, 65535, [[tb(400)] * 50000 + [tb(401)] * 2000 + [tb(399)] * 2000])
    coates_frame(s, L, 65535, [[tb(5)] * 70000 + [tb(6)] * 10])
    coates_frame(s, L, 65535, [[tb(700)]])
    coates_frame(s, 4, 60000, [[tdc_of_bin(3, 4)] * 30000 + [tdc_of_bin(4, 4)] * 29999 + [tdc_of_bin(9, 4)]])
    # D sweeps through every exponent range down to a few shots: N - 5 photons spread over all bins
    rng = np.random.default_rng(34)
    for N, L in ((3000, 10), (65535, 10), (700, 6)):
        coates_frame(s, L, N, [[int(x) for x in rng.integers(0, 1024, N - 5)]])
    return s


def c_coates_toggle():
    """Coates enabled / disabled and SHOTS changed at SOF between frames, including one-beat SOF
    pixels (the SOF beat itself already uses the new CTRL / SHOTS) and back-to-back L = 4 pixels
    (16-bin scans: the coates_unit pipeline holds the previous pixel's tail while the next starts)."""
    s = Stream()
    rng = np.random.default_rng(32)
    plan = [(1, 4, 900), (0, 4, 900), (1, 4, 37), (1, 10, 1000), (0, 10, 1000), (1, 4, 5000),
            (0, 4, 1), (1, 4, 1), (1, 6, 300), (0, 6, 300), (1, 4, 2000), (1, 4, 3),
            (0, 4, 0), (1, 4, 0), (0, 4, 0)]
    for f, (ctrl, L, N) in enumerate(plan):
        B = 1 << L
        W, H = 4, 2
        s.set("LOG2B", L); s.set("W", W); s.set("H", H); s.set("DBG_PIXEL", int(rng.integers(0, W * H)))
        s.set("T_DET", 30); s.set("CTRL", ctrl); s.set("SHOTS", N)
        px = []
        for p in range(W * H):
            if p == 0 and N == 0:
                # one-beat SOF pixel with one photon, N = 0: C = 0 with Coates, 1 without, so the
                # CTRL value of the new frame must already apply to the SOF beat itself
                px.append([tdc_of_bin(5, L)])
            elif p == 0 and f % 2 == 1:
                px.append([])                                   # one-beat SOF pixel
            elif rng.random() < 0.3:
                px.append([int(x) for x in rng.integers(0, 1024, int(rng.integers(1, 3)))])
            else:
                px.append(first_photon_tdcs(rng, L, min(N, 400), float(rng.uniform(0.1, 4)), 0.2,
                                            rng.uniform(0, B - 1)))
        s.frame_px(px)
    return s


def c_coates_rand():
    """Random frames with random CTRL / SHOTS / LOG2B / taps / scaling registers and first-photon
    pixels (pile-up lam_s up to 8); W*H <= 6, DBG random."""
    s = Stream()
    rng = np.random.default_rng(33)
    for _ in range(14):
        L = int(rng.choice((4, 5, 7, 8, 10)))
        B = 1 << L
        W, H = int(rng.integers(1, 4)), int(rng.integers(1, 3))
        N = int(rng.choice((int(rng.integers(0, 64)), int(rng.integers(64, 3000)), int(rng.integers(3000, 65536)))))
        s.set("LOG2B", L); s.set("W", W); s.set("H", H); s.set("DBG_PIXEL", int(rng.integers(0, W * H)))
        s.set("TAPS", int(rng.integers(0, 1 << 32))); s.set("T_DET", int(rng.integers(0, 20000)))
        s.set("MM_PER_BIN", int(rng.integers(0, 1 << 16))); s.set("OFFSET_MM", int(rng.integers(0, 1 << 16)))
        s.set("CONF_SHIFT", int(rng.integers(0, 20)))
        s.set("CTRL", int(rng.random() < 0.8) | (int(rng.integers(0, 1 << 31)) << 1)); s.set("SHOTS", N | (int(rng.integers(0, 1 << 16)) << 16))
        px = [first_photon_tdcs(rng, L, min(N, 1200), float(rng.uniform(0, 8)), float(rng.uniform(0, 2)),
                                rng.uniform(0, B - 1), float(rng.uniform(0.5, 2))) for _ in range(W * H)]
        s.frame_px(px)
    return s


# ------------------------------------------------------------------------------------ Fourier mode
# (CTRL.bit1, spec §4.F). In the default build (FOURIER_P = 0) CTRL.bit1 is not implemented, so the
# same streams are plain histogram-mode tests there; the FOURIER_P = 1 regression generates their
# golden with fourier_p = 1 (scripts/directed_cases.py --fourier-p 1).
def fourier_frame(s, L, px, W=1, H=1, ctrl=2, tdet=0, cs=13, mm=9600, off=19, dbg=0):
    s.set("LOG2B", L); s.set("W", W); s.set("H", H); s.set("DBG_PIXEL", dbg); s.set("T_DET", tdet)
    s.set("CTRL", ctrl); s.set("CONF_SHIFT", cs); s.set("MM_PER_BIN", mm); s.set("OFFSET_MM", off)
    s.frame_px(px)


def fourier_y0(tdcs, L):
    """Golden Y = y0 >> 15 (detection statistic at the decoded peak) of one pixel, to place T_DET
    exactly at the boundary."""
    t = np.array([int(x) for x in tdcs], dtype=np.int64)
    if t.size == 0:
        return 0
    bins = t >> (10 - L)
    C, S, n = dtof_ref.fourier_coefs(np.zeros(t.size, np.int64), bins, 1, L)
    e = dtof_ref.Eff(1, 1, L, (0, 0, 0, 0), 0, 9600, 19, 8, 0, 0, 0, 1)
    return int(dtof_ref.fourier_decode(C, S, n, e)["y0"][0]) >> 15


def c_fourier_corners():
    """Fourier mode corners at L = 4..10: empty pixel, one photon at bin 0 / B-1 (circular
    neighbours), two equal peaks (first-maximum ties), Y == T_DET (invalid) vs T_DET - 1 (valid),
    T_DET bit 31, conf saturation / CS = 0 / 31, MM / OFF extremes (clamp to 0 and 65535), and the
    accumulator envelope: 8192 photons in one bin (max |C_k| = 8192 * 1023, valid) vs 8193 photons
    (overflow rule: word = 0) and 9000 photons spread over phases (wrapped sums, word = 0), and three
    L = 4 pixels with an exact tie R(c) == R(c +- 1), i.e. |frac| = 128 (fraction clamp)."""
    s = Stream()
    rng = np.random.default_rng(41)
    for L in (10, 4, 5, 6, 7):
        B = 1 << L
        tb = lambda b: tdc_of_bin(b, L)  # noqa: E731
        fourier_frame(s, L, [[], [tb(0)], [tb(B - 1)], [tb(1)] * 3 + [tb(B // 2)] * 3,
                             [tb(B // 3)] * 5 + [tb(B // 3 + 1)] * 5], W=5)
        px = peak_tdcs(rng, L, B * 0.4, 60, 30)
        y0 = fourier_y0(px, L)
        fourier_frame(s, L, [px], tdet=y0)            # Y == T_DET: not valid
        fourier_frame(s, L, [px], tdet=y0 - 1)        # Y > T_DET: valid
    L = 10
    tb = lambda b: tdc_of_bin(b, L)  # noqa: E731
    fourier_frame(s, L, [peak_tdcs(rng, L, 700, 200, 50)], tdet=0x80000000, cs=0)
    fourier_frame(s, L, [peak_tdcs(rng, L, 300, 200, 50)], tdet=0, cs=31)
    fourier_frame(s, L, [peak_tdcs(rng, L, 1000, 300, 10)], mm=0xFFFF, off=0x7FFF)   # clamp 65535
    fourier_frame(s, L, [[tb(0)] * 21 + [tb(1023)] * 20], mm=9600, off=0x8000)      # D < 0 -> 0
    fourier_frame(s, L, [[tb(5)] * 8192])                                            # max C_k, valid
    fourier_frame(s, L, [[tb(5)] * 8193])                                            # overflow -> 0
    fourier_frame(s, L, [[int(x) for x in rng.integers(0, 1024, 9000)]])             # overflow -> 0
    fourier_frame(s, L, [[tb(512)] * 8000 + [tb(0)] * 192], tdet=5)
    fourier_frame(s, 4, [[tdc_of_bin(3, 4)] * 8192, [tdc_of_bin(9, 4)] * 8193], W=2)
    # exact ties R(c) == R(c +- 1) -> |frac| = 128 (the clamp of the §4.7 rule; found by a golden search)
    fourier_frame(s, 4, [[tdc_of_bin(b, 4) for b in bb] for bb in ([1, 2, 9, 14], [6, 7, 10, 15], [2, 3, 11, 14])],
                  W=3, tdet=5, mm=0xFFFF)   # MM max: a 1/256-bin change of frac moves depth by 1 mm
    return s


def c_fourier_ovf():
    """Fourier overflow rule far beyond the envelope (spec §4.F step 3: > 8192 photons -> word 0):
    16384 (photon counter at 2^14), 20000 and 65535 photons in one bin (coefficients wrap several
    times in the s24 accumulators; one histogram bin at its 65535 limit), 20000 photons spread over the
    window, at L = 10 and L = 4, each followed by a normal pixel (accumulators restart cleanly)."""
    s = Stream()
    rng = np.random.default_rng(45)
    for L in (10, 4):
        B = 1 << L
        nxt = peak_tdcs(rng, L, B * 0.3, 80, 20)
        for n in (16384, 20000, 65535):
            fourier_frame(s, L, [[tdc_of_bin(B // 5, L)] * n, nxt], W=2, tdet=100)
        fourier_frame(s, L, [[int(x) for x in rng.integers(0, 1024, 20000)], nxt], W=2, tdet=100)
    return s


def c_fourier_toggle():
    """CTRL changed at SOF between frames (0 / 1 / 2 / 3), one-beat SOF pixels whose result depends
    on the new CTRL (one photon: Fourier depth vs histogram depth), and back-to-back short pixels at
    L = 4 in Fourier mode, so the decoder is busy while the next pixels arrive (first-beat stalls,
    held records)."""
    s = Stream()
    rng = np.random.default_rng(42)
    plan = [(2, 4), (0, 4), (3, 4), (1, 10), (2, 10), (0, 10), (2, 5), (3, 6), (0, 4), (2, 4), (2, 8)]
    for f, (ctrl, L) in enumerate(plan):
        B = 1 << L
        W, H = 4, 3
        s.set("SHOTS", 500)
        px = []
        for p in range(W * H):
            if p == 0:
                px.append([tdc_of_bin(int(rng.integers(0, B)), L)])       # one-beat SOF pixel
            elif rng.random() < 0.4:
                px.append([int(x) for x in rng.integers(0, 1024, int(rng.integers(0, 3)))])
            else:
                px.append(first_photon_tdcs(rng, L, 200, float(rng.uniform(0.05, 2)), 0.3,
                                            rng.uniform(0, B - 1)))
        fourier_frame(s, L, px, W=W, H=H, ctrl=ctrl, tdet=int(rng.integers(0, 40000)),
                      cs=int(rng.integers(8, 16)), dbg=int(rng.integers(0, W * H)))
    return s


def c_fourier_burst():
    """Long runs of one-beat / empty pixels in Fourier mode at L = 4 and 10 (the decoder, not the
    histogram scan, limits the pixel rate: H0 busy + held record -> first-beat back-pressure), and
    with the harness's depth back-pressure (seeds 1, 2) more than 16 pixels in flight would be possible
    without the in-flight limit."""
    s = Stream()
    rng = np.random.default_rng(43)
    for L in (4, 10, 4):
        B = 1 << L
        px = []
        for p in range(48):
            r = rng.random()
            if r < 0.4:
                px.append([])
            elif r < 0.8:
                px.append([tdc_of_bin(int(rng.integers(0, B)), L)])
            else:
                px.append(peak_tdcs(rng, L, rng.uniform(0, B - 1), 20, 5))
        fourier_frame(s, L, px, W=8, H=6, tdet=3000)
    return s


def c_fourier_rand():
    """Random frames with random CTRL (both bits) / SHOTS / LOG2B / T_DET / MM / OFF / CS / DBG and
    first-photon pixels (signal 0..6 photons/shot, background 0..2), W*H <= 6."""
    s = Stream()
    rng = np.random.default_rng(44)
    for _ in range(16):
        L = int(rng.choice((4, 5, 6, 7, 8, 9, 10)))
        B = 1 << L
        W, H = int(rng.integers(1, 4)), int(rng.integers(1, 3))
        s.set("TAPS", int(rng.integers(0, 1 << 32))); s.set("SHOTS", int(rng.integers(0, 3000)))
        px = [first_photon_tdcs(rng, L, int(rng.integers(0, 900)), float(rng.uniform(0, 6)),
                                float(rng.uniform(0, 2)), rng.uniform(0, B - 1), float(rng.uniform(0.5, 2)))
              for _ in range(W * H)]
        fourier_frame(s, L, px, W=W, H=H, ctrl=int(rng.integers(0, 4)) | (int(rng.integers(0, 1 << 30)) << 2),
                      tdet=int(rng.integers(0, 1 << 23)), cs=int(rng.integers(0, 32)),
                      mm=int(rng.integers(0, 1 << 16)), off=int(rng.integers(0, 1 << 16)),
                      dbg=int(rng.integers(0, W * H)))
    return s


# ------------------------------------------------------------------ top-2 peaks / 4 bins per clock (spec §4.T, §5.T)
def t2_px(L, spec):
    """spec: list of (bin, photons) -> tdc list (photons in bin order)."""
    out = []
    for b, n in spec:
        out += [tdc_of_bin(b, L)] * n
    return out


def t2_frame(s, L, px, W=None, H=1, ctrl=4, tdet=0, taps=None, dbg=0, cs=0):
    s.set("LOG2B", L); s.set("W", W or len(px)); s.set("H", H); s.set("T_DET", tdet); s.set("CTRL", ctrl)
    s.set("CONF_SHIFT", cs); s.set("DBG_PIXEL", dbg)
    s.set("TAPS", 0x03239BFF if taps is None else taps)
    s.frame_px(px)


def c_h4_hazards():
    """Pixel-boundary RMW hazards: consecutive short pixels whose last and first photons hit the same bin
    (in-flight writes of the previous pixel's bank at the swap: bank id in the H1/H2 compare, drain before
    the scan, H5), every lane, L = 4 / 5 / 10, 1-6 photons per pixel, with and without empty tail beats."""
    s = Stream()
    rng = np.random.default_rng(314)
    for L in (4, 5, 10):
        B = 1 << L
        s.set("LOG2B", L); s.set("W", 8); s.set("H", 8); s.set("T_DET", 0)
        px = []
        b = int(rng.integers(0, B))
        for i in range(64):
            if i % 4 == 0:
                b = int(rng.integers(0, B))
            k = int(rng.integers(1, 7))
            t = [tdc_of_bin(b, L)] * k
            if i % 3 == 1:
                t = [tdc_of_bin((b + 1) % B, L)] + t
            px.append(t)
        s.frame_px(px)
    return s


def c_t2_corners():
    """Top-2 corners at L = 4, 5, 6, 10: primary / second peak in every lane of the first and last groups,
    second exactly at the guard distance 4 (both sides) and at 3 (rejected), equal peaks (ties across lanes:
    first is primary, the later one second), no second peak, shoulders only, both edges, h0-only and
    all-zero taps."""
    s = Stream()
    for L in (4, 5, 6, 10):
        B = 1 << L
        px = []
        for b in list(range(0, 8)) + list(range(B - 8, B)):          # primary in the first / last 2 groups
            px.append(t2_px(L, [(b, 20)]))                            # single peak: no second
            o = b + 4 if b + 4 < B else b - 4
            px.append(t2_px(L, sorted([(b, 20), (o, 9)])))            # second at exactly 4 bins
            o3 = b + 3 if b + 3 < B else b - 3
            px.append(t2_px(L, sorted([(b, 20), (o3, 9)])))           # at 3 bins: not a second peak
            px.append(t2_px(L, sorted([(b, 12), (o, 12)])))           # equal peaks 4 apart (tie)
        px.append(t2_px(L, [(0, 5), (B - 1, 5)]))                     # equal at both edges
        px.append(t2_px(L, [(B // 2, 30), (B // 2 + 1, 30), (B // 2 + 2, 30)]))   # broad: shoulders only
        px.append(t2_px(L, [(1, 7), (5, 7), (9, 7), (13, 7)]))        # comb of equal peaks
        px.append(t2_px(L, [(B - 3, 10), (B - 1, 20)]))                # y[B] = 0 padding matters (h3 * H[B-3])
        px.append(t2_px(L, [(B - 7, 15), (B - 3, 10), (B - 1, 20)]))   # ... and a second peak 4 bins below
        px.append(t2_px(L, [(0, 20), (2, 10), (6, 15)]))               # y[-1] = 0 padding, second at 6
        px.append([])                                                  # empty pixel
        t2_frame(s, L, px)
        t2_frame(s, L, px[:24], taps=0x000000FF)                       # h0 only: peaks at the photon bins
        t2_frame(s, L, px[:8], taps=0)                                 # y = 0: no peak, den = 0
        pad = [t2_px(L, [(B - 3, 10), (B - 1, 20)]), t2_px(L, [(B - 1, 20), (B - 3, 9), (B - 6, 25)]),
               t2_px(L, [(2, 10), (0, 20)]), t2_px(L, [(0, 9), (2, 10), (7, 30)])]
        t2_frame(s, L, pad, taps=0xC8643CFF)                           # large h3: the y[-1] / y[B] padding shows
    return s


def c_t2_toggle():
    """CTRL.bit2 toggled frame by frame (with and without Coates / Fourier bits), W changes so that TLAST
    lands on primary and second words, DBG_PIXEL inside top-2 frames, L 4 / 10."""
    s = Stream()
    rng = np.random.default_rng(311)
    for i, ctrl in enumerate((4, 0, 5, 1, 6, 4, 7, 0, 4)):
        L = (4, 10, 5, 4, 6, 10, 4, 7, 4)[i]
        B = 1 << L
        W, H = int(rng.integers(1, 5)), int(rng.integers(1, 3))
        px = [t2_px(L, sorted({int(rng.integers(0, B)): int(rng.integers(1, 30)) for _ in range(3)}.items()))
              for _ in range(W * H)]
        t2_frame(s, L, px, W=W, H=H, ctrl=ctrl, tdet=int(rng.integers(0, 3000)), dbg=int(rng.integers(0, W * H)),
                 cs=int(rng.integers(0, 8)))
        s.set("SHOTS", 200)
    return s


def c_t2_short():
    """Back-to-back short pixels with top-2 on at L = 4 (4 groups per scan): output-FIFO credit for two words
    per pixel, every pixel 1-3 beats; with handshake seeds 1/2 the output stalls fill the FIFO."""
    s = Stream()
    rng = np.random.default_rng(312)
    for L in (4, 4, 5):
        px = [[tdc_of_bin(int(rng.integers(0, 1 << L)), L) for _ in range(int(rng.integers(0, 4)))]
              for _ in range(96)]
        t2_frame(s, L, px, W=8, H=12, ctrl=4 if L == 4 else 0)
    return s


def c_t2_rand():
    """Random multi-peak pixels (1-5 Gaussian peaks + background), random L 4..10, taps, T_DET, CS, MM,
    OFF, DBG_PIXEL and CTRL (bit2 random)."""
    s = Stream()
    rng = np.random.default_rng(313)
    for _ in range(12):
        L = int(rng.integers(4, 11))
        B = 1 << L
        W, H = int(rng.integers(1, 7)), int(rng.integers(1, 4))
        px = []
        for _ in range(W * H):
            t = []
            for _ in range(int(rng.integers(0, 6))):
                t += peak_tdcs(rng, L, float(rng.uniform(0, B)), int(rng.integers(1, 40)), 0,
                               sigma=float(rng.uniform(0.3, 2.0)))
            t += peak_tdcs(rng, L, 0.0, 0, int(rng.integers(0, 30)))
            rng.shuffle(t)
            px.append(t)
        s.set("MM_PER_BIN", int(rng.integers(0, 1 << 16))); s.set("OFFSET_MM", int(rng.integers(0, 1 << 16)))
        taps = int(rng.integers(0, 1 << 32)) if rng.random() < 0.3 else 0x03239BFF
        t2_frame(s, L, px, W=W, H=H, ctrl=int(rng.integers(0, 8)) | 4 * int(rng.random() < 0.7),
                 tdet=int(rng.integers(0, 1 << 12)), taps=taps, dbg=int(rng.integers(0, W * H)),
                 cs=int(rng.integers(0, 12)))
    return s


CASES = {
    "peaks_edges": c_peaks_edges,
    "ties_flat": c_ties_flat,
    "empty_den0": c_empty_den0,
    "saturation": c_saturation,
    "pc_sat": c_pc_sat,
    "rmw_patterns": c_rmw_patterns,
    "h4_hazards": c_h4_hazards,
    "frame_1x1": c_frame_1x1,
    "max_w4095": c_max_w,
    "max_h4095": c_max_h,
    "log2b_sweep": c_log2b_sweep,
    "shadow_midstream": c_shadow_midstream,
    "back_to_back": c_back_to_back,
    "extreme_regs": c_extreme_regs,
    "tlast_empty_tail": c_tlast_empty_tail,
    "sof_nonfirst": c_sof_nonfirst,
    "error_frames": c_error_frames,
    "throughput": c_throughput,
    "sof_onebeat": c_sof_onebeat,
    "unaligned_addr": c_unaligned_addr,
    "tdet_high": c_tdet_high,
    "rand_a": c_random(101, 3, 6, 4),
    "rand_b": c_random(102, 4, 5, 3, Ls=(4, 5, 6, 7, 8, 9, 10), regs_random=True),
    "rand_c": c_random(103, 2, 8, 6, Ls=(10,), regs_random=True),
    # Coates pile-up correction (CTRL.bit0 / SHOTS, spec §4.2a)
    "coates_corners": c_coates_corners,
    "coates_shots": c_coates_shots,
    "coates_sat": c_coates_sat,
    "coates_toggle": c_coates_toggle,
    "coates_rand": c_coates_rand,
    # compressive Fourier mode (CTRL.bit1, spec §4.F)
    "fourier_corners": c_fourier_corners,
    "fourier_ovf": c_fourier_ovf,
    "fourier_toggle": c_fourier_toggle,
    "fourier_burst": c_fourier_burst,
    "fourier_rand": c_fourier_rand,
    # top-2 peaks (CTRL.bit2, spec §4.T) and the 4 bins/clk scan corners (L = 4: 4 groups per scan)
    "t2_corners": c_t2_corners,
    "t2_toggle": c_t2_toggle,
    "t2_short": c_t2_short,
    "t2_rand": c_t2_rand,
}


def write_case(out, name, s: Stream, coates_p=1, fourier_p=0, top2_p=0):
    evt = np.array(s.w, dtype="<u2")
    evt.tofile(os.path.join(out, name + ".evt"))
    with open(os.path.join(out, name + ".regs"), "w") as f:
        for fi, a, v in s.regs:
            f.write(f"{fi} {a:02x} {v:08x}\n")
    res = dtof_ref.run(evt, dtof_ref.parse_regs(os.path.join(out, name + ".regs")), 10, coates_p=coates_p,
                       fourier_p=fourier_p, top2_p=top2_p)
    res.exp.astype("<u8").tofile(os.path.join(out, name + ".exp"))
    res.hexp.astype("<u4").tofile(os.path.join(out, name + ".hexp"))
    return dict(name=name, beats=int(len(evt)), pixels=int(((evt >> 14) & 1).sum()), depth_words=int(len(res.exp)),
                hist_beats=int(len(res.hexp)))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default=os.path.join(ROOT, "build", "directed"))
    ap.add_argument("--only", default="")
    ap.add_argument("--coates-p", type=int, default=1,
                    help="0: golden of the engine built without the Coates unit (CTRL/SHOTS unmapped)")
    ap.add_argument("--fourier-p", type=int, default=0,
                    help="1: golden of the engine built with the Fourier unit (CTRL.bit1 selects §4.F)")
    ap.add_argument("--top2-p", type=int, default=0,
                    help="1: golden of the engine built with the top-2 unit (CTRL.bit2 selects §4.T)")
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)
    names = [n for n in CASES if not a.only or n in a.only.split(",")]
    entries = []
    for n in names:
        e = write_case(a.out, n, CASES[n](), a.coates_p, a.fourier_p, a.top2_p)
        e["doc"] = (CASES[n].__doc__ or "").strip().splitlines()[0]
        entries.append(e)
        print(f"directed: {n:18s} beats={e['beats']:8d} pixels={e['pixels']:6d} hist={e['hist_beats']}")
    if not a.only:
        with open(os.path.join(a.out, "manifest.json"), "w") as f:
            json.dump({"set": "directed", "log2b_p": 10, "coates_p": a.coates_p, "fourier_p": a.fourier_p,
                       "top2_p": a.top2_p,
                       "cases": entries}, f, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
