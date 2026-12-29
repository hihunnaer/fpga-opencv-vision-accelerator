"""Functional coverage model (cocotb-coverage), sampled once per frame from the golden model's statistics.

Coverage tree (prefix "ccl"):
  ccl.frame.blobs            blobs per frame                {0, 1, 2-10, 11-100, >100}
  ccl.frame.merges_row_max   max unions in one row           {0, 1, 2-3, >=4}
  ccl.frame.chain_depth      max find depth in the frame     {0 (no chain), 1, 2, 3, >=4}
  ccl.frame.label_occupancy  labels_used deciles of 255      {d0..d9, overflow}
  ccl.frame.border           blob touching the frame border  {none, some}
  ccl.frame.backpressure     record-agent knob               {none, low, high}
  ccl.frame.size             (non-exclusive)                 {min (1xN/Nx1), odd, max (64 wide or tall)}
  ccl.frame.depth_x_bp       cross chain_depth x backpressure (15 bins)
  ccl.cfg.mode               (non-exclusive)                 {thresh_pol0, thresh_pol1, mask_mode, morph, min_area}
  ccl.framing.kind           malformed-stream kinds          {early_eol, late_eol, mid_sof, stray}
  ccl.regs.access            AXI-Lite accesses               {read of each of the 13 registers, read unmapped,
                                                              write RO (ignored), W1C STATUS}
No bins are excluded: every bin is reachable on the MAX_W=64 / MAX_LABELS=256 build (see docs/pyuvm_vs_sv_uvm.md
and reports/coverage/functional.txt for the >=4 chain-depth construction).
"""
from __future__ import annotations

from cocotb_coverage import coverage as cc

from ccl_common import BP_LEVELS, MAX_LABELS, MAX_W

BLOB_BINS = ["0", "1", "2-10", "11-100", ">100"]
MERGE_BINS = ["0", "1", "2-3", ">=4"]
DEPTH_BINS = ["0", "1", "2", "3", ">=4"]
OCC_BINS = [f"d{i}" for i in range(10)] + ["overflow"]
BORDER_BINS = ["none", "some"]
SIZE_BINS = ["min", "odd", "max"]
CFG_BINS = ["thresh_pol0", "thresh_pol1", "mask_mode", "morph", "min_area"]
FRAMING_BINS = ["early_eol", "late_eol", "mid_sof", "stray"]
REG_BINS = ["rd_THRESH", "rd_POLARITY", "rd_MASK_MODE", "rd_MORPH_EN", "rd_MIN_AREA", "rd_WIDTH", "rd_HEIGHT",
            "rd_BLOB_COUNT", "rd_LABELS_USED", "rd_STALL_CYCLES", "rd_FRAME_COUNT", "rd_STATUS", "rd_VERSION",
            "rd_unmapped", "wr_ro_ignored", "w1c_status"]

# Bins proven unreachable and therefore excluded (bin -> argument). Empty: all bins are reachable.
EXCLUDED = {}


def blob_bin(n):
    if n == 0:
        return "0"
    if n == 1:
        return "1"
    if n <= 10:
        return "2-10"
    if n <= 100:
        return "11-100"
    return ">100"


def merge_bin(m):
    return "0" if m == 0 else "1" if m == 1 else "2-3" if m <= 3 else ">=4"


def depth_bin(d):
    return str(d) if d <= 3 else ">=4"


def occ_bin(labels_used, overflow):
    if overflow:
        return "overflow"
    cap = MAX_LABELS - 1
    return f"d{min(9, labels_used * 10 // cap)}"


def size_bins(w, h):
    s = set()
    if w == 1 or h == 1:
        s.add("min")
    if (w % 2 == 1 and w > 1) or (h % 2 == 1 and h > 1):
        s.add("odd")
    if w == MAX_W or h == MAX_W:
        s.add("max")
    return s


def _in(v, b):
    return b in v


class FrameSample:
    def __init__(self, blobs, merges, depth, occ, border, bp, size):
        self.blobs, self.merges, self.depth, self.occ = blobs, merges, depth, occ
        self.border, self.bp, self.size = border, bp, size


@cc.CoverPoint("ccl.frame.blobs", xf=lambda s: s.blobs, bins=BLOB_BINS)
@cc.CoverPoint("ccl.frame.merges_row_max", xf=lambda s: s.merges, bins=MERGE_BINS)
@cc.CoverPoint("ccl.frame.chain_depth", xf=lambda s: s.depth, bins=DEPTH_BINS)
@cc.CoverPoint("ccl.frame.label_occupancy", xf=lambda s: s.occ, bins=OCC_BINS)
@cc.CoverPoint("ccl.frame.border", xf=lambda s: s.border, bins=BORDER_BINS)
@cc.CoverPoint("ccl.frame.backpressure", xf=lambda s: s.bp, bins=list(BP_LEVELS))
@cc.CoverPoint("ccl.frame.size", xf=lambda s: s.size, bins=SIZE_BINS, rel=_in, inj=False)
@cc.CoverCross("ccl.frame.depth_x_bp", items=["ccl.frame.chain_depth", "ccl.frame.backpressure"])
def sample_frame(s):
    pass


@cc.CoverPoint("ccl.cfg.mode", xf=lambda s: s, bins=CFG_BINS, rel=_in, inj=False)
def sample_cfg(s):
    pass


@cc.CoverPoint("ccl.framing.kind", xf=lambda k: k, bins=FRAMING_BINS)
def sample_framing(k):
    pass


@cc.CoverPoint("ccl.regs.access", xf=lambda k: k, bins=REG_BINS)
def sample_reg(k):
    pass


def frame_sample_from(res, W, H, bp):
    """Build the per-frame sample from a golden-model result (ccl_model.ccl_stream dict)."""
    blobs = res["blobs"]
    border = "some" if any(b[0] == 0 or b[1] == 0 or b[0] + b[2] == W or b[1] + b[3] == H for b in blobs) \
        else "none"
    return FrameSample(blob_bin(len(blobs)), merge_bin(max(res["merges_per_row"], default=0)),
                       depth_bin(res["max_find_depth"]), occ_bin(res["labels_used"], res["overflow"]),
                       border, bp, size_bins(W, H))


def cfg_modes(cfg):
    s = set()
    if cfg["MASK_MODE"]:
        s.add("mask_mode")
    else:
        s.add("thresh_pol1" if cfg["POLARITY"] else "thresh_pol0")
    if cfg["MORPH_EN"]:
        s.add("morph")
    if cfg["MIN_AREA"] > 0:
        s.add("min_area")
    return s


def db():
    return cc.coverage_db


def total_percent():
    return db()["ccl"].cover_percentage


def all_bins():
    """{coverpoint/cross name: {bin: hits}} for every leaf item."""
    out = {}
    for name, item in db().items():
        if type(item) is not cc.CoverItem:
            out[name] = {str(k): v for k, v in item.detailed_coverage.items()}
    return out
