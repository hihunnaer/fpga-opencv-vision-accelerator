#!/usr/bin/env python3
"""Bit-exact full-frame regression of rtl/isp_top on the Verilator harness.

Generates test-vector directories (input beats, register writes incl. gamma
tables, expected m_axis beats and dbg taps from golden/isp_ref.py, expected
STATUS / counters / AWB statistics), runs tb/verilator/harness.cpp on each and
checks the results.

  run_bitexact.py [--quick] [--jobs 2] [--obj build/verilator/obj] [--only REGEX]
                  [--coverage]   (use the --coverage-line build, coverage subset, no gates)

Outputs (full mode):
  reports/bitexact_matrix.csv, reports/throughput.csv
  reports/gates/{bitexact,error_injection,func_coverage,rtl_opencv}.json
"""
from __future__ import annotations

import argparse
import csv
import glob
import json
import multiprocessing as mp
import os
import re
import shutil
import subprocess
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for p in (ROOT, os.path.join(ROOT, "golden"), os.path.join(ROOT, "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)
import isp_ref as R  # noqa: E402
from regmap_gen import ADDR, CTRL_BITS, RESET  # noqa: E402
from gate import write_gate  # noqa: E402

PROFILES = ["always", "p90", "p50", "p10", "bursty"]
PHASE_NAMES = ["RGGB", "GRBG", "GBRG", "BGGR"]
BYPASS_ORDER = ["blc", "dpc", "wb", "demosaic", "ccm", "gamma", "csc", "lsc"]
DATA_DIR = os.path.join(ROOT, "build", "data")
WORK = os.environ.get("ISP_SIM_WORK") or os.path.join(ROOT, "build", "sim")
ST_BITS = dict(early_eol=0, late_eol=1, missing_sof=2, mid_sof=3, stats_overrun=4, soft_abort=5, in_frame=8,
               stats_ready=9)
ACK_ALL = 0x23F                     # W1C of every sticky bit + stats_ready
SYN_ONLY_FLAG = os.path.join(DATA_DIR, "SYNTHETIC_ONLY")
# cycle-budget watchdog (harness BUDGET, review round 2 N5): budget = BUDGET_PER_PX x work x slow + fixed,
# work = pixels + drain per frame, slow = (100 / TVALID %) x PROFILE_SLOW[TREADY profile] (an upper bound
# of the cycles per pixel: 1 for always, 1/0.9, 2, 10, <= 2 for bursty 64-cycle stalls after >= 64 ready
# cycles), fixed = IDLE/SYNC cycles + 300 per register access + 50000.  The harness also caps every single
# wait at the budget, so a hung run of any size fails within ~3x its nominal length.
BUDGET_PER_PX = 3
PROFILE_SLOW = dict(always=1.0, p90=1.2, p50=2.5, p10=12.0, bursty=2.2)

# --------------------------------------------------------------------------
# configuration helpers
# --------------------------------------------------------------------------
def reg_values(cfg):
    """RW register values for a golden cfg dict."""
    ctrl = 1 << CTRL_BITS["enable"]
    for k in BYPASS_ORDER:
        if cfg["BYPASS"].get(k, 0):
            ctrl |= 1 << CTRL_BITS["bypass_" + k]
    v = dict(CTRL=ctrl, WIDTH=cfg["WIDTH"], HEIGHT=cfg["HEIGHT"], RAW_BITS=cfg["RAW_BITS"],
             CFA_PHASE=cfg["CFA_PHASE"], DPC_T=cfg["DPC_T"], DEMOSAIC_MODE=cfg["DEMOSAIC_MODE"],
             CSC_MODE=cfg["CSC_MODE"], AWB_DARK_THR=cfg["AWB_DARK_THR"], AWB_SAT_THR=cfg["AWB_SAT_THR"])
    for i in range(4):
        v[f"BL{i}"] = cfg["BL"][i]
    for i, c in enumerate("RGB"):
        v[f"WB_GAIN_{c}"] = cfg["WB_GAIN"][i]
    for i in range(9):
        v[f"CCM{i}"] = int(cfg["CCM"][i]) & 0xFFFF
    v["LSC_CX"], v["LSC_CY"] = int(cfg.get("LSC_CX", 0)), int(cfg.get("LSC_CY", 0))
    for i in range(4):
        v[f"LSC_K{i}"] = int(cfg.get("LSC_K", [0, 0, 0, 0])[i])
    v["X_OFFSET"] = int(cfg.get("X_OFFSET", 0))
    v["STATS_X0"], v["STATS_X1"] = int(cfg.get("STATS_X0", 0)), int(cfg.get("STATS_X1", 4095))
    v["AF_WIN"], v["AF_ZONE"] = int(cfg.get("AF_WIN", 0)), int(cfg.get("AF_ZONE", 0x00008008))
    return v


def random_gamma(rng):
    k = rng.integers(0, 5)
    i = np.arange(4096)
    if k == 4:   # hard threshold: saturated colours (exercises the Cr/Cb clip at 255)
        return np.where(i >= rng.integers(1, 4096), 255, 0).astype(np.int64)
    if k == 0:
        return R.srgb_gamma_lut()
    if k == 1:   # random monotone
        steps = rng.random(4096)
        c = np.cumsum(steps)
        return np.floor(c / c[-1] * 255 + 0.5).astype(np.int64)
    if k == 2:   # power law
        g = rng.uniform(0.3, 2.5)
        return np.floor(255 * (i / 4095.0) ** g + 0.5).astype(np.int64)
    return rng.integers(0, 256, 4096).astype(np.int64)   # arbitrary


def random_cfg(rng, W, H, phase=None, raw_bits=None, mode=None, bypass_p=0.0):
    cfg = R.default_cfg(W, H)
    rb = int(raw_bits if raw_bits is not None else rng.choice([10, 12]))
    cfg["RAW_BITS"] = rb
    cfg["CFA_PHASE"] = int(phase if phase is not None else rng.integers(0, 4))
    top = 1 << rb
    blk = rng.integers(0, 4)
    if blk == 0:
        cfg["BL"] = [0, 0, 0, 0]
    elif blk == 3:
        cfg["BL"] = [int(x) for x in rng.integers(0, 4096, 4)]          # incl. > full scale
    else:
        cfg["BL"] = [int(x) for x in rng.integers(0, top // 6, 4)]
    cfg["DPC_T"] = int(rng.choice([0, int(rng.integers(0, 600)), int(rng.integers(0, 4096)), 4095]))
    cfg["WB_GAIN"] = [int(rng.integers(64, 1200)), int(rng.integers(200, 400)), int(rng.integers(64, 4096))]
    cfg["DEMOSAIC_MODE"] = int(mode if mode is not None else rng.integers(0, 2))
    if rng.random() < 0.25:   # extreme CCM (clamps both ways)
        ccm = [int(x) for x in rng.integers(-32768, 32768, 9)]
    else:
        ccm = []
        for r_ in range(3):
            row = [int(rng.integers(-900, 300)) for _ in range(3)]
            row[r_] = 0
            row[r_] = 1024 - sum(row) + int(rng.integers(-200, 200))
            ccm += row
    cfg["CCM"] = ccm
    cfg["GAMMA"] = [random_gamma(rng) for _ in range(3)]
    cfg["CSC_MODE"] = int(rng.choice([0, 0, 1, 2]))       # 2 = YCbCr 4:2:2 (stretch)
    if rng.random() < 0.4:                                # lens-shading correction (stretch)
        cfg["LSC_CX"], cfg["LSC_CY"] = int(rng.integers(0, W + 1)), int(rng.integers(0, H + 1))
        top = 4095 if rng.random() < 0.2 else min(4095, max(1, int(4 * 65536 / max(1, W * W + H * H))))
        cfg["LSC_K"] = [int(rng.integers(0, top + 1)) for _ in range(4)]
    if rng.random() < 0.7:                                # AF window / zones / coring (v1.7)
        zw, zh = int(rng.integers(1, max(2, W // 6) + 2)), int(rng.integers(1, max(2, H // 4) + 2))
        x0, y0 = int(rng.integers(0, max(1, W // 3))), int(rng.integers(0, max(1, H // 3)))
        core = int(rng.choice([0, 0, int(rng.integers(0, 64)), 255]))
        cfg["AF_WIN"], cfg["AF_ZONE"] = x0 | (y0 << 16), zw | (zh << 12) | (core << 24)
    if rng.random() < 0.25:                               # 2 px/clk stripe features: offset + stats window
        cfg["X_OFFSET"] = 2 * int(rng.integers(0, max(1, (4096 - W) // 2)))
        x0 = cfg["X_OFFSET"] + int(rng.integers(0, W))
        cfg["STATS_X0"], cfg["STATS_X1"] = x0, min(4095, int(rng.integers(x0, cfg["X_OFFSET"] + W + 2)))
    dark = int(rng.integers(0, 400))
    cfg["AWB_DARK_THR"] = dark
    cfg["AWB_SAT_THR"] = int(rng.integers(dark, 4096))
    for k in BYPASS_ORDER:
        cfg["BYPASS"][k] = int(rng.random() < bypass_p)
    return cfg


def opencv_cfg(rng, W, H, phase, raw_bits):
    """BLC=0, DPC bypass, WB unity, bilinear: dbg_dem interior == cv2 Bayer->RGB."""
    cfg = random_cfg(rng, W, H, phase=phase, raw_bits=raw_bits, mode=1)
    cfg["BL"] = [0, 0, 0, 0]
    cfg["WB_GAIN"] = [256, 256, 256]
    cfg["LSC_K"] = [0, 0, 0, 0]
    for k in BYPASS_ORDER:
        cfg["BYPASS"][k] = 0
    cfg["BYPASS"]["dpc"] = 1
    cfg["CSC_MODE"] = 0
    return cfg


def is_opencv_cfg(cfg):
    b = cfg["BYPASS"]
    return ((cfg["BL"] == [0, 0, 0, 0] or b["blc"]) and b["dpc"] and (cfg["WB_GAIN"] == [256] * 3 or b["wb"])
            and cfg["DEMOSAIC_MODE"] == 1 and not b["demosaic"]
            and (not any(cfg.get("LSC_K", [0] * 4)) or b.get("lsc", 0)))


# --------------------------------------------------------------------------
# synthetic scenes
# --------------------------------------------------------------------------
def scene(rng, W, H, rb, kind=None):
    top = (1 << rb) - 1
    y = np.arange(H)[:, None].astype(np.float64)
    x = np.arange(W)[None, :].astype(np.float64)
    kinds = ["noise", "gradient", "checker", "bars", "disc", "flat", "mixed"]
    kind = kind or kinds[int(rng.integers(0, len(kinds)))]
    if kind == "noise":
        img = rng.integers(0, top + 1, (H, W)).astype(np.float64)
    elif kind == "gradient":
        img = (x / max(W - 1, 1) * 0.7 + y / max(H - 1, 1) * 0.3) * top
    elif kind == "checker":
        s = int(rng.integers(1, 9))
        img = (((x // s) + (y // s)) % 2) * top * rng.uniform(0.3, 1.0)
    elif kind == "bars":
        n = int(rng.integers(2, 9))
        img = np.floor(x * n / W) / n * top + 0 * y
    elif kind == "disc":
        cx, cy, r = W * rng.random(), H * rng.random(), max(W, H) * rng.uniform(0.1, 0.6)
        img = np.where((x - cx) ** 2 + (y - cy) ** 2 < r * r, top * 0.9, top * 0.1)
    elif kind == "flat":
        img = np.full((H, W), top * rng.random())
    else:
        img = (np.sin(x / rng.uniform(2, 30)) * np.cos(y / rng.uniform(2, 30)) * 0.5 + 0.5) * top
        img += rng.normal(0, top * 0.05, (H, W))
    # colour cast per CFA site, noise, defects, saturation
    cast = rng.uniform(0.4, 1.0, 4)
    pos = ((np.arange(H)[:, None] & 1) << 1) | (np.arange(W)[None, :] & 1)
    img = img * cast[pos] + rng.normal(0, top * 0.01, (H, W))
    img = np.clip(np.round(img), 0, top).astype(np.int64)
    nd = max(1, (W * H) // 300)
    yy, xx = rng.integers(0, H, nd), rng.integers(0, W, nd)
    img[yy, xx] = rng.choice([0, top], nd)                      # hot / dead pixels
    return img, kind


def encode_beats(beats):
    """beats: iterable of (data, sof, eol) -> uint32 array."""
    a = np.asarray(beats, dtype=np.int64)
    return (a[:, 0].astype(np.uint32) | (a[:, 1].astype(np.uint32) << 16) | (a[:, 2].astype(np.uint32) << 17))


def frame_beats(raw, rb, rng, junk=True):
    rb = R.eff_raw_bits(rb)            # RAW_BITS != 10 is used as 12
    H, W = raw.shape
    d = raw.astype(np.int64).copy()
    if junk:   # garbage above RAW_BITS must be ignored
        d |= rng.integers(0, 1 << (16 - rb), d.shape) << rb
    sof = np.zeros((H, W), np.int64)
    sof[0, 0] = 1
    eol = np.zeros((H, W), np.int64)
    eol[:, W - 1] = 1
    return np.stack([d.ravel(), sof.ravel(), eol.ravel()], 1)


# --------------------------------------------------------------------------
# vector builder
# --------------------------------------------------------------------------
class Vec:
    def __init__(self, d, seed, tvalid, profile):
        self.d = d
        os.makedirs(d, exist_ok=True)
        self.cmds = [f"CFG {seed} {tvalid} {PROFILES.index(profile)}", "DUMP dump"]
        self.slow = (100.0 / max(1, tvalid)) * PROFILE_SLOW[profile]
        self.work = 0                 # pixel-like units for the cycle budget
        self.fc = {}                  # functional-coverage events (bins)
        self.no_cv = False            # skip check_opencv (dumps of soft-reset runs are not aligned)
        self.nout = 0                 # m_axis beats queued as expected so far
        self.last_size = None
        self.post = None              # post-run check (directed tests)
        self.live = {k: RESET[k] for k in RESET}
        self.gamma = [np.zeros(4096, np.int64) for _ in range(3)]   # sim init of the LUT RAMs
        self.m = dict(fin=0, fout=0, fdrop=0, err=0, sticky=0, ready=0, overrun=0,
                      stats=dict(SUM=[0, 0, 0], CNT=[0, 0, 0], HIST=[0] * 64, AF_FV=[0] * 48, AF_YS=[0] * 48))
        self.inflight = False
        self.nf = 0
        self.segments = []   # per output segment: dict(n, rgb_mode, opencv(raw16, phase, W, H) or None)
        self.af = dict(checks=0, nonzero_checks=0)   # AF register read-backs (v1.7)
        self.pixels = 0
        self.cov = dict(fire_border=0, fire_interior=0, nofire_border=0, nofire_interior=0,
                        border=[0] * 4, interior=[0] * 4)
        self.n_frames = 0
        self.hist_full = True         # read all 64 AE histogram bins at every check (False: 16 rotating)
        self.hist_seen = False
        self.idle_after = 64

    def _file(self, kind, arr, dtype):
        # unique per call (a beat segment that yields no frame must not share a name with the next frame's
        # input file: found while adding dir_softreset_hold, review round 2)
        self.nfile = getattr(self, "nfile", 0) + 1
        name = f"{kind}{self.nf}_{self.nfile}.bin"
        np.asarray(arr).astype(dtype).tofile(os.path.join(self.d, name))
        return name

    def hit(self, name, n=1):
        self.fc[name] = self.fc.get(name, 0) + int(n)

    def sync(self, idle=None):
        self.cmds.append(f"SYNC {idle if idle is not None else self.idle_after}")
        self.inflight = False

    def write(self, name, val):
        self.cmds.append(f"W {ADDR[name]:x} {val & 0xFFFFFFFF:x}")

    def read(self, name, exp, mask=0xFFFFFFFF):
        self.cmds.append(f"R {ADDR[name]:x} {exp & 0xFFFFFFFF:x} {mask:x} {name}")

    def set_cfg(self, cfg, force_sync=False):
        vals = reg_values(cfg)
        changed = [k for k, v in vals.items() if self.live.get(k) != v]
        gchg = [i for i in range(3) if not np.array_equal(self.gamma[i], cfg["GAMMA"][i])]
        if self.inflight and (gchg or force_sync):
            self.sync()                 # gamma tables are not shadowed
        elif self.inflight and changed:
            self.cmds.append("WAITIN")  # writes overlap the drain of the previous frame (shadow test)
            self.hit("cfg_write_during_drain")
        for k in changed:
            if k != "CTRL":
                self.write(k, vals[k])
        if "CTRL" in changed:
            self.write("CTRL", vals["CTRL"])
        for i in gchg:
            self.write("GAMMA_SEL", i)
            self.write("GAMMA_ADDR", 0)
            for v in cfg["GAMMA"][i]:
                self.write("GAMMA_DATA", int(v))
            self.gamma[i] = np.asarray(cfg["GAMMA"][i], np.int64).copy()
        self.live.update(vals)

    def _expect(self, t, n, cfg, raw_for_cv=None, wild_tdata=False, wild_gam=False):
        """Queue expected beats / taps for the first n raster pixels of chain taps t.
        wild_tdata / wild_gam: TDATA / dbg_gam values are don't-care (framing and pulse counts are still checked)."""
        W = cfg["WIDTH"]
        td = t["tdata"].reshape(-1)[:n]
        idx = np.arange(n)
        exp = td.astype(np.uint32) | ((idx == 0).astype(np.uint32) << 24) | ((idx % W == W - 1).astype(np.uint32) << 25)
        if wild_tdata:
            exp |= np.uint32(1 << 31)
        dem = t["demosaic"].reshape(3, -1)[:, :n]
        dem = (dem[0].astype(np.uint64) << 24) | (dem[1].astype(np.uint64) << 12) | dem[2].astype(np.uint64)
        gam = t["gamma"].reshape(3, -1)[:, :n]
        gam = (gam[0] << 16) | (gam[1] << 8) | gam[2]
        if wild_gam:
            gam = gam | (1 << 31)
        self.nout += int(n)
        self.cmds.append("E " + self._file("exp", exp, np.uint32))
        self.cmds.append("TD " + self._file("dem", dem, np.uint64))
        self.cmds.append("TG " + self._file("gam", gam, np.uint32))
        m = R.csc_mode(cfg)
        af = None
        if n == cfg["WIDTH"] * cfg["HEIGHT"] and not wild_gam and "stats" in t and "AF_FV" in t["stats"]:
            af = dict(H=cfg["HEIGHT"], cfg={k: cfg.get(k) for k in ("AF_WIN", "AF_ZONE", "X_OFFSET", "STATS_X0", "STATS_X1")
                                           if cfg.get(k) is not None},
                      fv=list(t["stats"]["AF_FV"]), ys=list(t["stats"]["AF_YS"]))
        self.segments.append(dict(n=int(n), rgb_mode=m == 1, ycc422=m == 2, W=cfg["WIDTH"], cv=raw_for_cv, af=af))
        self.nf += 1

    def _cov(self, t, cfg, n):
        H, W = cfg["HEIGHT"], cfg["WIDTH"]
        self._fcov(t, cfg, n)
        fire = t["dpc_fire"].reshape(-1)[:n]
        yy, xx = np.divmod(np.arange(n), W)
        border = (yy < 2) | (yy >= H - 2) | (xx < 2) | (xx >= W - 2)
        self.cov["fire_border"] += int((fire & border).sum())
        self.cov["fire_interior"] += int((fire & ~border).sum())
        self.cov["nofire_border"] += int((~fire & border).sum())
        self.cov["nofire_interior"] += int((~fire & ~border).sum())

    def _fcov(self, t, cfg, n):
        """Spec corner bins, computed from the twin's intermediate taps (first n raster pixels)."""
        if n <= 0:
            return
        H, W = cfg["HEIGHT"], cfg["WIDTH"]
        b = cfg["BYPASS"]
        for k in BYPASS_ORDER:
            if b.get(k, 0):
                self.hit(f"bypass_{k}")
        # stretch goals: YCbCr 4:2:2 output with an odd width (last pixel of a line is even), LSC active
        # with its gain clamp reached
        if R.csc_mode(cfg) == 2:
            self.hit("csc_422_odd_width" if W % 2 else "csc_422_even_width")
        if any(cfg.get("LSC_K", [0] * 4)) and not b.get("lsc", 0):
            self.hit("lsc_active")
            hh, ww = np.arange(H)[:, None] - cfg.get("LSC_CY", 0), np.arange(W)[None, :] - cfg.get("LSC_CX", 0)
            kmax = max(cfg["LSC_K"])
            if 1024 + ((kmax * int((hh * hh + ww * ww).max())) >> 16) > 4095:
                self.hit("lsc_gain_clamp")
        if W in (2, 3):
            self.hit(f"width_{W}")
        if H in (2, 3):
            self.hit(f"height_{H}")
        if W == 2048:
            self.hit("width_2048")
        if H == 2048:
            self.hit("height_2048")
        if (W, H) == (2048, 2048):
            self.hit("size_2048x2048")
        if R.eff_raw_bits(cfg["RAW_BITS"]) != cfg["RAW_BITS"]:
            self.hit("raw_bits_other")
        if not b["wb"]:
            g = np.asarray(cfg["WB_GAIN"], np.int64)[R.colour_map(H, W, cfg["CFA_PHASE"])]
            pre = ((t["dpc"] * g + 128) >> 8).reshape(-1)[:n]
            if (pre > 4095).any():
                self.hit("wb_saturate")
        if not b["ccm"]:
            m = np.asarray(cfg["CCM"], np.int64).reshape(3, 3)
            pre = ((np.einsum("ij,jhw->ihw", m, t["demosaic"]) + 512) >> 10).reshape(3, -1)[:, :n]
            if (pre < 0).any():
                self.hit("ccm_clamp_low")
            if (pre > 4095).any():
                self.hit("ccm_clamp_high")
        if not (b["csc"] or cfg["CSC_MODE"] == 1):
            g8 = t["gamma"].reshape(3, -1)[:, :n]
            y = (4899 * g8[0] + 9617 * g8[1] + 1868 * g8[2] + 8192) >> 14
            cr = ((g8[0] - y) * 11682 + (128 << 14) + 8192) >> 14
            cb = ((g8[2] - y) * 9241 + (128 << 14) + 8192) >> 14
            if (cr > 255).any():
                self.hit("csc_clip_cr")
            if (cb >= 255).any():           # Cb > 255 is unreachable: max is (226*9241 + 2105344) >> 14 = 255
                self.hit("csc_cb_at_255")
        if self.last_size is not None and self.last_size != (W, H):
            self.hit("size_change_between_frames")
        self.last_size = (W, H)

    def _complete(self, stats):
        """A frame's last pixel left the datapath (non-aborted).  STATUS model (regmap.py):
        stats accepted iff stats_ready == 0, else the visible bank is frozen and overrun set."""
        m = self.m
        m["fout"] += 1
        if m["ready"]:
            m["overrun"] = 1          # statistics of this frame discarded, visible bank frozen
            self.hit("stats_freeze_overrun")
        else:
            m["ready"] = 1
            m["stats"] = stats

    def frame(self, raw, cfg, rng, junk=True, force_sync=False, complete=True):
        """A good frame (complete=False: it will be aborted by a soft reset; see soft_reset)."""
        self.set_cfg(cfg, force_sync)
        beats = frame_beats(raw, cfg["RAW_BITS"], rng, junk)
        t = R.run_chain(raw, cfg)
        self.cmds.append("S " + self._file("in", encode_beats(beats), np.uint32))
        cvraw = None
        if is_opencv_cfg(cfg):
            erb = R.eff_raw_bits(cfg["RAW_BITS"])
            cvraw = ((raw & ((1 << erb) - 1)) << (12 - erb)).astype(np.uint16)
            cvraw = (cvraw, cfg["CFA_PHASE"])
        n = raw.size
        self.work += n + 4 * cfg["WIDTH"] + 100
        self._expect(t, n, cfg, cvraw)
        self._cov(t, cfg, n)
        self.m["fin"] += 1
        if complete:
            self._complete(t["stats"])
        self.inflight = True
        self.pixels += n
        self.n_frames += 1
        return t

    def stream_sr(self, segments, cfg, rng):
        """Beat segments separated by CTRL.soft_reset (each issued after every beat of the
        preceding segment was accepted).  Expected results from golden guard_stream with the
        SOFT_RESET marker; the guard restarts in IDLE after each soft reset."""
        self.set_cfg(cfg)
        W, H = cfg["WIDTH"], cfg["HEIGHT"]
        tot = dict(sticky=0, ERRORS=0, FRAMES_IN=0, FRAMES_DROPPED=0)
        for i, seg in enumerate(segments):
            last = i == len(segments) - 1
            beats = [tuple(int(v) for v in b) for b in seg] + ([] if last else [R.SOFT_RESET])
            frames, st = R.guard_stream(beats, W, H)
            self.cmds.append("S " + self._file("in", encode_beats(seg), np.uint32))
            self.work += len(seg) + len(frames) * (W * H + 4 * W + 100)
            for f in frames:
                t = R.run_chain(f["raw"], cfg)
                if f["n_valid"] > 0:
                    self._expect(t, f["n_valid"], cfg)
                self._cov(t, cfg, f["n_valid"])
                if not f["dropped"]:
                    self._complete(t["stats"])
                if f.get("soft"):
                    self.hit("soft_abort_during_input")
            for k in tot:
                tot[k] = (tot[k] | st[k]) if k == "sticky" else tot[k] + st[k]
            self.pixels += sum(f["n_valid"] for f in frames)
            self.n_frames += len(frames)
            if not last:
                self.cmds.append("WAITIN")
                self.soft_reset(cfg, in_flight=False)       # counted by guard_stream
                self.idle_after = W * H + 4 * W + 300
        m = self.m
        m["fin"] += tot["FRAMES_IN"]
        m["fdrop"] += tot["FRAMES_DROPPED"]
        m["err"] += tot["ERRORS"]
        m["sticky"] |= tot["sticky"]
        self.inflight = True
        return tot

    def stream(self, beats, cfg, rng):
        """An arbitrary beat stream (error injection), all with one configuration.
        Expected results from golden guard_stream.  Assumes the guard is IDLE before."""
        self.set_cfg(cfg)
        W, H = cfg["WIDTH"], cfg["HEIGHT"]
        frames, st = R.guard_stream([tuple(int(v) for v in b) for b in beats], W, H)
        self.cmds.append("S " + self._file("in", encode_beats(beats), np.uint32))
        self.work += len(beats) + len(frames) * (W * H + 4 * W + 100)
        for f in frames:
            t = R.run_chain(f["raw"], cfg)
            if f["n_valid"] > 0:
                self._expect(t, f["n_valid"], cfg)
            self._cov(t, cfg, f["n_valid"])
            if not f["dropped"]:
                self._complete(t["stats"])
        m = self.m
        m["fin"] += st["FRAMES_IN"]
        m["fdrop"] += st["FRAMES_DROPPED"]
        m["err"] += st["ERRORS"]
        m["sticky"] |= st["sticky"]
        self.pixels += sum(f["n_valid"] for f in frames)
        self.n_frames += len(frames)
        self.inflight = True
        # an aborted frame keeps the guard busy (zero fill) after the last output beat
        self.idle_after = W * H + 4 * W + 300
        return frames, st

    def soft_reset(self, cfg, in_flight, idle_before=50, idle_after=100, discard=True):
        """CTRL.soft_reset (spec §3.1).  in_flight: a frame is open (started, its last pixel
        not yet in the output buffer) -> aborted: FRAMES_DROPPED++, sticky soft_abort.  The
        rest of its expectations is discarded after the flush (its emitted output is a raster
        prefix, checked beat by beat up to that point).  The aborted frame publishes no statistics;
        the AWB visible bank, stats_ready and stats_overrun are not changed by a soft reset
        (spec §3.4, review round 2 N1)."""
        if idle_before:
            self.cmds.append(f"IDLE {idle_before}")
        self.write("CTRL", reg_values(cfg)["CTRL"] | (1 << CTRL_BITS["soft_reset"]))
        self.cmds.append(f"IDLE {idle_after}")
        if discard:
            self.cmds += ["WAITDRAIN", "DISCARD"]
            self.no_cv = True
        if in_flight:
            self.m["fdrop"] += 1
            self.m["sticky"] |= 1 << ST_BITS["soft_abort"]
        self.inflight = False

    def check_regs(self, ack=True):
        """SYNC, then compare STATUS / counters / stats; optionally acknowledge."""
        self.sync()
        m = self.m
        # counter invariant at quiescence (spec §3.1, N8): every started frame is delivered or dropped
        assert m["fin"] == m["fout"] + m["fdrop"], ("model counters", m["fin"], m["fout"], m["fdrop"])
        if m["overrun"]:
            self.hit("status_overrun_seen")
        status = m["sticky"] | (m["overrun"] << 4) | (m["ready"] << 9)
        self.read("STATUS", status)
        self.read("FRAMES_IN", m["fin"])
        self.read("FRAMES_OUT", m["fout"])
        self.read("FRAMES_DROPPED", m["fdrop"])
        self.read("ERRORS", m["err"])
        s = m["stats"]
        for i, c in enumerate("RGB"):
            self.read(f"AWB_SUM_{c}_LO", s["SUM"][i] & 0xFFFFFFFF)
            self.read(f"AWB_SUM_{c}_HI", s["SUM"][i] >> 32)
            self.read(f"AWB_CNT_{c}", s["CNT"][i])
        # AE histogram (published with the AWB statistics): bins in a rotating order so that
        # every bin is read across runs without reading all 64 every time
        if self.hist_full or not self.hist_seen:
            idxs = range(64)
        else:
            k0 = (self.n_frames * 7) % 64
            idxs = [(k0 + j) % 64 for j in range(16)]
        self.hist_seen = True
        for i in idxs:
            self.write("AE_HIST_IDX", i)
            self.read("AE_HIST_DATA", s["HIST"][i])
        self.read("AE_HIST_IDX", list(idxs)[-1])
        # AF zones (v1.7): FV and luma sum of all 48 zones, plus 2 indices beyond the zone range (read 0)
        for z in list(range(48)) + [48, 63]:
            for sel, key in ((0, "AF_FV"), (1, "AF_YS")):
                self.write("AF_IDX", z | (sel << 6))
                self.read("AF_DATA", s[key][z] if z < 48 else 0)
        self.af["checks"] += 1
        self.af["nonzero_checks"] += int(any(s["AF_FV"]))
        if ack:
            self.write("STATUS", ACK_ALL)
            m["sticky"] = m["overrun"] = m["ready"] = 0
            self.read("STATUS", 0)

    def budget(self):
        fixed = 50000
        for c in self.cmds:
            op = c.split()[0]
            if op in ("IDLE", "SYNC"):
                fixed += int(c.split()[1])
            elif op in ("W", "WS", "R", "RL"):
                fixed += 300
        return int(BUDGET_PER_PX * self.slow * self.work + fixed)

    def close(self):
        self.cmds.insert(1, f"BUDGET {self.budget()}")
        self.cmds.append("ENDDUMP")
        with open(os.path.join(self.d, "cmds.txt"), "w") as f:
            f.write("\n".join(self.cmds) + "\n")


# --------------------------------------------------------------------------
# run specifications
# --------------------------------------------------------------------------
def load_data_frames():
    """Frames exported by the data developer (build/data/*.json + .npy)."""
    out = []
    for js in sorted(glob.glob(os.path.join(DATA_DIR, "*.json"))):
        if js.endswith("manifest.json"):
            continue
        try:
            meta = json.load(open(js))
        except Exception:
            continue
        if "cfg" not in meta or "raw" not in meta:
            continue
        out.append(meta)
    return out


def data_cfg(meta):
    cfg = R.default_cfg(meta["W"], meta["H"])
    for k, v in meta["cfg"].items():
        if k == "BYPASS":
            cfg["BYPASS"].update(v)
        elif k != "GAMMA":
            cfg[k] = v
    return cfg


def build_specs(quick=False):
    """List of run specs (dicts); vectors are generated inside the workers."""
    specs = []
    rng = np.random.default_rng(2026)

    def add(name, kind, profile="always", tvalid=None, **kw):
        tv = int(tvalid if tvalid is not None else rng.integers(50, 101))
        specs.append(dict(name=name, kind=kind, profile=profile, tvalid=tv, seed=int(rng.integers(1, 2**31)), **kw))

    # --- synthetic frames -------------------------------------------------
    sizes = [(2, 2), (4, 2), (2, 6), (3, 3), (5, 4), (7, 5), (33, 17), (64, 48), (66, 50), (96, 64), (127, 31),
             (128, 96), (160, 120), (255, 7), (320, 240), (321, 241), (640, 480), (2048, 6), (6, 300),
             (800, 600), (1280, 720), (1920, 1080), (1920, 1080), (2048, 64), (2, 2048), (2048, 2), (3, 2047),
             (2048, 2048)]
    if quick:
        sizes = [(2, 2), (7, 5), (64, 48), (160, 120)]
    for i, (W, H) in enumerate(sizes):
        phase = i % 4
        rb = 10 if i % 2 else 12
        mode = (i // 2) % 2
        small = W * H <= 640 * 480
        profs = PROFILES if small else ["always", "p90"]
        for p in profs:
            bypass_p = 0.25 if (i + PROFILES.index(p)) % 3 == 0 else 0.0
            add(f"syn{i:02d}_{W}x{H}_{p}", "synthetic", p, W=W, H=H, phase=phase, raw_bits=rb, mode=mode,
                bypass_p=bypass_p, second=small)

    # --- random sizes / configurations / profiles ---------------------------
    for i in range(0 if quick else 60):
        W, H = int(rng.integers(2, 300)), int(rng.integers(2, 200))
        add(f"rnd{i:02d}_{W}x{H}", "synthetic", PROFILES[int(rng.integers(0, 5))], W=W, H=H,
            phase=int(rng.integers(0, 4)), raw_bits=int(rng.choice([10, 12])), mode=int(rng.integers(0, 2)),
            bypass_p=float(rng.choice([0.0, 0.3])), second=True)

    # --- frames from build/data (real RAW crops + realistic synthetic) ----
    metas = [] if quick else load_data_frames()
    real = [m for m in metas if m.get("kind") == "real"]
    synth = [m for m in metas if m.get("kind") == "synthetic"]
    pick = []
    # real: all 4 phases at 640x480 and 1920x1080 (one scene each), plus small icarus crops
    for size in ((640, 480), (1920, 1080), (160, 120)):
        for ph in range(4):
            c = [m for m in real if (m["W"], m["H"]) == size and m["phase"] == ph]
            if c:
                pick.append(c[0])
    # a few synthetic ones of varied size
    seen = set()
    for m in synth:
        key = (m["W"], m["H"], m["phase"])
        if key not in seen and len(seen) < 6 and m["W"] * m["H"] <= 640 * 480:
            seen.add(key)
            pick.append(m)
    for m in pick:
        small = m["W"] * m["H"] <= 640 * 480
        profs = PROFILES if small and m["W"] * m["H"] <= 160 * 120 else (["always", "p50"] if small else ["always", "p90"])
        for p in profs:
            add(f"data_{m['name']}_{p}", "data", p, meta=m)

    # --- OpenCV-checkable frames (BLC=0, DPC bypass, WB unity, bilinear) ---
    cv_list = [(64, 48, 0, 12), (64, 48, 1, 10), (96, 64, 2, 12), (96, 64, 3, 10), (160, 120, 0, 10),
               (160, 120, 1, 12), (320, 240, 2, 10), (320, 240, 3, 12), (640, 480, 0, 12), (1920, 1080, 3, 10)]
    if quick:
        cv_list = cv_list[:4]
    for W, H, ph, rb in cv_list:
        p = PROFILES[int(rng.integers(0, 5))] if W * H <= 640 * 480 else "always"
        add(f"cv_{W}x{H}_{PHASE_NAMES[ph]}_r{rb}_{p}", "opencv", p, W=W, H=H, phase=ph, raw_bits=rb)

    # --- error injection ----------------------------------------------------
    err_cases = ["early_eol_mid", "early_eol_first_line", "early_eol_x0", "late_eol_last_line", "late_eol_first_line",
                 "missing_sof", "mid_sof_mid", "mid_sof_last_pixel", "mid_sof_second_pixel", "back_to_back",
                 "early_eol_last_line", "garbage_then_frames"]
    if quick:
        err_cases = err_cases[:5]
    if not quick:
        err_cases += [f"random{k:02d}" for k in range(20)]
    for j, case in enumerate(err_cases):
        W, H = [(16, 12), (32, 24), (64, 48), (17, 9)][j % 4]
        add(f"err_{case}_{W}x{H}", "error", PROFILES[j % 5], W=W, H=H, case=case)

    # --- throughput (back-to-back frames, no stalls) ------------------------
    for W, H in ([(64, 48)] if quick else [(64, 48), (640, 480), (1920, 1080)]):
        add(f"thr_{W}x{H}", "throughput", "always", tvalid=100, W=W, H=H)

    # --- misc: soft reset, CTRL.enable gating, register read/write ----------
    add("misc_regs_softreset", "misc", "p50", W=32, H=16)

    # --- directed tests (review round 1) -------------------------------------
    dsz = dict(softreset_input=(64, 48), softreset_drain=(64, 48), softreset_stall=(64, 48),
               softreset_eof_in_skid=(8, 4), shadow_input=(96, 64), hold_enable=(32, 24), stats_race=(16, 8),
               gamma_midframe=(128, 96), rawbits_other=(33, 17), softreset_sweep=SR_SWEEP_SMALL,
               softreset_hold=(64, 48), awb_pipelined=(160, 120))
    dprof = dict(softreset_input=["always", "p50", "bursty"], softreset_drain=["always", "p10"],
                 shadow_input=["always", "p50"], hold_enable=["always", "p50"], rawbits_other=["p90"],
                 softreset_sweep=["always", "p50"], softreset_hold=["always", "p50"],
                 awb_pipelined=["always", "bursty"])
    for case in DIRECTED:
        W, H = dsz[case]
        for p in dprof.get(case, ["always"]):
            tv = 100 if p == "always" else None
            add(f"dir_{case}_{p}", "directed", p, tvalid=tv, W=W, H=H, case=case)
    add("dir_softreset_sweep_64x48_always", "directed", "always", tvalid=100, W=64, H=48, case="softreset_sweep")
    return specs


# --------------------------------------------------------------------------
# error stream construction
# --------------------------------------------------------------------------
def error_stream(case, raw_a, raw_b, raw_c, rng, rb):
    """Return list of (data, sof, eol): good frame, error segment(s), good frame."""
    H, W = raw_a.shape
    A = [tuple(b) for b in frame_beats(raw_a, rb, rng)]
    B = [tuple(b) for b in frame_beats(raw_b, rb, rng)]
    C = [tuple(b) for b in frame_beats(raw_c, rb, rng)]

    def at(y, x):
        return y * W + x

    def set_eol(fr, i, v):
        d, s, _ = fr[i]
        fr[i] = (d, s, v)

    if case == "early_eol_mid":
        set_eol(B, at(H // 2, W // 3), 1)
        mid = B
    elif case == "early_eol_first_line":
        set_eol(B, at(0, 1), 1)
        mid = B
    elif case == "early_eol_x0":
        set_eol(B, at(H // 2, 0), 1)
        mid = B
    elif case == "early_eol_last_line":
        set_eol(B, at(H - 1, W - 2), 1)
        mid = B
    elif case == "late_eol_last_line":
        set_eol(B, at(H - 1, W - 1), 0)
        mid = B + [(int(rng.integers(0, 4096)), 0, 0)] * 3       # trailing junk, discarded in DROP
    elif case == "late_eol_first_line":
        set_eol(B, at(0, W - 1), 0)
        mid = B
    elif case == "missing_sof":
        d, _, e = B[0]
        B[0] = (d, 0, e)                                          # frame without SOF -> dropped entirely
        mid = B
    elif case == "mid_sof_mid":
        mid = B[:at(H // 2, W // 2)]                              # truncated frame, next SOF arrives
    elif case == "mid_sof_last_pixel":
        mid = B[:W * H - 1]
    elif case == "mid_sof_second_pixel":
        mid = B[:1]
    elif case == "back_to_back":
        b1 = list(B)
        set_eol(b1, at(1, 3), 1)                                  # early EOL ...
        b2 = list(B[:at(0, W - 1) + 1])                           # ... then a frame truncated by SOF
        b3 = list(B)
        set_eol(b3, at(0, W - 1), 0)                              # ... then late EOL
        b4 = list(B[:W])                                          # ... then a 1-line frame cut by SOF
        mid = b1 + b2 + b3[:W + 2] + b4
    elif case.startswith("random"):
        # random mix of: good frame, truncated frame (next SOF arrives), early EOL,
        # late EOL, frame without SOF, garbage beats -- several errors back to back
        mid = []
        for _ in range(int(rng.integers(2, 7))):
            fr = [tuple(b) for b in frame_beats(raw_b, rb, rng)]
            k = int(rng.integers(0, 6))
            pos = int(rng.integers(0, W * H))
            if k == 0:
                seg = fr
            elif k == 1:
                seg = fr[:max(1, pos)]
            elif k == 2:
                y_, x_ = divmod(pos, W)
                if x_ == W - 1:
                    x_ = W - 2
                set_eol(fr, y_ * W + x_, 1)
                seg = fr
            elif k == 3:
                y_ = pos // W
                set_eol(fr, y_ * W + W - 1, 0)
                seg = fr
            elif k == 4:
                d, _, e = fr[0]
                fr[0] = (d, 0, e)
                seg = fr[:pos + 1]
            else:
                seg = [(int(rng.integers(0, 65536)), 0, int(rng.integers(0, 2))) for _ in range(int(rng.integers(1, 9)))]
            mid += seg
        return A + mid + C
    elif case == "garbage_then_frames":
        mid = [(int(rng.integers(0, 65536)), 0, int(rng.integers(0, 2))) for _ in range(7)]
        return mid + A + C
    else:
        raise ValueError(case)
    return A + mid + C


# --------------------------------------------------------------------------
# directed tests (review round 1: F1, F2, F4a, F5, F6, F7, F11, F12)
# --------------------------------------------------------------------------
DIRECTED = ["softreset_input", "softreset_drain", "softreset_stall", "softreset_eof_in_skid",
            "shadow_input", "hold_enable", "stats_race", "gamma_midframe", "rawbits_other",
            "softreset_sweep", "softreset_hold", "awb_pipelined"]
# soft-reset sweep (review round 2 N1): delay (cycles after the last input beat of frame Q) per run size;
# every cycle across the whole drain for 16x8, the reviewer's points (incl. 140-280) for 64x48
SR_SWEEP_SMALL = (16, 8)


def _wide_stats(cfg):
    cfg["AWB_DARK_THR"], cfg["AWB_SAT_THR"] = 0, 4095
    return cfg


def directed(v, spec, rng):
    """Build one directed run.  Sets v.post for the checks done after the harness run."""
    case = spec["case"]
    W, H = spec["W"], spec["H"]
    cfg = _wide_stats(random_cfg(rng, W, H))
    rb = cfg["RAW_BITS"]
    v.post = None
    if case == "softreset_input":
        # F2: soft reset while the frame's input is still open -> aborted frame (FRAMES_DROPPED++,
        # STATUS.soft_abort); the remaining beats of that frame (no SOF) -> missing_sof; next frame exact
        A, B, C = (frame_beats(scene(rng, W, H, rb)[0], rb, rng) for _ in range(3))
        k = W * (H // 2) + 7
        v.stream_sr([np.concatenate([A, B[:k]]), np.concatenate([B[k:], C])], cfg, rng)
        v.check_regs()
        cfg2 = random_cfg(rng, W, H)
        v.frame(scene(rng, W, H, cfg2["RAW_BITS"])[0], cfg2, rng)
        v.idle_after = 64
        v.check_regs()
    elif case == "softreset_drain":
        # F2: soft reset after the last input beat, while the output is still draining -> also aborted
        v.frame(scene(rng, W, H, rb)[0], cfg, rng)
        v.check_regs()
        v.frame(scene(rng, W, H, rb)[0], cfg, rng, complete=False)
        v.cmds.append("WAITIN")
        v.soft_reset(cfg, in_flight=True, idle_before=3)
        v.hit("soft_abort_during_drain")
        v.check_regs()
        v.frame(scene(rng, W, H, rb)[0], cfg, rng)
        v.check_regs()
    elif case == "softreset_stall":
        # F1: soft reset while m_axis is stalled with valid data: TVALID must stay high and the beats
        # already in the output buffer must be delivered unchanged (harness AXI4-Stream check + ASSERTV)
        v.frame(scene(rng, W, H, rb)[0], cfg, rng)
        v.check_regs()
        v.cmds.append("READY 0")
        v.frame(scene(rng, W, H, rb)[0], cfg, rng, complete=False)
        v.cmds += ["IDLE 600", "ASSERTV"]
        v.write("CTRL", reg_values(cfg)["CTRL"] | (1 << CTRL_BITS["soft_reset"]))
        v.cmds += ["IDLE 80", "ASSERTV", "READY -1", "WAITDRAIN", "DISCARD", "WAITIN"]
        v.no_cv = True
        # rest of the frame (no SOF) after the reset: missing_sof once, then DROP
        v.m["fdrop"] += 1
        v.m["err"] += 1
        v.m["sticky"] |= (1 << ST_BITS["soft_abort"]) | (1 << ST_BITS["missing_sof"])
        v.inflight = False
        v.hit("soft_reset_while_stalled")
        v.check_regs()
        v.frame(scene(rng, W, H, rb)[0], cfg, rng)
        v.check_regs()
        v.post = dict(kind="softreset_stall", frame_px=W * H)
    elif case == "softreset_eof_in_skid":
        # soft reset while the frame's last beat (TLAST) waits in the stalled output buffer:
        # the frame completes (FRAMES_OUT++), no soft_abort
        v.frame(scene(rng, W, H, rb)[0], cfg, rng)
        v.cmds += [f"WAITOUT {v.nout - 2}", "READY 0", "IDLE 40", "ASSERTV"]
        v.write("CTRL", reg_values(cfg)["CTRL"] | (1 << CTRL_BITS["soft_reset"]))
        v.cmds += ["IDLE 80", "ASSERTV", "READY -1"]
        # the frame was delivered (its last pixel is in the output buffer): its statistics are published
        # and the soft reset leaves them (and stats_ready) alone
        v.hit("soft_reset_eof_in_output_buffer")
        v.check_regs()
        v.frame(scene(rng, W, H, rb)[0], cfg, rng)
        v.check_regs()
    elif case == "shadow_input":
        # F4a: WB gains, CCM (and more) written while frame k's input is still streaming must take
        # effect exactly at frame k+1: both frames bit-exact with their own configuration
        cfg2 = _wide_stats(random_cfg(rng, W, H, phase=cfg["CFA_PHASE"], raw_bits=rb))
        cfg2["GAMMA"] = cfg["GAMMA"]
        v.frame(scene(rng, W, H, rb)[0], cfg, rng)
        fin = v.m["fin"]
        v.cmds.append("IDLE 40")
        vals = reg_values(cfg2)
        order = [k for k in vals if k.startswith(("WB_GAIN", "CCM"))] + \
                [k for k in vals if not k.startswith(("WB_GAIN", "CCM")) and k != "CTRL"] + ["CTRL"]
        for k in order:
            if v.live.get(k) != vals[k]:
                v.write(k, vals[k])
        v.live.update(vals)
        v.read("STATUS", 1 << ST_BITS["in_frame"], 1 << ST_BITS["in_frame"])   # frame k still in its input
        v.read("FRAMES_IN", fin)                                               # ... and frame k+1 not started
        v.hit("cfg_write_during_input")
        v.frame(scene(rng, W, H, rb)[0], cfg2, rng)
        v.check_regs()
    elif case == "hold_enable":
        # F6: a held mid-frame SOF must wait for CTRL.enable=1
        A, B, C = (frame_beats(scene(rng, W, H, rb)[0], rb, rng) for _ in range(3))
        k = W * H // 2 + 5
        seg1 = np.concatenate([A, B[:k]])
        frames, st = R.guard_stream([tuple(int(x) for x in b) for b in np.concatenate([seg1, C])], W, H)
        assert [f["dropped"] for f in frames] == [False, True, False] and frames[1]["n_valid"] == k
        v.set_cfg(cfg)
        fin0, fdrop0 = v.m["fin"], v.m["fdrop"]
        ctrl = reg_values(cfg)["CTRL"]
        v.cmds.append("S " + v._file("in", encode_beats(seg1), np.uint32))
        for f in frames[:2]:
            tt = R.run_chain(f["raw"], cfg)
            v._expect(tt, f["n_valid"], cfg)
            v._cov(tt, cfg, f["n_valid"])
        v._complete(R.run_chain(frames[0]["raw"], cfg)["stats"])
        v.cmds.append("WAITIN")
        v.write("CTRL", ctrl & ~1)                                 # enable = 0 before the mid-frame SOF
        v.cmds.append("S " + v._file("in", encode_beats(C), np.uint32))
        tc = R.run_chain(frames[2]["raw"], cfg)
        v._expect(tc, W * H, cfg)
        v._cov(tc, cfg, W * H)
        v.work += 3 * (W * H + 4 * W + 100)
        v.cmds.append(f"IDLE {int(3 * v.slow * (W * H + 4 * W)) + 600}")
        v.read("FRAMES_IN", fin0 + 2)                              # held SOF not started while disabled
        v.read("FRAMES_DROPPED", fdrop0 + 1)
        mask = (1 << ST_BITS["mid_sof"]) | (1 << ST_BITS["in_frame"])
        v.read("STATUS", mask, mask)                               # HOLD counts as in_frame
        v.write("CTRL", ctrl)
        v._complete(tc["stats"])
        v.m["fin"] += st["FRAMES_IN"]
        v.m["fdrop"] += st["FRAMES_DROPPED"]
        v.m["err"] += st["ERRORS"]
        v.m["sticky"] |= st["sticky"]
        v.pixels += sum(f["n_valid"] for f in frames)
        v.n_frames += 3
        v.inflight = True
        v.idle_after = W * H + 4 * W + 300
        v.hit("held_sof_waits_enable")
        v.check_regs()
    elif case == "stats_race":
        # F5/F11: sweep the W1C ack of stats_ready across the EOF of a frame whose statistics arrive
        # while stats_ready=1.  Ack effective before or in the same cycle as the frame's last pixel
        # -> new statistics, stats_ready=1, no overrun (set wins); after -> bank frozen (old stats), overrun.
        cfg["BYPASS"] = {k: 0 for k in BYPASS_ORDER}
        cfg["STATS_X0"], cfg["STATS_X1"] = 0, 4095          # full statistics window
        cfg["BL"] = [int(b) % 64 for b in cfg["BL"]]         # keep the frames distinguishable (not all clipped)
        for _ in range(20):                  # P and Q must have distinguishable SUM/CNT
            P, Q = scene(rng, W, H, rb, kind="gradient")[0], scene(rng, W, H, rb, kind="noise")[0]
            sP, sQ = R.run_chain(P, cfg)["stats"], R.run_chain(Q, cfg)["stats"]
            if (sP["SUM"], sP["CNT"]) != (sQ["SUM"], sQ["CNT"]):
                break
        assert (sP["SUM"], sP["CNT"]) != (sQ["SUM"], sQ["CNT"])
        v.set_cfg(cfg)
        n_it = 0
        # the statistics are published when the frame's last pixel enters the output buffer
        # (~4W + 30 cycles after its last input beat): sweep well past that point
        for d in range(0, 4 * W + 80):
            v.sync()
            v.write("STATUS", ACK_ALL)
            v.m.update(ready=0, overrun=0, sticky=0)
            v.frame(P, cfg, rng)                       # -> stats_ready=1, visible = P
            v.sync()
            v.frame(Q, cfg, rng, complete=False)       # outcome decided by the post-check
            v.m["fout"] += 1
            v.cmds += ["WAITIN", f"MARK it{n_it}", f"IDLE {d}", "AXDELAY 1"]   # exact ack timing: sweep step 1
            v.write("STATUS", 1 << ST_BITS["stats_ready"])
            v.cmds.append("AXDELAY 3")
            v.sync()
            v.cmds.append(f"RL {ADDR['STATUS']:x} STATUS")
            for c in "RGB":
                for r_ in (f"AWB_SUM_{c}_LO", f"AWB_SUM_{c}_HI", f"AWB_CNT_{c}"):
                    v.cmds.append(f"RL {ADDR[r_]:x} {r_}")
            n_it += 1
        v.sync()
        v.write("STATUS", ACK_ALL)
        v.m.update(ready=0, overrun=0, sticky=0)
        v.frame(scene(rng, W, H, rb)[0], cfg, rng)
        v.check_regs()
        v.post = dict(kind="stats_race", n=n_it, P={k: sP[k] for k in ("SUM", "CNT")}, Q={k: sQ[k] for k in ("SUM", "CNT")})
    elif case == "gamma_midframe":
        # F7 (documented limitation: gamma tables are not shadowed): rewrite the G table while a frame
        # streams.  Each pixel's G must be old[a] or new[a]; each entry switches once, in raster order;
        # R/B, the demosaic tap and m_axis == CSC(dbg_gam) stay exact; the next frame uses the new table.
        cfg["BYPASS"] = {k: 0 for k in BYPASS_ORDER}
        cfg["CCM"] = [1024, 0, 0, 0, 1024, 0, 0, 0, 1024]
        cfg["GAMMA"] = [R.srgb_gamma_lut()] * 3
        new = (255 - R.srgb_gamma_lut()).astype(np.int64)
        v.frame(scene(rng, W, H, rb, kind="gradient")[0], cfg, rng)
        v.sync()
        B = scene(rng, W, H, rb, kind="gradient")[0]
        tB = R.run_chain(B, cfg)
        seg = len(v.segments)
        v.cmds.append("S " + v._file("in", encode_beats(frame_beats(B, rb, rng)), np.uint32))
        v._expect(tB, W * H, cfg, wild_tdata=True, wild_gam=True)
        v._cov(tB, cfg, W * H)
        v.m["fin"] += 1
        v._complete(tB["stats"])
        v.work += W * H + 4 * W + 100
        v.pixels += W * H
        v.n_frames += 1
        v.cmds.append("IDLE 300")
        v.write("GAMMA_SEL", 1)
        v.write("GAMMA_ADDR", 0)
        for x in new:
            v.write("GAMMA_DATA", int(x))
        v.gamma[1] = new.copy()
        v.inflight = True
        v.sync()
        cfg2 = dict(cfg)
        cfg2["GAMMA"] = [cfg["GAMMA"][0], new, cfg["GAMMA"][2]]
        v.frame(scene(rng, W, H, rb)[0], cfg2, rng)
        v.check_regs()
        v.post = dict(kind="gamma_midframe", seg=seg, n=W * H, ccm=tB["ccm"], gam=tB["gamma"],
                      old=np.asarray(cfg["GAMMA"][1]), new=new, cfg=cfg)
    elif case == "softreset_sweep":
        # N1: CTRL.soft_reset issued N cycles after the last input beat of frame Q, swept across the whole
        # drain (before / after Q's statistics are complete, before / after Q's last pixel enters the
        # output buffer), with the previous frame P's statistics acknowledged (stats_ready=0) or not
        # (stats_ready=1).  Contract: Q is either aborted (FRAMES_DROPPED++, soft_abort, NO statistics
        # published: no stats_ready / irq / overrun for it, visible bank unchanged) or delivered
        # (FRAMES_OUT++, statistics published by the normal rule); AWB_* never change while
        # stats_ready=1.  Outcome per iteration is classified and checked by post_check.
        cfg["BYPASS"] = {k: 0 for k in BYPASS_ORDER}
        cfg["STATS_X0"], cfg["STATS_X1"] = 0, 4095          # full statistics window
        cfg["BL"] = [int(b) % 64 for b in cfg["BL"]]         # keep the frames distinguishable (not all clipped)
        for _ in range(20):                  # P and Q must have distinguishable SUM/CNT
            P, Q = scene(rng, W, H, rb, kind="gradient")[0], scene(rng, W, H, rb, kind="noise")[0]
            sP, sQ = R.run_chain(P, cfg)["stats"], R.run_chain(Q, cfg)["stats"]
            if (sP["SUM"], sP["CNT"]) != (sQ["SUM"], sQ["CNT"]):
                break
        assert (sP["SUM"], sP["CNT"]) != (sQ["SUM"], sQ["CNT"])
        if (W, H) == SR_SWEEP_SMALL:
            Ns = list(range(0, 4 * W + 60)) if spec["profile"] == "always" else list(range(0, 10 * W + 100, 4))
        else:
            Ns = [0, 3, 100, 140, 160, 200, 240, 280, 290, 300, 320, 400]
        v.set_cfg(cfg)
        its = []
        for ack in (True, False):
            for N in Ns:
                v.sync()
                v.write("STATUS", ACK_ALL)
                v.m.update(ready=0, overrun=0, sticky=0)
                v.frame(P, cfg, rng)                              # -> stats_ready=1, visible = P
                v.sync()
                if ack:
                    v.write("STATUS", 1 << ST_BITS["stats_ready"])
                    v.m["ready"] = 0
                v.frame(Q, cfg, rng, complete=False)              # aborted or delivered: post_check
                v.cmds += ["WAITIN", f"MARK sr{len(its)}", f"IDLE {N}"]
                v.write("CTRL", reg_values(cfg)["CTRL"] | (1 << CTRL_BITS["soft_reset"]))
                v.cmds += ["IDLE 100", "WAITDRAIN", "DISCARD", "SYNC 20"]
                for r_ in ("STATUS", "FRAMES_IN", "FRAMES_OUT", "FRAMES_DROPPED"):
                    v.cmds.append(f"RL {ADDR[r_]:x} {r_}")
                for c in "RGB":
                    for r_ in (f"AWB_SUM_{c}_LO", f"AWB_SUM_{c}_HI", f"AWB_CNT_{c}"):
                        v.cmds.append(f"RL {ADDR[r_]:x} {r_}")
                its.append(dict(N=N, ack=ack))
        v.no_cv = True
        v.inflight = False
        # counters now depend on the per-iteration outcomes: hard reset, then one checked frame
        v.cmds += ["MARK end", "RST"]
        v.live = {k: RESET[k] for k in RESET}
        v.m = dict(fin=0, fout=0, fdrop=0, err=0, sticky=0, ready=0, overrun=0,
                   stats=dict(SUM=[0, 0, 0], CNT=[0, 0, 0], HIST=[0] * 64, AF_FV=[0] * 48, AF_YS=[0] * 48))
        v.check_regs()                                            # hard reset clears the visible bank
        v.frame(scene(rng, W, H, rb)[0], cfg, rng)
        v.check_regs()
        # the per-iteration readout (events) carries SUM/CNT only; the histogram is checked by check_regs
        v.post = dict(kind="softreset_sweep", its=its, P={k: sP[k] for k in ("SUM", "CNT")},
                      Q={k: sQ[k] for k in ("SUM", "CNT")}, W=W, profile=spec["profile"])
    elif case == "softreset_hold":
        # N2: soft reset while the guard holds a mid-frame SOF (reviewer's sr_hold): (a) during the zero
        # fill of the aborted frame, (b) during HOLD (mid-SOF on the frame's last pixel, waiting for the
        # pipeline to empty).  The held beat is discarded, nothing more is counted (no soft_abort,
        # FRAMES_IN not incremented); the rest of frame C raises one missing_sof.  Twin: guard_stream.
        for k in (W * (H // 2) + 7, W * H - 1):
            A, B, C = (frame_beats(scene(rng, W, H, rb)[0], rb, rng) for _ in range(3))
            fin0 = v.m["fin"]
            tot = v.stream_sr([np.concatenate([A, B[:k], C[:1]]), C[1:]], cfg, rng)
            assert tot["FRAMES_IN"] == 2 and tot["FRAMES_DROPPED"] == 1, tot
            v.check_regs()
            v.read("FRAMES_IN", fin0 + 2)
            v.hit("soft_reset_held_sof")
            v.frame(scene(rng, W, H, rb)[0], cfg, rng)
            v.idle_after = 64
            v.check_regs()
    elif case == "awb_pipelined":
        # F4 (review round 2): AWB firmware loop WITHOUT waiting for frame boundaries.  While frame k
        # is still streaming in, the firmware reads the statistics of frame k-1 (frozen: stats_ready=1),
        # acknowledges them, runs golden/awb_fw.awb_update and writes the new gains mid-frame; the
        # shadow registers must apply them at frame k+1 exactly (one extra frame of loop latency,
        # modelled here).  Illuminant step (raw R and B scaled) at frame 4.  Every frame bit-exact.
        import awb_fw
        base = scene(rng, W, H, rb, kind="mixed")[0].astype(np.int64)
        c = random_cfg(rng, W, H, raw_bits=rb)
        c["AWB_DARK_THR"], c["AWB_SAT_THR"] = 16, 4000
        c["WB_GAIN"] = [256, 256, 256]
        c["BYPASS"] = {k: 0 for k in BYPASS_ORDER}      # pinned: a bypassed stage or LSC would make the
        c["BL"], c["LSC_K"] = [16] * 4, [0] * 4         # loop meaningless (random draws changed with LSC)
        col = R.colour_map(H, W, c["CFA_PHASE"])
        bl = np.asarray(c["BL"], np.int64)[R.pos_map(H, W)]
        top = (1 << rb) - 1

        def lit(fr, fb):
            r = base.copy()
            for cc, f in ((0, fr), (2, fb)):
                m = col == cc
                r[m] = np.clip(bl[m] + np.round((r[m] - bl[m]) * f), 0, top).astype(np.int64)
            return r
        gains = [256, 256, 256]
        prev_stats = None
        seq = []
        for k in range(16):
            raw = lit(0.8, 0.7) if k < 4 else lit(0.5, 0.45)
            ck = dict(c)
            ck["WB_GAIN"] = list(gains)
            if prev_stats is not None:
                v.m["ready"] = 0           # the ack below lands before this frame's statistics are published
            v.frame(raw, ck, rng)
            if prev_stats is not None:
                # split frame k's input in two: the firmware acts once the first half is accepted,
                # i.e. while frame k is genuinely mid-frame on s_axis
                si = max(i for i, cmd in enumerate(v.cmds) if cmd.startswith("S "))
                fn = v.cmds[si].split()[1]
                beats = np.fromfile(os.path.join(v.d, fn), np.uint32)
                half = beats.size // 2
                beats[:half].tofile(os.path.join(v.d, fn + ".a"))
                beats[half:].tofile(os.path.join(v.d, fn + ".b"))
                tail = v.cmds[si + 1:]
                v.cmds[si:] = [f"S {fn}.a"] + tail + ["WAITIN"]   # expectations queued first
                v.read("STATUS", (1 << ST_BITS["in_frame"]) | (1 << 9), (1 << ST_BITS["in_frame"]) | (1 << 9))
                for i, cc in enumerate("RGB"):     # frame k-1's statistics, frozen while stats_ready = 1
                    v.read(f"AWB_SUM_{cc}_LO", prev_stats["SUM"][i] & 0xFFFFFFFF)
                    v.read(f"AWB_SUM_{cc}_HI", prev_stats["SUM"][i] >> 32)
                    v.read(f"AWB_CNT_{cc}", prev_stats["CNT"][i])
                v.write("STATUS", 1 << 9)          # ack mid-frame
                new = awb_fw.awb_update(prev_stats, gains)
                for i, cc in enumerate("RGB"):
                    v.write(f"WB_GAIN_{cc}", new[i])
                v.live.update({"WB_GAIN_R": new[0], "WB_GAIN_G": new[1], "WB_GAIN_B": new[2]})
                v.read("FRAMES_IN", v.m["fin"])    # still frame k: the writes landed mid-frame
                v.read("STATUS", 1 << ST_BITS["in_frame"], 1 << ST_BITS["in_frame"])
                v.cmds += [f"S {fn}.b"]
                v.hit("awb_fw_write_during_frame")
                gains = new
            seq.append(list(ck["WB_GAIN"]))
            prev_stats = {kk: list(vv) for kk, vv in R.run_chain(raw, ck)["stats"].items()}
        v.check_regs()
        tgt = awb_fw.fixed_point(prev_stats)
        v.post = dict(kind="awb_pipelined", gains=seq, target=tgt)
    elif case == "rawbits_other":
        # F12: RAW_BITS values other than 10/12 are treated as 12 (TDATA[11:0]) by RTL and twin
        for rbv in (0, 8, 11, 14, 15):
            c = _wide_stats(random_cfg(rng, W, H, raw_bits=12))
            c["RAW_BITS"] = rbv
            v.frame(scene(rng, W, H, 14)[0], c, rng)     # values above 12 bits: bits 12/13 ignored
            v.check_regs()
            v.read("RAW_BITS", rbv)
    else:
        raise ValueError(case)
    v.close()


def post_check(v, d):
    """Checks that need the harness's events.txt / dumps.  Returns (ok, note)."""
    p = v.post
    if not p:
        return True, ""
    ev = [l.split() for l in open(os.path.join(d, "events.txt"))] if os.path.exists(os.path.join(d, "events.txt")) else []
    if p["kind"] == "softreset_stall":
        disc = [e for e in ev if e[0] == "DISCARD"]
        if len(disc) != 1:
            return False, "softreset_stall: no DISCARD logged"
        delivered = p["frame_px"] - int(disc[0][1])
        # exactly the 2 beats held in the stalled output buffer must have been delivered after the soft reset
        return delivered == 2, f"softreset_stall: {delivered} beats of the aborted frame delivered (expected 2)"
    if p["kind"] == "awb_pipelined":
        g, t = p["gains"][-1], p["target"]
        ok = t is not None and abs(g[0] - t[0]) <= 1 and abs(g[2] - t[2]) <= 1
        return ok, f"awb_pipelined: gains per frame {p['gains']}, final {g} vs fixed point {t}"
    if p["kind"] == "stats_race":
        its = []
        cur = None
        for e in ev:
            if e[0] == "MARK":
                cur = dict(mark=int(e[2]), wr=[], irq=[], rd={})
                its.append(cur)
            elif cur is None:
                continue
            elif e[0] == "WR" and int(e[1], 16) == ADDR["STATUS"] and not cur["rd"]:
                cur["wr"].append(int(e[2]))
            elif e[0] == "IRQ" and not cur["rd"]:
                cur["irq"].append((int(e[1]), int(e[2])))
            elif e[0] == "RD":
                cur["rd"][e[2]] = int(e[3])
        if len(its) != p["n"]:
            return False, f"stats_race: {len(its)} iterations logged, expected {p['n']}"
        # done cycle (relative to MARK) from the iterations where the ack came strictly before it
        dd = {it["irq"][1][1] - it["mark"] for it in its if [x[0] for x in it["irq"]] == [0, 1]}
        if len(dd) != 1:
            return False, f"stats_race: done offset not unique / not observed: {sorted(dd)}"
        D = dd.pop()

        def stats_of(rd):
            return dict(SUM=[rd[f"AWB_SUM_{c}_LO"] | (rd[f"AWB_SUM_{c}_HI"] << 32) for c in "RGB"],
                        CNT=[rd[f"AWB_CNT_{c}"] for c in "RGB"])
        cnt = dict(before=0, same=0, after=0)
        bad = []
        for i, it in enumerate(its):
            if len(it["wr"]) != 1:
                bad.append(f"it{i}: {len(it['wr'])} STATUS writes")
                continue
            a = it["wr"][0] - it["mark"]
            st, s = it["rd"].get("STATUS", -1), stats_of(it["rd"])
            if a < D:
                cls, exp_irq, exp_st, exp_s = "before", [(0, it["wr"][0]), (1, it["mark"] + D)], 1 << 9, p["Q"]
            elif a == D:
                cls, exp_irq, exp_st, exp_s = "same", [], 1 << 9, p["Q"]
            else:
                cls, exp_irq, exp_st, exp_s = "after", [(0, it["wr"][0])], 1 << 4, p["P"]
            cnt[cls] += 1
            if it["irq"] != exp_irq or st != exp_st or s != exp_s:
                bad.append(f"it{i} ack@{a} done@{D} ({cls}): irq {it['irq']} STATUS 0x{st:x} "
                           f"stats {'Q' if s == p['Q'] else 'P' if s == p['P'] else 'torn/other'}")
        ok = not bad and all(cnt.values())
        v.hit("stats_ack_before_eof", cnt["before"])
        v.hit("stats_ack_same_cycle_as_eof", cnt["same"])
        v.hit("stats_ack_after_eof_freeze", cnt["after"])
        return ok, f"stats_race: done at MARK+{D}; ack before/same/after = {cnt}; " + "; ".join(bad[:4])
    if p["kind"] == "softreset_sweep":
        its, cur = [], None
        for e in ev:
            if e[0] == "MARK":
                if e[1] == "end":
                    break
                cur = dict(mark=int(e[2]), irq=[], rd={})
                its.append(cur)
            elif cur is None:
                continue
            elif e[0] == "IRQ" and not cur["rd"]:
                cur["irq"].append((int(e[1]), int(e[2])))
            elif e[0] == "RD":
                cur["rd"][e[2]] = int(e[3])
        if len(its) != len(p["its"]):
            return False, f"softreset_sweep: {len(its)} iterations logged, expected {len(p['its'])}"

        def stats_of(rd):
            return dict(SUM=[rd[f"AWB_SUM_{c}_LO"] | (rd[f"AWB_SUM_{c}_HI"] << 32) for c in "RGB"],
                        CNT=[rd[f"AWB_CNT_{c}"] for c in "RGB"])
        bad, cls_seq = [], {True: [], False: []}
        prev = dict(FRAMES_IN=0, FRAMES_OUT=0, FRAMES_DROPPED=0)
        n_cls = dict(aborted_ack=0, delivered_ack=0, aborted_noack=0, delivered_noack=0)
        for i, (it, sp) in enumerate(zip(its, p["its"])):
            rd = it["rd"]
            d_in, d_out, d_drop = (rd[k] - prev[k] for k in ("FRAMES_IN", "FRAMES_OUT", "FRAMES_DROPPED"))
            prev = {k: rd[k] for k in prev}
            s = stats_of(rd)
            st = rd["STATUS"]
            ack, N = sp["ack"], sp["N"]
            tag = f"it{i} N={N} ack={int(ack)}"
            if rd["FRAMES_IN"] != rd["FRAMES_OUT"] + rd["FRAMES_DROPPED"]:
                bad.append(f"{tag}: IN {rd['FRAMES_IN']} != OUT + DROPPED")
            if (d_in, d_out, d_drop) == (2, 1, 1):
                cls = "aborted"
                # no statistics published for the aborted frame: bank unchanged (P), stats_ready as before,
                # no overrun, no irq edge
                exp_st = (1 << ST_BITS["soft_abort"]) | (0 if ack else 1 << ST_BITS["stats_ready"])
                exp_s, exp_irq = p["P"], []
            elif (d_in, d_out, d_drop) == (2, 2, 0):
                cls = "delivered"
                if ack:
                    exp_st, exp_s = 1 << ST_BITS["stats_ready"], p["Q"]
                    exp_irq = [1]
                else:                              # previous bank still unacknowledged: frozen + overrun
                    exp_st = (1 << ST_BITS["stats_ready"]) | (1 << ST_BITS["stats_overrun"])
                    exp_s, exp_irq = p["P"], []
            else:
                bad.append(f"{tag}: counter deltas IN/OUT/DROP {d_in}/{d_out}/{d_drop}")
                continue
            n_cls[f"{cls}_{'ack' if ack else 'noack'}"] += 1
            cls_seq[ack].append((N, cls))
            if st != exp_st or s != exp_s or [x[0] for x in it["irq"]] != exp_irq:
                bad.append(f"{tag} ({cls}): STATUS 0x{st:x} (exp 0x{exp_st:x}) irq {it['irq']} stats "
                           f"{'Q' if s == p['Q'] else 'P' if s == p['P'] else 'other'}")
            if cls == "aborted" and p["profile"] == "always" and N >= 2 * p["W"] + 16:
                v.hit("soft_abort_after_stats_complete")
            if cls == "aborted" and not ack:
                v.hit("soft_abort_unacked_bank")
            if cls == "delivered":
                v.hit("soft_reset_after_delivery")
        # deterministic timing (always profile): one boundary per variant, aborted below, delivered above
        bounds = {}
        if p["profile"] == "always":
            for ack, seq in cls_seq.items():
                s_ = [c for _, c in sorted(seq)]
                k = s_.index("delivered") if "delivered" in s_ else len(s_)
                if s_[:k] != ["aborted"] * k or s_[k:] != ["delivered"] * (len(s_) - k) or k in (0, len(s_)):
                    bad.append(f"ack={int(ack)}: outcome not a single aborted->delivered boundary: {s_}")
                else:
                    bounds[int(ack)] = sorted(seq)[k][0]
            # the soft reset is itself an AXI-Lite write with random AW/W/B timing (review round 2, N7),
            # so the boundary may move by the AXI jitter between the two variants
            ns = sorted({sp["N"] for sp in p["its"]})
            step = max([b - a for a, b in zip(ns, ns[1:])] + [4])   # sweep resolution
            if 0 not in bounds or 1 not in bounds or abs(bounds[0] - bounds[1]) > step:
                bad.append(f"boundary differs with/without ack by more than one sweep step ({step}): {bounds}")
        ok = not bad
        return ok, (f"softreset_sweep: {len(its)} iterations, outcomes {n_cls}, first delivered N {bounds}; "
                    + "; ".join(bad[:4]))
    if p["kind"] == "gamma_midframe":
        gam = np.fromfile(os.path.join(d, "dump_gam.bin"), np.uint32).astype(np.int64)
        out = np.fromfile(os.path.join(d, "dump_out.bin"), np.uint32).astype(np.int64)
        off = sum(s["n"] for s in v.segments[:p["seg"]])
        n = p["n"]
        g = gam[off:off + n]
        o = out[off:off + n]
        if len(g) != n or len(o) != n:
            return False, "gamma_midframe: dump too short"
        a = p["ccm"][1].reshape(-1)
        old_v, new_v = p["old"][a], p["new"][a]
        gr, gg, gb = (g >> 16) & 255, (g >> 8) & 255, g & 255
        ok_rb = np.array_equal(gr, p["gam"][0].reshape(-1)) and np.array_equal(gb, p["gam"][2].reshape(-1))
        is_old, is_new = gg == old_v, gg == new_v
        legal = bool((is_old | is_new).all())
        diff = old_v != new_v
        # each LUT entry switches at most once, old -> new, in raster order
        mono = True
        seen_new = {}
        for i in np.nonzero(diff)[0]:
            ai = int(a[i])
            if is_new[i]:
                seen_new[ai] = True
            elif seen_new.get(ai):
                mono = False
                break
        n_old, n_new = int((diff & is_old).sum()), int((diff & is_new).sum())
        rgb8 = np.stack([gr, gg, gb]).reshape(3, 1, n)
        ref = R.pack_tdata(R.stage_csc(rgb8, p["cfg"]), p["cfg"]).reshape(-1)
        ok_out = np.array_equal(o & 0xFFFFFF, ref)
        ok = ok_rb and legal and mono and n_old > 0 and n_new > 0 and ok_out
        if ok:
            v.hit("gamma_write_midframe")
        return ok, (f"gamma_midframe: {n_old} px old / {n_new} px new table (distinct entries), legal={legal}, "
                    f"monotonic={mono}, R/B exact={ok_rb}, m_axis==CSC(dbg_gam)={ok_out}")
    return False, f"unknown post check {p['kind']}"


# --------------------------------------------------------------------------
# one run
# --------------------------------------------------------------------------
def make_vectors(spec, d):
    rng = np.random.default_rng(spec["seed"])
    v = Vec(d, spec["seed"], spec["tvalid"], spec["profile"])
    info = dict(source=spec["kind"], W=0, H=0, phase=0, raw_bits=0, mode=0)
    kind = spec["kind"]
    if kind == "synthetic":
        W, H = spec["W"], spec["H"]
        cfg = random_cfg(rng, W, H, spec["phase"], spec["raw_bits"], spec["mode"], spec["bypass_p"])
        raw, sk = scene(rng, W, H, cfg["RAW_BITS"])
        info.update(source=f"synthetic:{sk}")
        v.frame(raw, cfg, rng)
        if spec.get("second"):
            # 2nd frame: different size/config, its register writes overlap the drain of frame 1
            W2, H2 = int(rng.integers(2, 70)), int(rng.integers(2, 40))
            cfg2 = random_cfg(rng, W2, H2, bypass_p=0.2)
            cfg2["GAMMA"] = cfg["GAMMA"]
            raw2, _ = scene(rng, W2, H2, cfg2["RAW_BITS"])
            v.frame(raw2, cfg2, rng)
            # 3rd frame back-to-back with the same configuration (no register writes)
            raw3, _ = scene(rng, W2, H2, cfg2["RAW_BITS"])
            v.frame(raw3, cfg2, rng)
        v.check_regs()
    elif kind == "data":
        meta = spec["meta"]
        cfg = data_cfg(meta)
        raw = np.load(os.path.join(DATA_DIR, meta["raw"])).astype(np.int64)
        assert raw.shape == (cfg["HEIGHT"], cfg["WIDTH"]), (meta["name"], raw.shape)
        info.update(source=f"{meta.get('kind')}:{meta['name']}")
        v.frame(raw, cfg, rng, junk=False)
        v.check_regs()
    elif kind == "opencv":
        W, H = spec["W"], spec["H"]
        cfg = opencv_cfg(rng, W, H, spec["phase"], spec["raw_bits"])
        raw, sk = scene(rng, W, H, cfg["RAW_BITS"], kind="noise" if rng.random() < 0.5 else None)
        info.update(source=f"opencv:{sk}")
        v.frame(raw, cfg, rng)
        v.check_regs()
    elif kind == "error":
        W, H = spec["W"], spec["H"]
        cfg = random_cfg(rng, W, H)
        rb = cfg["RAW_BITS"]
        raws = [scene(rng, W, H, rb)[0] for _ in range(3)]
        beats = error_stream(spec["case"], *raws, rng, rb)
        info.update(source=f"error:{spec['case']}")
        frames, st = v.stream(beats, cfg, rng)
        v.check_regs()
        # the next good frame after the error must be bit-exact (fresh frame, new config)
        cfg2 = random_cfg(rng, W, H)
        v.frame(scene(rng, W, H, cfg2["RAW_BITS"])[0], cfg2, rng)
        v.idle_after = 64
        v.check_regs()
        spec["_guard"] = dict(st=st, n_frames=len(frames), n_valid=[f["n_valid"] for f in frames],
                              dropped=[f["dropped"] for f in frames])
    elif kind == "directed":
        directed(v, spec, rng)
        info.update(source=f"directed:{spec['case']}")
    elif kind == "throughput":
        W, H = spec["W"], spec["H"]
        cfg = random_cfg(rng, W, H, phase=0, raw_bits=12, mode=0)
        v.set_cfg(cfg)
        for _ in range(3):
            v.frame(scene(rng, W, H, 12)[0], cfg, rng)
        v.check_regs()
        info.update(source="throughput")
    elif kind == "misc":
        W, H = spec["W"], spec["H"]
        cfg = random_cfg(rng, W, H)
        v.frame(scene(rng, W, H, cfg["RAW_BITS"])[0], cfg, rng)
        v.check_regs()
        # read back every RW register, ID / VERSION; unmapped address reads 0
        for k, val in reg_values(cfg).items():
            v.read(k, val)
        v.read("ID", RESET["ID"])
        v.read("VERSION", RESET["VERSION"])
        # unmapped addresses read 0 (0xFC was used here until v2.5, but AF_DATA has lived there since
        # v1.7, so that read no longer reached the unmapped-address path)
        for a_ in (0x7C, 0x98, 0x9C):
            v.cmds.append(f"R {a_:x} 0 ffffffff unmapped")
        v.write("AF_IDX", 0x25)                       # AF_IDX read-back (the write / read path of the index)
        v.read("AF_IDX", 0x25)
        v.read("GAMMA_SEL", 2)
        # gamma readback through port B
        v.write("GAMMA_SEL", 1)
        v.write("GAMMA_ADDR", 5)
        v.read("GAMMA_DATA", int(cfg["GAMMA"][1][5]))
        v.read("GAMMA_ADDR", 5)
        v.write("GAMMA_SEL", 0)
        v.write("GAMMA_ADDR", 4095)
        v.read("GAMMA_DATA", int(cfg["GAMMA"][0][4095]))
        v.write("GAMMA_DATA", 77)                     # write + auto-increment wraps to 0
        v.read("GAMMA_ADDR", 0)
        v.write("GAMMA_ADDR", 4095)
        v.read("GAMMA_DATA", 77)
        v.gamma[0][4095] = 77
        # GAMMA_SEL = 3 (review round 2 N6): no table - writes ignored, ADDR not incremented, reads 0;
        # the register reads back 3; tables 0-2 untouched
        v.write("GAMMA_SEL", 2)
        v.write("GAMMA_ADDR", 10)
        v.write("GAMMA_DATA", 0x5A)
        v.gamma[2][10] = 0x5A
        v.write("GAMMA_SEL", 3)
        v.write("GAMMA_ADDR", 10)
        v.write("GAMMA_DATA", 0xA5)
        v.read("GAMMA_SEL", 3)
        v.read("GAMMA_ADDR", 10)
        v.read("GAMMA_DATA", 0)
        for s_ in (0, 1, 2):
            v.write("GAMMA_SEL", s_)
            v.write("GAMMA_ADDR", 10)
            v.read("GAMMA_DATA", int(v.gamma[s_][10]))
        v.hit("gamma_sel3")
        # CTRL.enable = 0: the frame must wait; re-enable -> it runs
        v.hit("enable_gating")
        v.work += W * H + 4 * W + 400
        v.write("CTRL", reg_values(cfg)["CTRL"] & ~1)
        v.live["CTRL"] = reg_values(cfg)["CTRL"] & ~1
        cfg_g = dict(cfg)
        cfg_g["GAMMA"] = [g.copy() for g in v.gamma]
        raw = scene(rng, W, H, cfg["RAW_BITS"])[0]
        beats = frame_beats(raw, cfg["RAW_BITS"], rng)
        t = R.run_chain(raw, cfg_g)
        v.cmds.append("S " + v._file("in", encode_beats(beats), np.uint32))
        v.cmds.append("IDLE 300")          # nothing may be accepted / come out while disabled
        v.read("FRAMES_IN", v.m["fin"])
        v.read("STATUS", 0)
        v.write("CTRL", reg_values(cfg)["CTRL"])
        v.live["CTRL"] = reg_values(cfg)["CTRL"]
        v._expect(t, raw.size, cfg_g)
        v.m["fin"] += 1
        v._complete(t["stats"])
        v.inflight = True
        v.pixels += raw.size
        v.check_regs()
        # soft reset with no frame in flight: datapath only (counters kept, no soft_abort, the AWB visible
        # bank keeps the last published statistics), next frame bit-exact
        v.hit("soft_reset_idle")
        v.write("CTRL", reg_values(cfg)["CTRL"] | 2)
        v.cmds.append("SYNC 40")
        v.read("CTRL", reg_values(cfg)["CTRL"])
        v.read("FRAMES_IN", v.m["fin"])
        v.read("AWB_CNT_G", v.m["stats"]["CNT"][1])
        v.frame(scene(rng, W, H, cfg["RAW_BITS"])[0], cfg_g, rng)
        v.check_regs()
        # byte strobes: partial writes merge into the old value; GAMMA_DATA needs wstrb[0]
        ccm0 = reg_values(cfg)["CCM0"]
        v.cmds.append(f"WS {ADDR['CCM0']:x} abcd 1")
        v.read("CCM0", (ccm0 & 0xFF00) | 0xCD)
        v.cmds.append(f"WS {ADDR['WIDTH']:x} 7ff 2")
        v.read("WIDTH", (W & 0xFF) | 0x700)
        v.write("GAMMA_ADDR", 9)
        v.cmds.append(f"WS {ADDR['GAMMA_DATA']:x} 55 e")
        v.read("GAMMA_ADDR", 9)
        v.cmds.append(f"WS {ADDR['STATUS']:x} {ACK_ALL:x} 0")
        v.cmds.append(f"R {ADDR['CYCLES']:x} 0 0 CYCLES")
        v.write("CCM0", ccm0)
        v.write("WIDTH", W)
        # directed: pure saturated red (R LUT all 255, G/B rows zero) -> Cr clips at 255
        cfg_red = dict(cfg_g)
        cfg_red["BYPASS"] = {k: 0 for k in BYPASS_ORDER}
        cfg_red["CCM"] = [1024, 0, 0, 0, 0, 0, 0, 0, 0]
        cfg_red["CSC_MODE"] = 0
        cfg_red["GAMMA"] = [np.full(4096, 255, np.int64), np.arange(4096) >> 4, np.arange(4096) >> 4]
        t = v.frame(scene(rng, W, H, cfg["RAW_BITS"], kind="flat")[0] | 0x200, cfg_red, rng)
        assert int(t["csc"][1].max()) == 255
        v.check_regs()
        info.update(source="misc")
    if kind != "directed":
        v.close()
    first = None
    if kind in ("synthetic", "opencv", "error", "throughput", "misc", "directed"):
        first = dict(W=spec["W"], H=spec["H"])
    else:
        first = dict(W=spec["meta"]["W"], H=spec["meta"]["H"])
    info.update(first)
    info["phase"] = spec.get("phase", spec.get("meta", {}).get("phase", 0))
    info["raw_bits"] = spec.get("raw_bits", spec.get("meta", {}).get("raw_bits", 12))
    info["mode"] = spec.get("mode", 1 if kind == "opencv" else 0)
    return v, info


def check_opencv(v, d):
    """RTL taps vs OpenCV: dbg_dem interior vs cv2 Bayer->RGB; m_axis YCrCb vs cv2 RGB2YCrCb(dbg_gam)."""
    import cv2
    out = np.fromfile(os.path.join(d, "dump_out.bin"), np.uint32)
    dem = np.fromfile(os.path.join(d, "dump_dem.bin"), np.uint64)
    gam = np.fromfile(os.path.join(d, "dump_gam.bin"), np.uint32)
    res = dict(dem_frames=0, dem_pass=0, dem_phases=[], ycc_pixels=0, ycc_mismatch=0, rgb_pixels=0, rgb_mismatch=0,
               ok=True, note="")
    if not (len(out) == len(gam) == len(dem)):
        res.update(ok=False, note=f"dump length mismatch out={len(out)} dem={len(dem)} gam={len(gam)}")
        return res
    off = 0
    for seg in v.segments:
        n = seg["n"]
        o, g, dm = out[off:off + n], gam[off:off + n], dem[off:off + n]
        off += n
        if len(o) < n:
            res.update(ok=False, note="dump too short")
            return res
        r8, g8, b8 = (g >> 16) & 255, (g >> 8) & 255, g & 255
        if seg["rgb_mode"]:
            exp = (r8 << 16) | (b8 << 8) | g8
            res["rgb_pixels"] += n
            res["rgb_mismatch"] += int(((o & 0xFFFFFF) != exp).sum())
        else:
            img = np.stack([r8, g8, b8], 1).astype(np.uint8).reshape(1, n, 3)
            ycc = cv2.cvtColor(img, cv2.COLOR_RGB2YCrCb).reshape(n, 3).astype(np.uint32)
            if seg.get("ycc422"):
                # 4:2:2 from the OpenCV 4:4:4 result: Cb at even x, Cr of x-1 at odd x
                x = np.arange(n) % seg["W"]
                c = ycc[:, 2].copy()
                odd = np.nonzero(x % 2 == 1)[0]
                c[odd] = ycc[odd - 1, 1]
                exp = (c << 8) | ycc[:, 0]
                res["ycc422_pixels"] = res.get("ycc422_pixels", 0) + n
            else:
                exp = (ycc[:, 1] << 16) | (ycc[:, 2] << 8) | ycc[:, 0]
            res["ycc_pixels"] += n
            res["ycc_mismatch"] += int(((o & 0xFFFFFF) != exp).sum())
        if seg.get("af") is not None:
            # AF filter stage vs OpenCV (v1.7): Y = cv2 RGB2YCrCb of the RTL gamma tap,
            # f = cv2.filter2D(Y, CV_16S, [-1 2 -1], BORDER_REFLECT_101) == twin af_filter, and the
            # zone sums of the OpenCV response == the twin AF statistics (== the RTL AF registers)
            a = seg["af"]
            W = seg["W"]
            img = np.stack([r8, g8, b8], 1).astype(np.uint8).reshape(a["H"], W, 3)
            yc = cv2.cvtColor(img, cv2.COLOR_RGB2YCrCb)[..., 0]
            fcv = cv2.filter2D(yc.astype(np.int16), cv2.CV_16S, np.array([[-1, 2, -1]], np.float32),
                               borderType=cv2.BORDER_REFLECT_101).astype(np.int64)
            ftw = R.af_filter(yc.astype(np.int64))
            res["af_frames"] = res.get("af_frames", 0) + 1
            res["af_pixels"] = res.get("af_pixels", 0) + int(fcv.size)
            res["af_filter_mismatch"] = res.get("af_filter_mismatch", 0) + int((fcv != ftw).sum())
            fv, ys = R.af_zone_sums(fcv, yc.astype(np.int64), a["cfg"])
            zbad = sum(int(p != q) for p, q in zip(fv + ys, a["fv"] + a["ys"]))
            res["af_zone_mismatch"] = res.get("af_zone_mismatch", 0) + zbad
            res["af_zones_nonzero"] = res.get("af_zones_nonzero", 0) + sum(1 for x in fv if x)
            if zbad or (fcv != ftw).any():
                res["ok"] = False
                res["note"] += f" af: {int((fcv != ftw).sum())} filter / {zbad} zone mismatches;"
        if seg["cv"] is not None:
            raw16, ph = seg["cv"]
            H, W = raw16.shape
            code = getattr(cv2, f"COLOR_Bayer{PHASE_NAMES[ph]}2RGB")
            ref = cv2.cvtColor(raw16, code).astype(np.int64)
            rtl = np.stack([(dm >> 24) & 4095, (dm >> 12) & 4095, dm & 4095], 1).astype(np.int64).reshape(H, W, 3)
            ok = bool(np.array_equal(ref[1:-1, 1:-1], rtl[1:-1, 1:-1]))
            res["dem_frames"] += 1
            res["dem_pass"] += int(ok)
            res["dem_phases"].append(ph)
            if not ok:
                res["ok"] = False
                res["note"] += f" dem phase {ph}: {int((ref[1:-1,1:-1] != rtl[1:-1,1:-1]).sum())} mismatches;"
    if res["ycc_mismatch"] or res["rgb_mismatch"]:
        res["ok"] = False
    return res


def run_one(args):
    spec, obj, keep, cov = args
    d = os.path.join(WORK, spec["name"])
    shutil.rmtree(d, ignore_errors=True)
    t0 = time.time()
    v, info = make_vectors(spec, d)
    tgen = time.time() - t0
    exe = os.path.join(obj, "Visp_top")
    t1 = time.time()
    p = subprocess.run([exe, d], capture_output=True, text=True, timeout=3600)
    tsim = time.time() - t1
    m = re.search(r"^RESULT (.*)$", p.stdout, re.M)
    res = {}
    if m:
        for kv in m.group(1).split():
            k, _, val = kv.partition("=")
            res[k] = val
    passed = p.returncode == 0 and res.get("pass") == "1"
    if v.no_cv:
        cvres = dict(dem_frames=0, dem_pass=0, dem_phases=[], ycc_pixels=0, ycc_mismatch=0, rgb_pixels=0,
                     rgb_mismatch=0, ok=True, note="(soft-reset run: dumps not frame-aligned, OpenCV check skipped)")
    else:
        cvres = check_opencv(v, d)
    if not cvres["ok"]:
        passed = False
    post_ok, post_note = (True, "")
    if passed:
        try:
            post_ok, post_note = post_check(v, d)
        except Exception as e:        # a broken post-check is a failure, never a silent pass
            post_ok, post_note = False, f"post-check error: {e!r}"
        if not post_ok:
            passed = False
            cvres["note"] += " " + post_note
    rec = dict(name=spec["name"], kind=spec["kind"], profile=spec["profile"], tvalid=spec["tvalid"], info=info,
               pixels=v.pixels, frames=v.n_frames, result=res, passed=passed, stderr=p.stderr[-3000:],
               cov=v.cov, fc=v.fc, post=post_note, opencv=cvres, tgen=tgen, tsim=tsim, guard=spec.get("_guard"),
               phases=[info["phase"]], case=spec.get("case"), af=v.af)
    if cov and os.path.exists(os.path.join(d, "coverage.dat")):
        shutil.copy(os.path.join(d, "coverage.dat"), os.path.join(WORK, "cov_" + spec["name"] + ".dat"))
    if passed and not keep:
        shutil.rmtree(d, ignore_errors=True)
    else:
        for f in glob.glob(os.path.join(d, "*.bin")):
            if os.path.getsize(f) > 4_000_000:
                os.remove(f)
    status = "PASS" if passed else "FAIL"
    print(f"[{status}] {spec['name']:<60} px={v.pixels:>8} cyc={res.get('cycles','?'):>9} "
          f"mism={res.get('mismatches','?')}/{res.get('extra','?')}/{res.get('reg_mismatches','?')} "
          f"gen={tgen:.1f}s sim={tsim:.1f}s", flush=True)
    if post_note and passed:
        print("   " + post_note, flush=True)
    if not passed:
        print("   " + (p.stderr[-1500:] + " " + cvres["note"]).replace("\n", "\n   "), flush=True)
    return rec


# --------------------------------------------------------------------------
# gates
# --------------------------------------------------------------------------
def write_reports(recs, runtime):
    rep = os.path.join(ROOT, "reports")
    os.makedirs(rep, exist_ok=True)
    with open(os.path.join(rep, "bitexact_matrix.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["run", "frame_source", "W", "H", "phase", "raw_bits", "mode", "profile", "tvalid_pct", "frames",
                    "pixels", "mismatches", "cycles", "pass"])
        for r in recs:
            i, res = r["info"], r["result"]
            mism = sum(int(res.get(k, 0) or 0) for k in ("mismatches", "extra", "reg_mismatches"))
            w.writerow([r["name"], i["source"], i["W"], i["H"], PHASE_NAMES[i["phase"]], i["raw_bits"], i["mode"],
                        r["profile"], r["tvalid"], r["frames"], r["pixels"], mism, res.get("cycles", ""),
                        int(r["passed"])])

    normal = [r for r in recs if r["kind"] != "error"]
    errs = [r for r in recs if r["kind"] == "error"]
    tot_px = sum(r["pixels"] for r in normal)
    syn = [r for r in normal if r["kind"] == "synthetic"]
    data = [r for r in normal if r["kind"] == "data"]
    real = [r for r in data if r["info"]["source"].startswith("real:")]
    met = dict(runs=len(normal), runs_passed=sum(r["passed"] for r in normal), pixels=tot_px,
               synthetic_frame_sizes=len({(r["info"]["W"], r["info"]["H"]) for r in syn}),
               synthetic_runs=len(syn), data_runs=len(data), real_raw_runs=len(real),
               real_raw_phases=sorted({r["info"]["phase"] for r in real}),
               real_raw_sizes=sorted({f"{r['info']['W']}x{r['info']['H']}" for r in real}),
               profiles=sorted({r["profile"] for r in normal}), raw_bits=sorted({r["info"]["raw_bits"] for r in normal}),
               modes=sorted({r["info"]["mode"] for r in normal}), phases=sorted({r["info"]["phase"] for r in normal}),
               max_frame=max((r["info"]["W"] * r["info"]["H"] for r in normal), default=0),
               directed_runs=sum(1 for r in normal if r["kind"] == "directed"),
               failed=[r["name"] for r in normal if not r["passed"]], runtime_s=round(runtime, 1))
    # real-RAW requirement (acceptance: >= 3 real crops, all 4 CFA phases).  Waived only when
    # make data wrote build/data/SYNTHETIC_ONLY (data/ext missing), and then said so in the note.
    syn_only = os.path.exists(SYN_ONLY_FLAG)
    real_ok = met["real_raw_runs"] >= 3 and len(met["real_raw_phases"]) == 4
    met["synthetic_only"] = syn_only
    met["real_raw_requirement"] = "met" if real_ok else ("waived: synthetic-only" if syn_only else "NOT MET")
    ok = (met["runs"] > 0 and met["runs_passed"] == met["runs"] and met["synthetic_frame_sizes"] >= 20
          and (real_ok or syn_only))
    note = (f"{met['runs_passed']}/{met['runs']} runs, {tot_px} px bit-exact "
            f"({met['synthetic_frame_sizes']} synthetic sizes, {len(real)} real-RAW runs, "
            f"{met['directed_runs']} directed)")
    if not real_ok:
        note += (" -- synthetic-only: no real-RAW data (build/data/SYNTHETIC_ONLY)" if syn_only else
                 f" -- FAIL: only {len(real)} real-RAW runs / phases {met['real_raw_phases']} "
                 "(need >= 3 runs and all 4 phases; run make data with data/ext present)")
    write_gate("bitexact", ok, met, note)

    emet = dict(cases=len(errs), passed=sum(r["passed"] for r in errs),
                case_names=[r["case"] for r in errs], failed=[r["name"] for r in errs if not r["passed"]],
                guard_model=[dict(case=r["case"], **(r["guard"]["st"] if r["guard"] else {})) for r in errs])
    write_gate("error_injection", len(errs) >= 8 and emet["passed"] == len(errs), emet,
               f"{emet['passed']}/{len(errs)} error-injection cases (sticky, counters, prefix, next frame)")

    # functional coverage
    bins = {}
    for p_ in range(4):
        for reg in ("border", "interior"):
            for pr in PROFILES:
                bins[f"phase{p_}_{reg}_{pr}"] = 0
    for r in recs:
        if not r["passed"]:
            continue
        ph, pr = r["info"]["phase"], r["profile"]
        c = r["cov"]
        bins[f"phase{ph}_border_{pr}"] += c["fire_border"] + c["nofire_border"]
        bins[f"phase{ph}_interior_{pr}"] += c["fire_interior"] + c["nofire_interior"]
    dpc = dict(dpc_fire_border=0, dpc_fire_interior=0, dpc_nofire_border=0, dpc_nofire_interior=0)
    for r in recs:
        if r["passed"]:
            for k in ("fire_border", "fire_interior", "nofire_border", "nofire_interior"):
                dpc["dpc_" + k] += r["cov"][k]
    extra_bins = {}
    for rb in (10, 12):
        for md in (0, 1):
            extra_bins[f"raw{rb}_mode{md}"] = sum(1 for r in recs if r["passed"] and r["info"]["raw_bits"] == rb
                                                  and r["info"]["mode"] == md)
    for case in sorted({r["case"] for r in errs}):
        extra_bins[f"err_{case}"] = sum(1 for r in errs if r["case"] == case and r["passed"])
    # spec corner bins (review round 1, F13): computed from the twin's intermediate taps and the
    # directed tests' verified outcomes; every bin must be hit by a passing run
    corner = ["bypass_" + k for k in BYPASS_ORDER] + [
        "wb_saturate", "ccm_clamp_low", "ccm_clamp_high", "csc_clip_cr", "csc_cb_at_255",
        "width_2", "width_3", "height_2", "height_3", "width_2048", "height_2048", "size_2048x2048",
        "size_change_between_frames", "raw_bits_other",
        "cfg_write_during_drain", "cfg_write_during_input", "gamma_write_midframe",
        "stats_freeze_overrun", "status_overrun_seen",
        "stats_ack_before_eof", "stats_ack_same_cycle_as_eof", "stats_ack_after_eof_freeze",
        "enable_gating", "held_sof_waits_enable",
        "soft_reset_idle", "soft_abort_during_input", "soft_abort_during_drain", "soft_reset_while_stalled",
        "soft_reset_eof_in_output_buffer",
        "soft_abort_after_stats_complete", "soft_abort_unacked_bank", "soft_reset_after_delivery",
        "soft_reset_held_sof", "gamma_sel3",
        "csc_422_odd_width", "csc_422_even_width", "lsc_active", "lsc_gain_clamp"]
    for k in corner:
        extra_bins["corner_" + k] = sum(r.get("fc", {}).get(k, 0) for r in recs if r["passed"])
    allb = {**bins, **dpc, **extra_bins}
    hit = sum(1 for v in allb.values() if v > 0)
    write_gate("func_coverage", hit == len(allb), dict(bins=allb, hit=hit, total=len(allb),
               missing=[k for k, v in allb.items() if v == 0]), f"{hit}/{len(allb)} bins hit")

    # OpenCV
    cv_recs = [r for r in recs if r["opencv"]["dem_frames"] > 0]
    dem_frames = sum(r["opencv"]["dem_frames"] for r in recs)
    dem_pass = sum(r["opencv"]["dem_pass"] for r in recs)
    phases = sorted({p for r in recs for p in r["opencv"]["dem_phases"]})
    rbs = sorted({r["info"]["raw_bits"] for r in cv_recs})
    ycc_px = sum(r["opencv"]["ycc_pixels"] for r in recs)
    ycc_bad = sum(r["opencv"]["ycc_mismatch"] for r in recs)
    rgb_px = sum(r["opencv"]["rgb_pixels"] for r in recs)
    rgb_bad = sum(r["opencv"]["rgb_mismatch"] for r in recs)
    ocv = dict(dem_frames=dem_frames, dem_frames_pass=dem_pass, dem_phases=phases, dem_raw_bits=rbs,
               ycc_pixels=ycc_px, ycc_mismatch=ycc_bad, ycc_frames_runs=sum(1 for r in recs if r["opencv"]["ycc_pixels"]),
               rgb_passthrough_pixels=rgb_px, rgb_passthrough_mismatch=rgb_bad)
    ok = dem_frames >= 8 and dem_pass == dem_frames and phases == [0, 1, 2, 3] and rbs == [10, 12] \
        and ycc_bad == 0 and rgb_bad == 0 and ycc_px > 0
    # AF (v1.7): register read-backs == twin (part of every run's pass/fail), filter stage == OpenCV
    af_frames = sum(r["opencv"].get("af_frames", 0) for r in recs)
    af_px = sum(r["opencv"].get("af_pixels", 0) for r in recs)
    af_fbad = sum(r["opencv"].get("af_filter_mismatch", 0) for r in recs)
    af_zbad = sum(r["opencv"].get("af_zone_mismatch", 0) for r in recs)
    af_runs = [r for r in recs if r.get("af", {}).get("checks")]
    af_ok_runs = [r for r in af_runs if r["passed"]]
    afm = dict(runs=len(af_runs), runs_passed=len(af_ok_runs),
               register_checks=sum(r["af"]["checks"] for r in af_ok_runs),
               register_checks_nonzero_fv=sum(r["af"]["nonzero_checks"] for r in af_ok_runs),
               profiles=sorted({r["profile"] for r in af_ok_runs}), seeds=len(af_ok_runs),
               opencv_frames=af_frames, opencv_pixels=af_px, opencv_filter_mismatch=af_fbad,
               opencv_zone_mismatch=af_zbad,
               opencv_zones_nonzero=sum(r["opencv"].get("af_zones_nonzero", 0) for r in recs))
    af_gate_ok = (len(af_ok_runs) == len(af_runs) and afm["register_checks_nonzero_fv"] >= 8
                  and len(afm["profiles"]) >= 3 and af_frames >= 8 and af_fbad == 0 and af_zbad == 0)
    write_gate("af_stats", af_gate_ok, afm,
               f"AF registers == twin in {afm['register_checks']} read-backs ({afm['register_checks_nonzero_fv']} with "
               f"FV != 0) over {len(af_ok_runs)} runs / {len(afm['profiles'])} back-pressure profiles; "
               f"cv2.filter2D [-1 2 -1] == twin on {af_px - af_fbad}/{af_px} px ({af_frames} frames), zone sums "
               f"{af_zbad} mismatches")
    write_gate("rtl_opencv", ok, ocv, f"dbg_dem==cv2 Bayer2RGB on {dem_pass}/{dem_frames} frames; "
               f"m_axis==cv2 RGB2YCrCb(dbg_gam) on {ycc_px - ycc_bad}/{ycc_px} px")

    # throughput
    rows = []
    for r in recs:
        if r["kind"] != "throughput" or not r["passed"]:
            continue
        sofs = [int(x) for x in r["result"].get("sof_cycles", "").split(",") if x]
        W, H = r["info"]["W"], r["info"]["H"]
        periods = [b - a for a, b in zip(sofs, sofs[1:])]
        if periods:
            per = min(periods)
            rows.append(dict(W=W, H=H, pixels=W * H, cycles_per_frame=per, overhead=per - W * H,
                             efficiency=round(W * H / per, 5)))
    with open(os.path.join(rep, "throughput.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["W", "H", "pixels", "cycles_per_frame", "overhead", "efficiency"])
        w.writeheader()
        for row in rows:
            w.writerow(row)
    with open(os.path.join(rep, "gates", "bitexact.json")) as f:
        g = json.load(f)
    g["metrics"]["throughput"] = rows
    with open(os.path.join(rep, "gates", "bitexact.json"), "w") as f:
        json.dump(g, f, indent=1)
    for row in rows:
        print(f"throughput {row['W']}x{row['H']}: {row['cycles_per_frame']} cycles/frame "
              f"(overhead {row['overhead']}), efficiency {row['efficiency']:.4f}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--obj", default=os.path.join(ROOT, "build", "verilator", "obj"))
    ap.add_argument("--only", default=None)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--coverage", action="store_true", help="coverage subset on the --coverage-line build, no gates")
    ap.add_argument("--no-gates", action="store_true")
    a = ap.parse_args()
    specs = build_specs(quick=a.quick or a.coverage)
    if a.coverage:
        # representative subset: every small synthetic run, all error cases, misc, opencv small, data 160x120
        full = build_specs(quick=False)
        specs = [s for s in full if s["kind"] in ("error", "misc", "directed")
                 or (s["kind"] in ("synthetic", "opencv") and s["W"] * s["H"] <= 160 * 120)
                 or (s["kind"] == "throughput" and s["W"] == 64)]
    if a.only:
        specs = [s for s in specs if re.search(a.only, s["name"])]
    # big frames first so the pool stays busy
    specs.sort(key=lambda s: -(s.get("W", s.get("meta", {}).get("W", 0)) * s.get("H", s.get("meta", {}).get("H", 0))))
    os.makedirs(WORK, exist_ok=True)
    t0 = time.time()
    print(f"{len(specs)} runs, {a.jobs} jobs", flush=True)
    with mp.Pool(a.jobs) as pool:
        recs = list(pool.imap_unordered(run_one, [(s, a.obj, a.keep, a.coverage) for s in specs]))
    runtime = time.time() - t0
    recs.sort(key=lambda r: r["name"])
    with open(os.path.join(WORK, "results.json"), "w") as f:
        json.dump(recs, f, indent=1, default=str)
    npass = sum(r["passed"] for r in recs)
    print(f"{npass}/{len(recs)} runs passed in {runtime:.0f} s")
    if not (a.coverage or a.no_gates or a.only or a.quick):
        write_reports(recs, runtime)
    return 0 if npass == len(recs) else 1


if __name__ == "__main__":
    sys.exit(main())
