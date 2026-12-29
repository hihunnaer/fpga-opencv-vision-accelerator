"""Scoreboard (predictor + comparator) and coverage collector.

Expected results come from golden/ccl_model.pipeline(..., max_labels=MAX_LABELS, min_area=...) on the frame the
video monitor reconstructed with the configuration latched at SOF. Comparison is exact and in order: blob list
(emission order), blob_count, labels_used, overflow, framing_err, frame_id. The RO registers read through the
AXI-Lite agent are checked against the last completed frame whenever the DUT is quiescent. Every ok frame without
overflow is additionally cross-checked against OpenCV (multiset).
"""
from __future__ import annotations

import collections
import os

import cocotb
import numpy as np
from pyuvm import ConfigDB, uvm_analysis_port, uvm_component, uvm_subscriber

import ccl_coverage as cov
from ccl_common import ADDR2REG, MAX_LABELS, REG, RO_REGS, RW_REGS, VERSION
from golden import ccl_model as M

Imp = uvm_subscriber.uvm_AnalysisImp
INJECT = os.environ.get("CCL_TB_INJECT", "0") == "1"   # TB self-check: corrupt one expected frame
_injected = []


class Expected:
    def __init__(self, ftxn):
        self.ftxn = ftxn
        self.frame_id = ftxn.idx % 256
        self.status = ftxn.status
        self.res = None
        self.mask = None
        self.blobs = []
        self.labels_used = None   # None: not predictable (aborted frame with MORPH_EN=1)
        self.overflow = None
        self.stall = None         # None: not predicted (aborted frames, see report)
        self.framing_err = 0 if ftxn.status == "ok" else 1
        self.stall_bounds = None  # (lo, hi) for aborted frames with MORPH_EN=0


def predict(ftxn):
    e = Expected(ftxn)
    c = ftxn.cfg
    img, n = ftxn.image()
    if ftxn.status == "ok":
        m = M.binarize(img, c["THRESH"], c["POLARITY"], c["MASK_MODE"])
        if c["MORPH_EN"]:
            m = M.morph_open3(m)
        r = M.ccl_stream(m, max_labels=MAX_LABELS, min_area=c["MIN_AREA"])
        e.res, e.mask = r, m
        e.blobs = [tuple(int(v) for v in b) for b in r["blobs"]]
        e.labels_used = r["labels_used"]
        e.overflow = int(r["overflow"])
        e.stall = r["stall_cycles"]
    elif not c["MORPH_EN"]:
        # aborted frame: the core saw exactly the first n pixels (no morph latency); background pixels never
        # allocate, so the prefix padded with background predicts labels_used / overflow exactly.
        m = M.binarize(img, c["THRESH"], c["POLARITY"], c["MASK_MODE"]).ravel()
        m[n:] = 0
        r = M.ccl_stream(m.reshape(img.shape), max_labels=MAX_LABELS, min_area=c["MIN_AREA"])
        e.res = r
        e.labels_used = r["labels_used"]
        e.overflow = int(r["overflow"])
        # STALL_CYCLES of an aborted frame ("stalls up to the abort", spec 3.4) is bounded by the model:
        #   lo = stalls of the frame made of the complete rows of the prefix (excludes the last pixel's micro-ops)
        #   hi = stalls of the full frame with the remainder padded with background (all costs are >= 0 and causal)
        W, H = ftxn.W, ftxn.H
        full_rows = n // W
        lo = M.ccl_stream(m.reshape(img.shape)[:full_rows], max_labels=MAX_LABELS)["stall_cycles"] \
            if full_rows > 0 else 0
        e.stall_bounds = (lo, r["stall_cycles"]) if n > 0 else (0, 0)
    if INJECT and ftxn.idx >= 3 and e.blobs and not _injected:
        _injected.append(ftxn.idx)
        b = list(e.blobs[-1])
        b[5] += 1                   # TB self-check: perturb sum_x of one blob; the scoreboard must flag it
        e.blobs[-1] = tuple(b)
    return e


class FrameResult:
    """Scoreboard -> coverage collector transaction."""

    def __init__(self, exp, group):
        self.exp, self.group = exp, group


class Scoreboard(uvm_component):
    def build_phase(self):
        self.frame_imp = Imp("frame_imp", self, self.write_frame)
        self.sof_imp = Imp("sof_imp", self, self.write_sof)
        self.stray_imp = Imp("stray_imp", self, self.write_stray)
        self.group_imp = Imp("group_imp", self, self.write_group)
        self.axil_imp = Imp("axil_imp", self, self.write_axil)
        self.result_ap = uvm_analysis_port("result_ap", self)
        self.mirror = ConfigDB().get(self, "", "REG_MIRROR")
        self.exp_q = collections.deque()
        self.act_q = collections.deque()
        self.marker_event = cocotb.triggers.Event()
        self.starts = 0
        self.markers = 0
        self.frames_ok = 0
        self.frames_aborted = 0
        self.mismatches = 0
        self.stall_mismatches = 0
        self.reg_mismatches = 0
        self.reg_checks = 0
        self.reg_unchecked = 0
        self.cv_checks = 0
        self.cv_mismatches = 0
        self.blobs_checked = 0
        self.strays = 0
        self.status_framing = 0
        self.status_ovf = 0
        self.last = None
        self.aborted_stalls = []   # (dut stall, frame info) for aborted frames (reported, not checked)
        self.errors = []

    # ------------------------------------------------------------------ inputs
    def write_sof(self, ftxn):
        self.starts += 1

    def write_stray(self, t):
        self.strays += 1
        self.status_framing = 1
        cov.sample_framing("stray")

    def write_frame(self, ftxn):
        self.exp_q.append(predict(ftxn))
        self._compare()

    def write_group(self, g):
        self.markers += 1
        self.act_q.append(g)
        self._compare()
        self.marker_event.set()

    # ------------------------------------------------------------------ compare
    def _err(self, msg):
        self.mismatches += 1
        self.errors.append(msg)
        if len(self.errors) <= 20:
            self.logger.error(msg)

    def _compare(self):
        while self.exp_q and self.act_q:
            e = self.exp_q.popleft()
            g = self.act_q.popleft()
            f = e.ftxn
            where = (f"frame#{f.idx} {f.W}x{f.H} status={f.status} cfg={f.cfg}")
            bad = []
            if g.error:
                bad.append(g.error)
            if g.frame_id != e.frame_id:
                bad.append(f"frame_id {g.frame_id} != {e.frame_id}")
            if g.framing_err != e.framing_err:
                bad.append(f"framing_err {g.framing_err} != {e.framing_err}")
            if e.overflow is not None and g.overflow != e.overflow:
                bad.append(f"overflow {g.overflow} != {e.overflow}")
            if e.labels_used is not None and g.labels_used != e.labels_used:
                bad.append(f"labels_used {g.labels_used} != {e.labels_used}")
            if g.blob_count != len(e.blobs):
                bad.append(f"blob_count {g.blob_count} != {len(e.blobs)}")
            if g.blobs != e.blobs:
                diff = next((i for i, (a, b) in enumerate(zip(g.blobs, e.blobs)) if a != b),
                            min(len(g.blobs), len(e.blobs)))
                bad.append(f"blob list differs at index {diff}: got "
                           f"{g.blobs[diff] if diff < len(g.blobs) else None} exp "
                           f"{e.blobs[diff] if diff < len(e.blobs) else None} (n got={len(g.blobs)} "
                           f"exp={len(e.blobs)})")
            if g.pad:
                bad.append(f"marker M1 reserved bits 0x{g.pad:X} != 0")
            if bad:
                self._err(f"MISMATCH {where}: " + "; ".join(bad))
                np.save(f"mismatch_frame{f.idx}.npy", f.image()[0])
            self.blobs_checked += len(e.blobs)
            if e.status == "ok":
                self.frames_ok += 1
                if not e.overflow:
                    self.cv_checks += 1
                    cvb = M.opencv_blobs(e.mask, f.cfg["MIN_AREA"])
                    if not M.multiset_equal(cvb, e.blobs):
                        self.cv_mismatches += 1
                        self._err(f"OPENCV MISMATCH {where}: model {len(e.blobs)} blobs vs cv2 {len(cvb)}")
            else:
                self.frames_aborted += 1
                cov.sample_framing(e.status)
            # sticky STATUS prediction
            if e.framing_err:
                self.status_framing = 1
            if g.overflow:
                self.status_ovf = 1
            self.last = (e, g)
            cov.sample_cfg(cov.cfg_modes(f.cfg))
            self.result_ap.write(FrameResult(e, g))

    # ------------------------------------------------------------------ register checks
    def quiescent(self):
        return self.starts == self.markers and not self.exp_q and not self.act_q

    def write_axil(self, t):
        name = ADDR2REG.get(t.addr & 0xFC)   # the bank decodes addr[7:2]
        if t.is_write:
            if name == "STATUS":
                if t.strb & 1:
                    if t.data & 1:
                        self.status_framing = 0
                    if t.data & 2:
                        self.status_ovf = 0
                cov.sample_reg("w1c_status")
            elif name in RO_REGS:
                cov.sample_reg("wr_ro_ignored")
            return
        cov.sample_reg(f"rd_{name}" if name else "rd_unmapped")
        exp = None
        if name is None:
            exp = 0
        elif name in RW_REGS:
            exp = self.mirror.val[name]
        elif name == "VERSION":
            exp = VERSION
        elif not self.quiescent():
            self.reg_unchecked += 1
            return
        elif name == "FRAME_COUNT":
            exp = self.markers
        elif name == "STATUS":
            exp = self.status_framing | (self.status_ovf << 1)
        elif self.last is None:
            exp = 0
        else:
            e, g = self.last
            if name == "BLOB_COUNT":
                exp = len(e.blobs)
            elif name == "LABELS_USED":
                exp = e.labels_used if e.labels_used is not None else g.labels_used
            elif name == "STALL_CYCLES":
                if e.stall is None:
                    self.aborted_stalls.append(dict(stall=t.data, frame=e.ftxn.idx, status=e.status,
                                                    prefix=len(e.ftxn.pixels), bounds=e.stall_bounds))
                    if e.stall_bounds is None:
                        self.reg_unchecked += 1
                        return
                    self.reg_checks += 1
                    lo, hi = e.stall_bounds
                    if not lo <= t.data <= hi:
                        self.stall_mismatches += 1
                        self.reg_mismatches += 1
                        self._err(f"REG MISMATCH STALL_CYCLES (aborted frame#{e.ftxn.idx}): {t.data} not in "
                                  f"model bounds [{lo}, {hi}]")
                    return
                exp = e.stall
        self.reg_checks += 1
        if t.data != exp:
            if name == "STALL_CYCLES":
                self.stall_mismatches += 1
            self.reg_mismatches += 1
            e = self.last[0] if self.last else None
            self._err(f"REG MISMATCH {name}: got {t.data} exp {exp}"
                      + (f" (last frame#{e.ftxn.idx} {e.ftxn.W}x{e.ftxn.H} {e.status})" if e else ""))

    def check_phase(self):
        if self.exp_q or self.act_q:
            self._err(f"unmatched at end of test: {len(self.exp_q)} expected frames, {len(self.act_q)} "
                      f"record groups")

    def summary(self):
        return dict(frames=self.frames_ok + self.frames_aborted, frames_ok=self.frames_ok,
                    frames_aborted=self.frames_aborted, markers=self.markers, mismatches=self.mismatches,
                    reg_checks=self.reg_checks, reg_mismatches=self.reg_mismatches,
                    reg_unchecked=self.reg_unchecked, stall_mismatches=self.stall_mismatches,
                    blobs_checked=self.blobs_checked, opencv_checks=self.cv_checks,
                    opencv_mismatches=self.cv_mismatches, stray_beats=self.strays,
                    first_errors=self.errors[:10])


class CoverageCollector(uvm_subscriber):
    """Samples the per-frame coverage model from FrameResult transactions and logs the closure curve."""

    def build_phase(self):
        self.curve = []  # (frames sampled, total coverage %)
        self.nframes = 0

    def write(self, r):
        e, g = r.exp, r.group
        self.nframes += 1
        if e.status == "ok":
            cov.sample_frame(cov.frame_sample_from(e.res, e.ftxn.W, e.ftxn.H, g.bp))
        self.curve.append((self.nframes, round(cov.total_percent(), 3)))
